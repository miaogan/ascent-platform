# -*- coding: utf-8 -*-
"""自主心跳行为模拟：把时间快进若干小时，看它到底会不会"唠叨"。

为什么需要这个
--------------
`Heartbeat` 只是"每 60 秒调一次 tick"的线程，真正的行为逻辑全在 tick 里，
而它的节奏是**小时级**的：社交欲从 0.3 起、每小时 +0.08、开口线 0.70，
意味着新档案要静默约 **5 小时**才会说第一句话。想观察一天的行为，
真等 24 小时不现实——所以这里用**确定性漂移**的性质把 `now` 往前推：
`drift()` 的文档明说"给定（状态，经过时间）结果唯一，可单测、可回放"。

它验证的是行为质量，不是线程：
  1. **开口频次**：一天几次？间隔是否 ≥30min 冷却、每小时是否 ≤3 配额？
  2. **是否会话痨**：社交欲消耗（每次 -0.35）有没有真的把频率压住？
  3. **内容重复**：同一句反复说？用 difflib 两两比相似度。
  4. **时段合理性**：精力日节律（9:30 峰、21:30 谷）有没有体现在开口时间上？

状态写到独立目录（`--state-root`），**不碰** `data/state/autonomy/` 里的真实档案。
记忆默认走临时 SQLite（`--pg` 才连真库），避免污染生产记忆。

用法
----
    .venv-ml/Scripts/python.exe scripts/simulate_autonomy.py --hours 24
    .venv-ml/Scripts/python.exe scripts/simulate_autonomy.py --hours 48 --step-min 5 --persona mio
    .venv-ml/Scripts/python.exe scripts/simulate_autonomy.py --no-llm   # 只看频控
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MS_MIN = 60_000


def _build_llm(cfg, quiet: bool):
    """主动消息的 LLM 出口（复用全局降级链）。失败返回 None → 只看频控。"""
    try:
        from libs.backends import backend_config_from_dialogue, build_chat_chain
        import logging
        chain = build_chat_chain(
            backend_config_from_dialogue(cfg.dialogue),
            logger=logging.getLogger("sim.llm") if not quiet else logging.getLogger("sim.llm"))
        if not getattr(chain, "backends", None):
            return None

        def _complete(messages):
            return "".join(chain.invoke_stream("stream", messages))
        return _complete
    except Exception as exc:                                # noqa: BLE001
        print(f"! LLM 不可用（{type(exc).__name__}: {exc}），只看频控", file=sys.stderr)
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="自主心跳行为模拟")
    ap.add_argument("--config", default=str(ROOT / "configs" / "default.yaml"))
    ap.add_argument("--persona", default="mio", help="人格 id（XB3 六主角之一）")
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--step-min", type=float, default=10.0, help="模拟步长（分钟）")
    ap.add_argument("--start", default="", help="起始时间 ISO，缺省今天 08:00")
    ap.add_argument("--state-root", default="", help="状态目录（缺省临时目录，不碰真实档案）")
    ap.add_argument("--pg", action="store_true", help="连真实 PG（默认临时 SQLite，防污染）")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "out" / "autonomy-sim"))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    from libs import autonomy as au
    from libs.config import load_config

    cfg = load_config(args.config)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---- 状态隔离：绝不写 data/state/autonomy（那是真实人格的档案） ----
    if args.state_root:
        state_root = Path(args.state_root)
    else:
        state_root = Path(tempfile.mkdtemp(prefix="au_sim_"))
    state_root.mkdir(parents=True, exist_ok=True)

    # ---- 记忆：默认临时 SQLite；--pg 才连真库 ----
    if args.pg:
        from libs.memory import make_memory_store
        store = make_memory_store(prefer_pg=True)
    else:
        import os
        os.environ["LDT_USE_PG"] = "0"
        from libs.memory import make_memory_store
        store = make_memory_store(out_dir / "sim_memory.sqlite")

    # ---- 人格 ----
    from libs.persona import load_persona_by_id
    try:
        persona = load_persona_by_id(args.persona)
        persona_name = getattr(persona, "name", args.persona)
    except Exception as exc:                                # noqa: BLE001
        print(f"! 人格 {args.persona} 加载失败: {exc}")
        return 2

    complete_fn = None if args.no_llm else _build_llm(cfg, args.quiet)

    start = (datetime.fromisoformat(args.start) if args.start
             else datetime.now().replace(hour=8, minute=0, second=0, microsecond=0))
    steps = int(args.hours * 60 / args.step_min)

    print("=" * 72)
    print("自主心跳行为模拟")
    print("=" * 72)
    print(f"人格      : {args.persona}（{persona_name}）")
    print(f"起点      : {start:%Y-%m-%d %H:%M}")
    print(f"时长/步长 : {args.hours}h / {args.step_min}min → {steps} 拍")
    print(f"LLM       : {'关' if not complete_fn else '开'}")
    print(f"状态目录  : {state_root}")
    print()

    t0 = time.time()
    speaks: list[dict] = []
    social_curve: list[tuple[str, float]] = []
    reflect_count = 0
    reasons: dict[str, int] = {}
    notes_all: list[str] = []

    for i in range(steps):
        now_ms = int((start + timedelta(minutes=i * args.step_min)).timestamp() * 1000)
        res = au.tick(
            args.persona, memory_store=store, complete_fn=complete_fn,
            persona=persona, state_root=state_root, now=now_ms,
        )
        ts = (start + timedelta(minutes=i * args.step_min))
        social_curve.append((ts.strftime("%H:%M"), round(res.state.get("social", 0), 3)))
        reasons[res.proactive_reason] = reasons.get(res.proactive_reason, 0) + 1
        if res.reflected:
            reflect_count += 1
        notes_all.extend(res.notes)
        if res.proactive:
            speaks.append({
                "at": ts.strftime("%Y-%m-%d %H:%M"),
                "hour": ts.hour,
                "text": res.proactive,
                "chars": len(res.proactive),
                "social_after": round(res.state.get("social", 0), 3),
                "energy": round(res.state.get("energy", 0), 3),
            })
            if not args.quiet:
                print(f"  [{ts:%m-%d %H:%M}] ({len(res.proactive):3d}字) {res.proactive}")

    wall = time.time() - t0

    # ---------------- 统计 ----------------
    print(f"\n--- 结果（{wall:.1f}s 真实耗时）---")
    print(f"开口次数  : {len(speaks)} / {args.hours}h"
          f"  （约每 {args.hours / max(1, len(speaks)):.1f} 小时一次）")
    print(f"自主反思  : {reflect_count} 次")
    print(f"沉默原因  : " + "  ".join(f"{k}={v}" for k, v in sorted(
        reasons.items(), key=lambda kv: -kv[1])))

    # 频控合规
    gaps, violations = [], []
    for a, b in zip(speaks, speaks[1:]):
        ta = datetime.strptime(a["at"], "%Y-%m-%d %H:%M")
        tb = datetime.strptime(b["at"], "%Y-%m-%d %H:%M")
        gap_min = (tb - ta).total_seconds() / 60
        gaps.append(gap_min)
        if gap_min < au.MIN_INTERVAL_S / 60:
            violations.append(f"{a['at']} → {b['at']} 仅 {gap_min:.0f}min")
    per_hour: dict[str, int] = {}
    for s in speaks:
        key = s["at"][:13]
        per_hour[key] = per_hour.get(key, 0) + 1
    over_quota = {k: v for k, v in per_hour.items() if v > au.MAX_PER_HOUR}

    print(f"最小间隔  : {min(gaps):.0f}min" if gaps else "最小间隔  : -")
    print(f"冷却违规  : {len(violations)}   {violations if violations else '（无）'}")
    print(f"配额违规  : {len(over_quota)}   {over_quota if over_quota else '（无）'}")

    # 内容重复
    dup_pairs = []
    for i in range(len(speaks)):
        for j in range(i + 1, len(speaks)):
            r = difflib.SequenceMatcher(None, speaks[i]["text"],
                                        speaks[j]["text"]).ratio()
            if r >= 0.8:
                dup_pairs.append((speaks[i]["at"], speaks[j]["at"], round(r, 2)))
    print(f"高度重复  : {len(dup_pairs)} 对（相似度 ≥0.8）"
          + (f"  {dup_pairs[:3]}" if dup_pairs else ""))

    # 时段分布（看精力节律有没有体现）
    by_hour = {}
    for s in speaks:
        by_hour[s["hour"]] = by_hour.get(s["hour"], 0) + 1
    print("时段分布  : " + "  ".join(f"{h:02d}时×{n}" for h, n in sorted(by_hour.items())))

    # 社交欲曲线抽样
    if social_curve:
        samples = social_curve[:: max(1, len(social_curve) // 8)]
        print("社交欲    : " + "  ".join(f"{t}={v}" for t, v in samples))

    if notes_all:
        print(f"备注      : {len(notes_all)} 条，前 3：{notes_all[:3]}")

    # ---------------- 判定 ----------------
    ok_gap = not violations
    ok_quota = not over_quota
    ok_dup = not dup_pairs
    ok_rate = 1 <= len(speaks) <= max(2, int(args.hours / 2.5))   # 平均 ≥2.5h 一次
    print("\n--- 判定 ---")
    print(f"[{'OK' if ok_gap else 'FAIL'}] 冷却 ≥{au.MIN_INTERVAL_S // 60}min")
    print(f"[{'OK' if ok_quota else 'FAIL'}] 每小时 ≤{au.MAX_PER_HOUR} 条")
    print(f"[{'OK' if ok_dup else 'WARN'}] 无高度重复内容")
    print(f"[{'OK' if ok_rate else 'WARN'}] 频次在合理区间（不是一句不说、也不是话痨）")

    report = {
        "persona": args.persona, "hours": args.hours, "step_min": args.step_min,
        "steps": steps, "wall_s": round(wall, 1),
        "speak_count": len(speaks), "reflect_count": reflect_count,
        "reasons": reasons, "speaks": speaks,
        "min_gap_min": round(min(gaps), 1) if gaps else None,
        "cooldown_violations": violations, "quota_violations": over_quota,
        "dup_pairs": dup_pairs, "by_hour": by_hour,
        "ok_gap": ok_gap, "ok_quota": ok_quota, "ok_dup": ok_dup, "ok_rate": ok_rate,
    }
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n报告      : {out_dir / 'report.json'}")
    return 0 if (ok_gap and ok_quota) else 1


if __name__ == "__main__":
    raise SystemExit(main())
