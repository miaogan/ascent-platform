"""自主循环（三备份容灾 · 批 5）：内在状态 / 自主反思 / 主动消息。

设计文档 ../docs/research/persona-tri-backup-design.md §8 批 5 与路线 B
阶段 2~4：批 1~4 安全带（env 隔离 / 快照回退 / 红线急停 / 明天沙箱）就位后，
数字人第一次真正「自主行动」——但所有自主动作默认落 **today 档**、
受批 3 红线监控、受急停闸约束、全程留痕。

三个组件（对应 persona-core-design.md 阶段 2/3/4 的落地）
--------------------------------------------------------
1. **内在状态 InnerState**：精力/心情/社交欲三维，确定性漂移
   （日节律 + 基线回归 + 静默积累）。它只是「心理账本」——不写记忆库，
   落 data/state/autonomy/<pid>.json（运行时状态，不入 git）。
2. **自主反思**：复用 libs/reflect.py 的反思循环（素材按 persona_id 归属取），
   到点自动跑：产日报 + 事实写入带人格归属。急停中拒绝。
3. **主动消息**：社交欲够高 + 冷却够久 + 小时配额未满才开口；生成后红线过闸，
   被拦就不说——宁可不说，不说错话。

安全设计（与批 3 两闸的正交性）
------------------------------
* 急停（KillSwitch）：停「自主行动」——tick 里反思与主动消息先过 ``allowed_fn``；
  内在状态漂移与对话记账不受急停影响（那是心理账本，不是自主写记忆）。
* 红线（RedlineFilter）：管「说出来的内容」——主动消息文本经 ``gate_fn`` 过闸，
  返回 None 即被拦，放弃播报（拦截留痕由 _gate_output 的 audit 链负责）。
* env 档位：自主写入全部 env='today'（缺省），读记忆走正常链路
  （低档不读高档——tomorrow 沙箱数据永不进反思窗口，episodes_since 已排除）。
* 频控三重：MIN_INTERVAL_S 冷却 + MAX_PER_HOUR 小时配额 + SPEAK_THRESHOLD
  社交欲阈值。宁可高冷，不可话痨。

``complete_fn`` / ``gate_fn`` / ``allowed_fn`` / ``reasoner`` 全部注入
（与 libs/reflect 的 reasoner 同思路）：库层零依赖可单测，API 层接
build_chat_chain / _gate_output / _autonomous_write_allowed。
"""
from __future__ import annotations

import json
import math
import random
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from libs.personas import is_valid_id

_MS_PER_HOUR = 3_600_000


class AutonomyError(ValueError):
    """自主循环操作非法（人格 id 不合法 / 档案缺失 / 路径越界）。"""


# ================================================================ 内在状态（阶段 2）
# 三维都归一化到 0~1。设计直觉：
#   energy  精力——白天高夜里低（日节律），聊天耗一点，睡一觉回满
#   mood    心情——向基线 0.6 缓慢回归（情绪事件推一把，时间抹平）
#   social  社交欲——静默时积累（没人聊就想找人说话），聊完满足回落
MOOD_BASELINE = 0.6
SOCIAL_GAIN_PER_HOUR = 0.08        # 静默积累速率
SOCIAL_DROP_ON_CHAT = 0.35         # 一次交互的满足量
_ENERGY_CONVERGE_PER_HOUR = 0.15   # energy 向日节律目标每小时收敛比例
_MOOD_CONVERGE_PER_HOUR = 0.05     # mood 向基线每小时收敛比例


