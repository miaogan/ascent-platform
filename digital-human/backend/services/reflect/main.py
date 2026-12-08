"""反思循环运行器（P5）：离线进程，回顾对话 → 更新记忆 → 落一份"今日反省"日报。

为什么是**离线**的（设计文档 §0 / §5.2）
-----------------------------------
实时链路只做推理，演化全部离线。反思要读一堆事件、可能还要调 LLM，
绝不能塞进对话进程的实时循环里拖慢首包。所以它是一个可中断、可重跑、
可手动触发的独立任务；触发方式有三种，对应三种用法：

    手动   python -m services.reflect.main --config configs/default.yaml --once
    每日   python -m services.reflect.main --config configs/default.yaml --loop
    会话后 由调用方（对话服务 teardown / 外部调度器）在合适时机调用 run_once()

跑一次做四件事（§5.2），全部落在 libs/reflect.py：
    1. 新增/更新 semantic 事实  2. 更新 self_narrative
    3. 生成日报（data/reports/<date>.md）  4. 微调 intimacy（单次 ≤ ±0.02）
另附遗忘机制（时间衰减 + 敏感到期清理），与反思同频。

**它只写记忆、绝不改 persona.yaml**——这是 §2 的单向箭头，也是"它变了"能归因的前提。
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.config import AppConfig, load_config  # noqa: E402
from libs.memory import MemoryStore  # noqa: E402
from libs.reflect import (  # noqa: E402
    HeuristicReasoner,
    LLMReasoner,
    ReflectionOutcome,
    reflect_once,
    render_report,
    write_report,
)

log = logging.getLogger("reflect")


# ---------------------------------------------------------------- 单次运行
def run_once(cfg: AppConfig, *, now: int | None = None,
             reasoner=None, date: str | None = None) -> ReflectionOutcome:
    """跑一次反思并落日报。任何一步失败都不应让"记忆"和"人格"受损。"""
    rc = cfg.reflect
    persona = _load_persona(rc.persona_path)
    reasoner = reasoner or _build_reasoner(cfg, persona)

    now_ms = int(time.time() * 1000) if now is None else int(now)
    local_memory = MemoryStore(rc.memory_path, persona=persona)
    if cfg.nexusflow.enabled:
        from libs.nexusflow import NexusFlowClient
        from libs.nexusflow_memory import NexusFlowMemoryStore
        memory = NexusFlowMemoryStore(
            NexusFlowClient(cfg.nexusflow), local_memory, persona=persona
        )
    else:
        memory = local_memory
    try:
        outcome = reflect_once(
            memory, persona=persona, now=now_ms,
            window_hours=rc.window_hours, max_episodes=rc.max_episodes,
            reasoner=reasoner, max_intimacy_delta=rc.max_intimacy_delta,
            date=date,
        )
    finally:
        memory.close()

    path = write_report(outcome, rc.report_dir, persona)
    log.info(
        "反思完成：回顾 %d 段 / 事实 %d 条 / 叙事%s / 亲密度 %.2f→%.2f / 日报 %s",
        len(outcome.episodes), outcome.facts_written,
        "已更新" if outcome.narrative_changed else "未变",
        outcome.intimacy_before, outcome.intimacy_after, path,
    )
    return outcome


def _load_persona(path: str):
    """人格文件用于：给 reasoner 提供禁语表（OOC 判定）与问卷 name；缺失不阻断。"""
    from libs.persona import PersonaError, load_persona
    try:
        return load_persona(path)
    except FileNotFoundError:
        log.warning("persona 文件不存在（%s）→ 反思仍可运行，但少了禁语表", path)
    except PersonaError as e:
        log.error("persona 不合法 → 反思仍可运行：\n%s", e)
    return None


def _build_reasoner(cfg: AppConfig, persona):
    rc = cfg.reflect
    if cfg.nexusflow.enabled:
        from libs.nexusflow import NexusFlowClient
        return LLMReasoner(
            base_url="",
            model=cfg.nexusflow.chat_model,
            persona=persona,
            chat=NexusFlowClient(cfg.nexusflow).chat_backend(),
            fail_closed=True,
        )
    if rc.reasoner == "llm":
        return LLMReasoner(base_url=rc.llm_base_url, model=rc.llm_model,
                           api_key=rc.llm_api_key, persona=persona)
    return HeuristicReasoner(persona)


# ---------------------------------------------------------------- 每日循环
def next_run_at(at: str, *, now: datetime | None = None) -> datetime:
    """给定 ``HH:MM``，算出下一个该跑的时刻（今天还没到就今天，过了就明天）。"""
    now = now or datetime.now()
    hh, mm = _parse_hhmm(at)
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def _parse_hhmm(at: str) -> tuple[int, int]:
    try:
        hh, mm = at.split(":")
        hh, mm = int(hh), int(mm)
    except (ValueError, AttributeError):
        raise ValueError(f"reflect.daily_at 必须是 HH:MM，当前为 {at!r}") from None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"reflect.daily_at 超出范围: {at!r}")
    return hh, mm


def loop(cfg: AppConfig, stop_after: int | None = None) -> None:
    """每日定时跑：等到下一次 daily_at，跑一遍，再等下一次。Ctrl+C 退出。"""
    runs = 0
    try:
        while True:
            target = next_run_at(cfg.reflect.daily_at)
            log.info("下一次反思：%s（还有 %.0f 分钟）", target.strftime("%Y-%m-%d %H:%M"),
                     (target - datetime.now()).total_seconds() / 60)
            if not _sleep_until(target):
                break
            try:
                run_once(cfg)
            except Exception:       # noqa: BLE001 —— 一晚失败不能终止整个定时任务
                log.exception("本次反思失败，等下一次")
            runs += 1
            if stop_after is not None and runs >= stop_after:
                break
    except KeyboardInterrupt:
        log.info("收到中断，退出反思循环")


def _sleep_until(target: datetime) -> bool:
    """分片睡眠，便于 KeyboardInterrupt 及时生效。返回 False 表示被中断。"""
    try:
        while True:
            remain = (target - datetime.now()).total_seconds()
            if remain <= 0:
                return True
            time.sleep(min(remain, 30.0))
    except KeyboardInterrupt:
        return False


# ---------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="services.reflect.main",
        description="反思循环：离线回顾对话、更新记忆与自我叙事、生成日报（P5）",
    )
    parser.add_argument("--config", default="configs/default.yaml", help="配置文件")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="立刻跑一次（默认）")
    mode.add_argument("--loop", action="store_true", help="每日在 reflect.daily_at 定时跑")
    parser.add_argument("--hours", type=int, default=None, help="覆盖回顾窗口（小时）")
    parser.add_argument("--reasoner", choices=("heuristic", "llm"), default=None,
                        help="覆盖反思引擎（默认取配置）")
    parser.add_argument("--memory", default=None, help="覆盖记忆库路径")
    parser.add_argument("--report-dir", default=None, help="覆盖日报输出目录")
    parser.add_argument("--print", dest="print_report", action="store_true",
                        help="把日报内容同时打到标准输出")
    parser.add_argument("--loop-runs", type=int, default=None,
                        help="定时模式最多跑几次（调试用；不给则无限）")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s | %(levelname)-5s | %(message)s",
                        datefmt="%H:%M:%S")
    cfg = load_config(args.config)
    if args.hours is not None:
        cfg.reflect.window_hours = args.hours
    if args.reasoner is not None:
        cfg.reflect.reasoner = args.reasoner
    if args.memory is not None:
        cfg.reflect.memory_path = args.memory
    if args.report_dir is not None:
        cfg.reflect.report_dir = args.report_dir

    if args.loop:
        loop(cfg, stop_after=args.loop_runs)
        return 0

    outcome = run_once(cfg)
    if args.print_report:
        print(render_report(outcome, _load_persona(cfg.reflect.persona_path)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