@dataclass
class InnerState:
    """一个人格的内在状态（心理账本，持久化在 state json 里）。"""

    energy: float = 0.8
    mood: float = 0.6
    social: float = 0.3
    last_drift_ts: int = 0            # 上次漂移推进时间（毫秒）
    last_interaction_ts: int = 0      # 上次与用户交互时间
    last_proactive_ts: int = 0        # 上次主动消息时间
    proactive_hour_counts: dict[str, int] = field(default_factory=dict)
    last_reflect_ts: int = 0          # 上次自主反思时间
    # 最近几条主动消息正文（最多 3 条）。存在的唯一目的：**别老是说同一句话**。
    # 实测（2026-11-21 24h 快进模拟）没有它时，5 条主动消息里 4 条几乎逐字相同
    # ——prompt 每拍几乎不变、状态只差两位小数，LLM 自然收敛到同一个句子。
    recent_proactive: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InnerState":
        st = cls()
        for k in ("energy", "mood", "social"):
            try:
                setattr(st, k, _clamp(float(data.get(k))))
            except (TypeError, ValueError):
                pass
        for k in ("last_drift_ts", "last_interaction_ts", "last_proactive_ts",
                  "last_reflect_ts"):
            try:
                setattr(st, k, int(data.get(k) or 0))
            except (TypeError, ValueError):
                pass
        counts = data.get("proactive_hour_counts")
        if isinstance(counts, dict):
            st.proactive_hour_counts = {
                str(k): int(v) for k, v in counts.items()
                if isinstance(v, (int, float))}
        # 旧档案没有这个字段——缺省空列表即可，不需要迁移脚本
        recent = data.get("recent_proactive")
        if isinstance(recent, list):
            st.recent_proactive = [str(x)[:300] for x in recent if str(x).strip()][-3:]
        return st


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return lo


def _energy_curve(hour: float) -> float:
    """精力日节律：9:30 峰值 0.85，21:30 谷值 0.45（余弦单峰）。"""
    return 0.65 + 0.20 * math.cos(2 * math.pi * (hour - 9.5) / 24.0)


def drift(st: InnerState, now: int, *, hour_of_day: float | None = None) -> InnerState:
    """确定性漂移：给定（状态，经过时间）结果唯一——可单测、可回放。

    - energy 向日节律目标收敛（每小时 15%）；
    - mood 向基线 0.6 回归（每小时 5%）；
    - social 静默线性积累（每小时 +0.08），交互事件里另行回落。
    ``hour_of_day`` 测试注入用（None=系统本地时间）；首次调用只记时戳不漂移
    （新档不瞬间积累，避免刚建档就话痨）。
    """
    if st.last_drift_ts <= 0:
        st.last_drift_ts = int(now)
        return st
    elapsed_h = max(0.0, (int(now) - st.last_drift_ts) / _MS_PER_HOUR)
    if elapsed_h <= 0:
        return st
    if hour_of_day is None:
        dt = datetime.fromtimestamp(int(now) / 1000.0)
        hour_of_day = dt.hour + dt.minute / 60.0
    k_e = 1.0 - math.exp(-elapsed_h * _ENERGY_CONVERGE_PER_HOUR)
    st.energy = _clamp(st.energy + (_energy_curve(hour_of_day) - st.energy) * k_e)
    k_m = 1.0 - math.exp(-elapsed_h * _MOOD_CONVERGE_PER_HOUR)
    st.mood = _clamp(st.mood + (MOOD_BASELINE - st.mood) * k_m)
    st.social = _clamp(st.social + SOCIAL_GAIN_PER_HOUR * elapsed_h)
    st.last_drift_ts = int(now)
    return st


def apply_interaction(st: InnerState, *, kind: str = "chat",
                      now: int | None = None) -> InnerState:
    """交互事件对内在状态的影响（就地修改并返回）。

    kind: chat=常规对话 / positive=用户情绪积极 / negative=用户情绪消极。
    """
    if kind == "chat":
        st.social = _clamp(st.social - SOCIAL_DROP_ON_CHAT)
        st.energy = _clamp(st.energy - 0.05)
        st.mood = _clamp(st.mood + 0.02)
    elif kind == "positive":
        st.mood = _clamp(st.mood + 0.05)
    elif kind == "negative":
        st.mood = _clamp(st.mood - 0.05)
    if now is not None:
        st.last_interaction_ts = int(now)
    return st


# ---------------------------------------------------------------- 状态持久化
STATE_DIR = Path(__file__).resolve().parents[1] / "data" / "state" / "autonomy"
_STATE_LOCK = threading.Lock()


def _norm_path(p: Path) -> Path:
    """剥掉 Windows 的 ``\\\\?\\`` 扩展长度前缀再比较。

    为什么要这一步：3.13 的 ``Path.resolve()`` 对同一棵树上的路径可能给出
    **带前缀和不带前缀两种形式**——目录用 resolve() 拿不到前缀，而目录下不存在
    的文件会走 ``nt._getfinalpathname`` 的逻辑拿到前缀。实测在
    ``pytest --basetemp=outputs/_cache/xxx`` 下，base 与文件可能一个带扩展长度
    前缀、一个不带，``base in p.parents`` 恒为 False → 误报"状态路径越界"，
    心跳线程把这个错误记进 last_error，整条后台心跳静默失效。
    """
    s = str(p)
    if s.startswith("\\\\?\\UNC\\"):
        s = "\\\\" + s[8:]          # \\?\UNC\server\share → \\server\share
    elif s.startswith("\\\\?\\"):
        s = s[4:]
    return Path(s)


def _state_path(persona_id: str, root: Path | None = None) -> Path:
    if not is_valid_id(persona_id):
        raise AutonomyError(f"非法 persona_id {persona_id!r}")
    base = _norm_path((root or STATE_DIR).resolve())
    p = _norm_path((base / f"{persona_id}.json").resolve())
    if base not in p.parents:
        raise AutonomyError(f"状态路径越界: {p}")
    return p


def load_state(persona_id: str, root: Path | None = None) -> InnerState:
    """读内在状态。缺档/损坏回默认档（心理账本坏了不该拖垮对话主链路）。"""
    p = _state_path(persona_id, root)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return InnerState.from_dict(data)
    except (OSError, ValueError):
        pass
    return InnerState()


def save_state(persona_id: str, st: InnerState, root: Path | None = None) -> Path:
    p = _state_path(persona_id, root)
    with _STATE_LOCK:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(st.to_dict(), ensure_ascii=False, indent=2),
                     encoding="utf-8")
    return p


def record_interaction(persona_id: str, user_text: str, *, now: int | None = None,
                       root: Path | None = None) -> InnerState:
    """/chat 交互记账：漂移推进 + 交互影响 + 按用户情绪微调心情。

    情绪判定复用 libs.memory._guess_emotion（与记忆写入同源，口径一致）。
    只动心理账本，不写记忆库——急停期间照常记账（急停停的是自主行动）。
    """
    from libs.memory import _guess_emotion

    now = int(time.time() * 1000) if now is None else int(now)
    st = drift(load_state(persona_id, root), now)
    apply_interaction(st, kind="chat", now=now)
    emo = _guess_emotion(user_text)
    if emo in ("positive", "excited"):
        apply_interaction(st, kind="positive")
    elif emo == "negative":
        apply_interaction(st, kind="negative")
    save_state(persona_id, st, root)
    return st


# ================================================================ 主动消息（阶段 4）
MIN_INTERVAL_S = 30 * 60          # 冷却：两次主动消息最小间隔
MAX_PER_HOUR = 3                  # 小时配额
SPEAK_THRESHOLD = 0.70            # 社交欲开口阈值
PROACTIVE_MAX_CHARS = 120         # 单条主动消息上限
QUIET_HOURS = (0, 7)              # 夜间静默：不主动搭话（lo <= h < hi）


def _hour_key(now: int) -> str:
    return datetime.fromtimestamp(int(now) / 1000.0).strftime("%Y-%m-%dT%H")


def should_speak(st: InnerState, now: int, *, kill_tripped: bool = False,
                 quiet_hours: tuple[int, int] | None = None
                 ) -> tuple[bool, str]:
    """主动消息多重判定。返回 (是否开口, 原因)——原因供前端/日志展示。

    顺序即优先级：急停 > 夜间静默 > 冷却 > 配额 > 社交欲。
    """
    if kill_tripped:
        return False, "kill_switch"
    lo, hi = QUIET_HOURS if quiet_hours is None else quiet_hours
    if lo != hi:
        # 精力谷值在 21:30 且凌晨没人陪聊——实测 24h 模拟里它会在 02:10、06:40
        # 主动搭话，观感像 bug。夜间静默只拦"自己开口"，用户来找它照样回。
        hour = datetime.fromtimestamp(int(now) / 1000.0).hour
        in_quiet = (lo <= hour < hi) if lo < hi else (hour >= lo or hour < hi)
        if in_quiet:
            return False, "quiet_hours"
    if st.last_proactive_ts > 0 and \
            int(now) - st.last_proactive_ts < MIN_INTERVAL_S * 1000:
        return False, "cooldown"
    if st.proactive_hour_counts.get(_hour_key(now), 0) >= MAX_PER_HOUR:
        return False, "quota"
    if st.social < SPEAK_THRESHOLD:
        return False, "social_low"
    return True, "ok"


def build_proactive_prompt(persona: Any, st: InnerState) -> tuple[str, str]:
    """主动消息的 (system, user) prompt。人格 system prompt + 内在状态 + 说话规矩。"""
    sys_prompt = persona.build_system_prompt("private") + (
        "\n\n【此刻的内在状态】\n"
        f"精力 {st.energy:.2f}、心情 {st.mood:.2f}、社交欲 {st.social:.2f}\n"
        "\n【主动说话的规矩】\n"
        "- 现在没有人跟你说话，是你自己想开口（问候 / 感想 / 好奇的小问题）\n"
        "- 一句话，口语，像平时聊天；不要总结、不要播报腔\n"
        "- 没有想说的就只输出空，宁可不说话也不说客套废话\n")
    if st.recent_proactive:
        # 不给"最近说过什么"，模型会稳定复读同一句：不重复这件事只能明说。
        recent = "\n".join(f"- {x}" for x in st.recent_proactive[-3:])
        sys_prompt += (
            "\n【你最近主动说过的话】\n" + recent +
            "\n这一次**不要重复上面说过的内容**，换个话题、换个说法，"
            "或者就干脆不说。\n")
    user = "（基于你此刻的状态，说一句你想主动说的话；没有就输出空）"
    return sys_prompt, user


def make_proactive_message(persona: Any, st: InnerState, *, complete_fn: Callable,
                           memory_store: Any = None, persona_id: str | None = None,
                           team_id: str | None = None,
                           max_chars: int = PROACTIVE_MAX_CHARS) -> str | None:
    """生成一句主动想说的话；没话说返回 None（不说话比说傻话好）。

    ``complete_fn(messages) -> str``：注入的 LLM 出口（API 层包降级链）。
    输出清洗复用 reflect.sanitize_narrative（剥围栏/引号 + 空白规整 + 句界截断）。
    """
    sys_prompt, user = build_proactive_prompt(persona, st)
    memory_block = ""
    if memory_store is not None and persona_id:
        try:
            res = memory_store.recall(query="最近聊过什么", top_k=3,
                                      persona_id=persona_id, team_id=team_id)
            if res and getattr(res, "text", ""):
                memory_block = "\n\n【最近你们聊过】\n" + str(res.text)
        except Exception as e:                         # noqa: BLE001
            from libs.nexusflow import NexusFlowError
            if isinstance(e, NexusFlowError):
                raise
            memory_block = ""                          # 检索失败不阻塞生成
    try:
        raw = complete_fn([
            {"role": "system", "content": sys_prompt + memory_block},
            {"role": "user", "content": user},
        ])
    except Exception as e:                             # noqa: BLE001
        from libs.nexusflow import NexusFlowError
        if isinstance(e, NexusFlowError):
            raise
        return None                                    # LLM 挂了就不说
    from libs.reflect import sanitize_narrative
    cleaned = sanitize_narrative(str(raw or ""), limit=max_chars)
    if not cleaned or cleaned in {"无", "（空）", "……", "...", "。"}:
        return None
    return cleaned


# ================================================================ 自主反思（阶段 3）
REFLECT_INTERVAL_S = 6 * 3600      # 反思冷却：距上次 ≥6h 才自动跑
REFLECT_WINDOW_HOURS = 6           # 每次反思回看窗口
REPORT_DIR = Path(__file__).resolve().parents[1] / "data" / "reports"


def should_reflect(st: InnerState, memory_store: Any, persona_id: str, *,
                   now: int, interval_s: int = REFLECT_INTERVAL_S,
                   window_hours: int = REFLECT_WINDOW_HOURS) -> tuple[bool, str]:
    """自主反思判定：冷却已过 + 窗口内有该人格的新经历（没有素材不空转）。"""
    if st.last_reflect_ts > 0 and \
            int(now) - st.last_reflect_ts < interval_s * 1000:
        return False, "cooldown"
    try:
        rows = memory_store.episodes_since(now=now, hours=window_hours, limit=1,
                                           persona_id=persona_id)
    except TypeError:
        # 兼容未升级的 memory 后端（无 persona_id 参数）：退回全量判定
        rows = memory_store.episodes_since(now=now, hours=window_hours, limit=1)
    if not rows:
        return False, "no_episodes"
    return True, "ok"


def run_autonomous_reflect(persona_id: str, memory_store: Any, *,
                           st: InnerState | None = None, persona: Any = None,
                           reasoner: Any = None, now: int | None = None,
                           team_of_fn: Callable[[str], str] | None = None,
                           personas_root: Path | None = None,
                           report_root: Path | None = None,
                           window_hours: int = REFLECT_WINDOW_HOURS) -> dict[str, Any]:
    """跑一次自主反思（复用 reflect_once 全套校验：证据锚定/隐私过滤/幅度钳制）。

    - 素材按 persona_id 三路取（本人私密 ∪ 团队共享 ∪ 全局 shareable）；
    - 事实写入带 persona_id 归属（actor=reflect_loop，与手动反思同源）；
    - 自我叙事/亲密度仍是 relational 全局单行（多人格叙事分档属后续 schema
      工作，见 reflect_once 注释）——多人格下叙事会互相接力，这是已知限制；
    - 日报落 data/reports/autonomy-<pid>/<date>.md；
    - 反思动作本身写一条低显著度事件（记忆浏览器可见「她反省过」）。
    """
    from libs.reflect import reflect_once, write_report

    now = int(time.time() * 1000) if now is None else int(now)
    pid = str(persona_id)
    if persona is None:
        persona = load_persona_any(pid, personas_root)
    team_id = (team_of_fn(pid) if team_of_fn is not None
               else _default_team_of(pid))
    outcome = reflect_once(memory_store, persona=persona, persona_id=pid,
                           team_id=team_id, now=now, window_hours=window_hours,
                           reasoner=reasoner)
    report_path = ""
    try:
        report_dir = report_root or (REPORT_DIR / f"autonomy-{pid}")
        report_path = write_report(outcome, str(report_dir), persona)
    except Exception:                                  # noqa: BLE001
        report_path = ""                               # 日报失败不阻塞反思本身
    if st is not None:
        st.last_reflect_ts = int(now)
    note = (f"（自主反思）回顾了 {len(outcome.episodes)} 段对话，"
            f"沉淀事实 {outcome.facts_written} 条")
    try:
        memory_store.write_episode(
            session_id=f"reflect:{pid}", user_text="", reply_text=note,
            emotion="neutral", salience=0.3, persona_id=pid, team_id=team_id)
    except Exception:                                  # noqa: BLE001
        pass                                           # 留痕失败不阻塞反思
    return {"episodes": len(outcome.episodes), "facts_written": outcome.facts_written,
            "narrative_changed": outcome.narrative_changed,
            "reasoner": outcome.reasoner, "report": report_path, "note": note}


# ================================================================ 自主节拍（串起 2/3/4）
@dataclass
class TickResult:
    """一拍自主循环的产出。proactive 非空 = 她想说话（API 层负责播报）。"""

    persona_id: str
    state: dict[str, Any]
    reflected: bool = False
    reflect_note: str = ""
    proactive: str | None = None
    proactive_reason: str = ""
    notes: tuple[str, ...] = ()


def tick(persona_id: str, *, memory_store: Any, complete_fn: Callable | None = None,
         gate_fn: Callable[[str], str | None] | None = None,
         allowed_fn: Callable[[str], bool] | None = None, reasoner: Any = None,
         persona: Any = None, team_of_fn: Callable[[str], str] | None = None,
         personas_root: Path | None = None, state_root: Path | None = None,
         report_root: Path | None = None, now: int | None = None,
         quiet_hours: tuple[int, int] | None = None) -> TickResult:
    """自主循环一拍：内在状态漂移 → 到点反思 → 该开口就生成主动消息。

    ``allowed_fn(actor)``：急停闸注入（False=急停中，跳过反思与主动消息）。
    ``gate_fn(text)``：红线过闸注入（返回 None=被拦，放弃播报）。
    ``complete_fn``：LLM 出口注入（None=没有 LLM，主动消息跳过、反思走启发式）。
    ``quiet_hours``：夜间静默区间（透传给 ``should_speak``）；None=用模块默认。
                     测试通常传 ``(0, 0)`` 关掉它，否则固定时间戳可能落在夜里。
    """
    now = int(time.time() * 1000) if now is None else int(now)
    pid = str(persona_id)
    notes: list[str] = []

    st = drift(load_state(pid, state_root), now)
    save_state(pid, st, state_root)

    # ---- 1) 自主反思（急停中拒绝——急停停的就是自主行动）----
    reflected, reflect_note = False, ""
    ok_reflect, why_reflect = should_reflect(st, memory_store, pid, now=now)
    if ok_reflect:
        if allowed_fn is not None and not allowed_fn(f"reflect:{pid}"):
            reflect_note = "kill_switch"
        else:
            try:
                out = run_autonomous_reflect(
                    pid, memory_store, st=st, persona=persona, reasoner=reasoner,
                    now=now, team_of_fn=team_of_fn, personas_root=personas_root,
                    report_root=report_root)
                reflected = True
                reflect_note = (f"episodes={out['episodes']} "
                                f"facts={out['facts_written']} "
                                f"reasoner={out['reasoner']}")
            except Exception as e:                     # noqa: BLE001
                reflect_note = f"error:{e}"
                notes.append(f"自主反思失败（不阻塞循环）: {e}")

    # ---- 2) 主动消息（急停中 / 社交欲不够 / 冷却配额未到 → 闭嘴）----
    proactive, pro_reason = None, ""
    trip = allowed_fn is not None and not allowed_fn(f"proactive:{pid}")
    ok_speak, why_speak = should_speak(st, now, kill_tripped=trip,
                                       quiet_hours=quiet_hours)
    if ok_speak:
        if complete_fn is None:
            pro_reason = "no_llm"
        else:
            try:
                persona_obj = persona or load_persona_any(pid, personas_root)
            except Exception as e:                     # noqa: BLE001
                persona_obj = None
                pro_reason = "no_persona"
                notes.append(f"人格档案加载失败: {e}")
            if persona_obj is not None:
                team_id = (team_of_fn(pid) if team_of_fn is not None
                           else _default_team_of(pid))
                msg = make_proactive_message(
                    persona_obj, st, complete_fn=complete_fn,
                    memory_store=memory_store, persona_id=pid, team_id=team_id)
                if msg is None:
                    pro_reason = "empty"
                else:
                    final = gate_fn(msg) if gate_fn is not None else msg
                    if not final:
                        pro_reason = "blocked"
                        notes.append("主动消息被红线拦截，已放弃播报（拦截已留痕）")
                    else:
                        proactive, pro_reason = final, "ok"
                        # 记账：开口=社交满足（social 回落+精力小耗），
                        # 冷却起点 + 小时配额计数 + 写记忆（persona 归属）。
                        # 不传 now——last_interaction_ts 语义是「用户交互」，主动
                        # 开口不算（否则会干扰反思窗口的静默判断）。
                        apply_interaction(st, kind="chat")
                        st.last_proactive_ts = int(now)
                        st.recent_proactive = (st.recent_proactive + [final])[-3:]
                        key = _hour_key(now)
                        st.proactive_hour_counts[key] = \
                            st.proactive_hour_counts.get(key, 0) + 1
                        try:
                            memory_store.write_episode(
                                session_id=f"proactive:{pid}", user_text="",
                                reply_text=final, emotion="neutral", salience=0.6,
                                persona_id=pid, team_id=team_id)
                        except Exception as e:         # noqa: BLE001
                            notes.append(f"主动消息记忆写入失败: {e}")
    else:
        pro_reason = why_speak

    save_state(pid, st, state_root)
    return TickResult(persona_id=pid, state=st.to_dict(), reflected=reflected,
                      reflect_note=reflect_note, proactive=proactive,
                      proactive_reason=pro_reason, notes=tuple(notes))


# ================================================================ 内部工具
def load_persona_any(persona_id: str, personas_root: Path | None = None) -> Any:
    """按 id 加载人格：显式档案根 = **唯一来源**；没给根才走运行时链（PG→YAML→旧单份）。

    为什么显式根要"严格"而不是"优先"：这个参数只给测试/离线沙箱用，传了就说明
    调用方要一个**可控的档案世界**。如果缺档时还回落真实 PG/YAML，测试之间会互相
    串味，而且"人格缺失"这条错误分支永远测不到——`test_autonomy::
    test_reflect_error_not_fatal` 之前就是这么由绿转红的。
    """
    from libs.persona import PersonaError, load_persona, load_persona_by_id

    if personas_root is not None:
        from libs.personas import persona_yaml_path
        p = persona_yaml_path(persona_id, personas_root)
        if not p.is_file():
            raise AutonomyError(
                f"人格档案不存在: {persona_id}（显式档案根 {personas_root}）")
        return load_persona(p)
    try:
        return load_persona_by_id(persona_id)
    except Exception as e:                              # noqa: BLE001
        raise AutonomyError(f"人格档案不存在: {persona_id}（{e}）") from e


def _default_team_of(persona_id: str) -> str:
    """人格所属团队（容错版：团队层抖动不影响自主循环）。"""
    try:
        from libs.personas import team_of
        return team_of(persona_id)
    except Exception:                                   # noqa: BLE001
        from libs.memory import DEFAULT_TEAM
        return DEFAULT_TEAM


# ================================================================ 自主心跳（路线 B 阶段 5）
# 批 5 建好了自主循环引擎（tick 一拍 = 漂移→反思→主动消息），但 tick 只能被
# admin 手动 POST /autonomy/tick 触发——数字人仍不会「自己行动」。心跳就是
# 补上这一环：后台线程定时调 tick_fn，让循环真正自己跑起来。
#
# 安全设计（与批 1~4 安全带的关系，全部沿用 tick 内部已有的约束）：
# * enabled 默认 false——心跳是「行为改变」级开关，上线即自主行动，必须显式开；
# * 间隔抖动 ±20%——避免整点齐步走（也避免可预测的机器感）；
# * tick 内部异常不外抛——一拍失败只记录，下一拍继续（线程绝不能死）；
# * 急停生效链：kill switch 不需要停心跳线程本身——tick 里的反思与主动消息
#   本来就过 allowed_fn（急停时跳过），心理账本漂移照常（账本不是自主行动）；
# * stop() 用 Event.wait(timeout) 实现：响应及时（≤50ms 级）且不忙等。
class Heartbeat:
    """自主心跳：后台线程定时调 ``tick_fn()``。

    库层零依赖：``tick_fn`` 注入（API 层包好 _gate/_autonomy_complete_fn 等
    组装链；测试注入假 tick_fn 即可单测）。线程本身永不抛错——tick_fn 的
    异常经 ``on_error`` 回调上报（缺省吞掉记 last_error），下一拍继续。
    """

    def __init__(self, tick_fn: Callable[[], Any], *, interval_s: float = 60.0,
                 jitter_ratio: float = 0.2,
                 on_beat: Callable[[Any], None] | None = None,
                 on_error: Callable[[Exception], None] | None = None) -> None:
        if interval_s <= 0:
            raise AutonomyError(f"interval_s 必须为正，当前 {interval_s!r}")
        if not 0.0 <= jitter_ratio < 1.0:
            raise AutonomyError(
                f"jitter_ratio 必须在 [0, 1)，当前 {jitter_ratio!r}")
        self._tick_fn = tick_fn
        self._interval_s = float(interval_s)
        self._jitter_ratio = float(jitter_ratio)
        self._on_beat = on_beat
        self._on_error = on_error
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._beat_count = 0
        self._last_beat_ts = 0          # 上拍完成时刻（毫秒，系统时钟）
        self._last_error = ""

    # ---- 状态查询（/autonomy/heartbeat 与 /health 的数据源）----
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def beat_count(self) -> int:
        return self._beat_count

    @property
    def last_beat_ts(self) -> int:
        return self._last_beat_ts

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def interval_s(self) -> float:
        return self._interval_s

    def snapshot(self) -> dict[str, Any]:
        """心跳状态快照（只读 dict，供 /health 与 /autonomy/heartbeat 返回）。"""
        with self._lock:
            return {"running": self.running, "interval_s": self._interval_s,
                    "jitter_ratio": self._jitter_ratio,
                    "beat_count": self._beat_count,
                    "last_beat_ts": self._last_beat_ts,
                    "last_error": self._last_error}

    # ---- 启停 ----
    def start(self) -> bool:
        """启动心跳线程。已在跑返回 False（幂等），否则 True。"""
        with self._lock:
            if self.running:
                return False
            self._stop_evt.clear()
            self._thread = threading.Thread(
                target=self._run, name="autonomy-heartbeat", daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> bool:
        """请求停止并等线程退出。返回是否在 timeout 内干净退出（幂等）。"""
        with self._lock:
            t = self._thread
        self._stop_evt.set()
        if t is None or not t.is_alive():
            return True
        t.join(timeout)
        return not t.is_alive()

    # ---- 线程体 ----
    def _next_wait_s(self) -> float:
        return self._interval_s * (1.0 + random.uniform(-self._jitter_ratio,
                                                        self._jitter_ratio))

    def _run(self) -> None:
        # 首拍先等一个间隔：服务刚起时（重启循环里）先让系统热身，不立刻行动。
        while not self._stop_evt.wait(self._next_wait_s()):
            try:
                out = self._tick_fn()
                with self._lock:
                    self._beat_count += 1
                    self._last_beat_ts = int(time.time() * 1000)
                if self._on_beat is not None:
                    try:
                        self._on_beat(out)
                    except Exception as e:             # noqa: BLE001
                        self._set_error(f"on_beat 回调失败: {e}")
            except Exception as e:                     # noqa: BLE001
                self._set_error(str(e))
                if self._on_error is not None:
                    try:
                        self._on_error(e)
                    except Exception:                  # noqa: BLE001
                        pass                           # 上报失败不能带崩线程

    def _set_error(self, msg: str) -> None:
        with self._lock:
            self._last_error = msg

    def __enter__(self) -> "Heartbeat":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()
