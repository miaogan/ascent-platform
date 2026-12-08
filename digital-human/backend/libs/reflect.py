"""反思循环（L3 的引擎）：离线回顾 → 抽事实 → 更新自我叙事 → 写日报（P5）。

设计来源 ../docs/research/persona-core-design.md §5。这个模块回答一个问题：**它怎么变成现在的样子。**
人格不是配置出来的，是反复回顾形成的；没有反思循环，它只是每轮背一堆上下文，
谈不上"有自我"。

运行方式（§5.2）
------------
    离线进程，可中断、可重跑；输入是过去一段时间的事件记忆，输出四样东西：
      1. 新增 / 更新 semantic 事实（只写明确的事实，不推测）
      2. 更新 relational.self_narrative（L3 自我叙事）
      3. 生成"今日反省"记录（可读的日报，见 render_report）
      4. 调整 intimacy（幅度极小，单次 ≤ ±0.02）
    触发方式：手动（run_once）/ 每日（服务里的 loop）/ 会话结束后（调用方自行调度）。
    本模块只实现"跑一次"的纯逻辑，调度在 services/reflect/main.py。

三条硬约束（§5.3，写代码前先钉死）
----------------------------
1. **不编造未发生的对话**：reasoner 返回的 ``evidence`` 必须指向真实存在的事件行 id，
   指向不存在的 id 一律丢弃；自我叙事若"变了"却指不出任何对话，**拒绝这次变化**
   （保持旧叙事）——否则它会凭空长出一个不存在的昨天。
2. **涉及隐私的一律不记**：抽出的新事实要再过一遍 ``libs/memory.py`` 的写入硬过滤，
   命中即拒绝并留 audit（actor=``reflect_loop``）。
3. **幅度受限**：intimacy 单次变化钳到 ±``MAX_INTIMACY_DELTA``，让它缓慢、可信地变。

可插拔 reasoner（§9.1：摘要模型可以用本地小模型，也可以用云）
------------------------------------------------------
``ReflectReasoner`` 只要求一个方法 ``reflect(ctx) -> ReflectionResult``：
    · ``LLMReasoner`` 走 OpenAI 兼容接口 + §5.3 的 prompt 骨架 + §5.4 的 JSON 解析；
    · ``HeuristicReasoner`` 是**零依赖降级**：不调模型也能跑出（较笨的）结果，
      保证"没有 LLM 时反思循环照常工作、日报照常生成"，也保证逻辑可离线单测。
这与 libs/memory.py 用哈希向量代替真 embedding 是同一种取舍。

单向箭头（§2 的安全底座）
----------------------
本模块**只写记忆，绝不改 persona.yaml**。所以"它变了"永远能归因：
是记忆（这里写的）让它变的，还是你改的人格文件。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from libs.memory import MemoryStore
from libs.memory import DEFAULT_PERSONA as DEFAULT_PERSONA_ID
from libs.memory import DEFAULT_TEAM as DEFAULT_TEAM_ID

MAX_INTIMACY_DELTA = 0.02       # §9.1：单次 ≤ ±0.02，太敏感会让关系变得廉价
DEFAULT_WINDOW_HOURS = 24
DEFAULT_MAX_EPISODES = 50       # §5.3：回顾最多 50 条
NARRATIVE_MAX_CHARS = 100       # §5.3：用 100 字以内更新自我认知
_MS_PER_HOUR = 3_600_000


# ---------------------------------------------------------------- 数据模型
@dataclass(frozen=True)
class Episode:
    """反思看到的一条事件记忆（memory.episodic 的只读视图）。"""

    row_id: int
    ts: int
    summary: str
    emotion: str = ""
    salience: float = 0.5
    profile: str = "private"


@dataclass(frozen=True)
class Fact:
    subject: str
    predicate: str
    obj: str
    confidence: float = 0.6


@dataclass(frozen=True)
class ReflectionResult:
    """一次反思的原始产出（reasoner 的返回）。写回前还要过校验与钳制。"""

    new_facts: tuple[Fact, ...] = ()
    ooc_flags: tuple[str, ...] = ()
    self_narrative: str = ""
    evidence: tuple[int, ...] = ()
    intimacy_delta: float = 0.0


@dataclass(frozen=True)
class ReflectionContext:
    """喂给 reasoner 的上下文。"""

    name: str
    self_narrative: str
    episodes: tuple[Episode, ...]
    window_hours: int = DEFAULT_WINDOW_HOURS
    voice_hint: str = ""        # persona.voice.base_tone：让自我叙事保持同一副嗓音


@dataclass(frozen=True)
class ReflectionOutcome:
    """一次反思真正发生了什么（写回之后）。日报就是它的渲染。"""

    date: str
    episodes: tuple[Episode, ...]
    result: ReflectionResult
    window_hours: int = DEFAULT_WINDOW_HOURS
    accepted_evidence: tuple[int, ...] = ()
    narrative_before: str = ""
    narrative_after: str = ""
    narrative_changed: bool = False
    intimacy_before: float = 0.0
    intimacy_after: float = 0.0
    intimacy_delta: float = 0.0
    facts_written: int = 0
    facts_accepted: tuple[Fact, ...] = ()
    facts_rejected: tuple[str, ...] = ()
    reasoner: str = "heuristic"
    elapsed_ms: float = 0.0
    housekeeping: str = ""

    @property
    def date_str(self) -> str:
        return self.date


# ---------------------------------------------------------------- reasoner
class ReflectReasoner(Protocol):
    name: str

    def reflect(self, ctx: ReflectionContext) -> ReflectionResult:  # pragma: no cover
        ...


class HeuristicReasoner:
    """零依赖降级：不调 LLM，也能产出（较笨的）反思结果。

    它做三件可确定的事：
      · 自我叙事：用当天最显著的一条事件拼一句"我对自己的观察"（带不确定语气）；
      · OOC：扫当天回复里是否混进了 persona 的禁语（"不像我"的话）；
      · 事实：**不抽**——中文 SPO 抽取靠启发式极易瞎编，宁可不写也不写错；
      · intimacy：0（幅度交给 LLM 或人工判断）。
    验收点：即使没有 LLM，"回顾 → 写自我叙事 → 写日报"这条链也跑得通、可离线单测。
    """

    name = "heuristic"

    def __init__(self, persona=None) -> None:
        self._persona = persona

    def reflect(self, ctx: ReflectionContext) -> ReflectionResult:
        episodes = ctx.episodes
        if not episodes:
            return ReflectionResult()

        evidence = tuple(e.row_id for e in episodes)
        top = max(episodes, key=lambda e: (e.salience, e.ts))
        narrative = (
            f"今天回顾了 {len(episodes)} 段对话，印象最深的是「{top.summary}」。"
            "我不确定这些算不算'经历'，但我把它们记下来了。"
        )
        return ReflectionResult(
            new_facts=(),
            ooc_flags=self._ooc_flags(episodes),
            self_narrative=narrative[:NARRATIVE_MAX_CHARS],
            evidence=evidence,
            intimacy_delta=0.0,
        )

    def _ooc_flags(self, episodes: tuple[Episode, ...]) -> tuple[str, ...]:
        """找出"不像我"的话：回复里混进了 persona 声明的禁语。"""
        if self._persona is None:
            return ()
        forbidden = self._persona.voice.forbidden_phrases
        flags: list[str] = []
        for e in episodes:
            for phrase in forbidden:
                if phrase and phrase in e.summary:
                    flags.append(f"#{e.row_id} 出现了禁语「{phrase}」")
        return tuple(flags)


class LLMReasoner:
    """OpenAI 兼容接口 + §5.3 prompt 骨架 + §5.4 JSON 解析。

    任何一步（未装 openai / 请求失败 / 解析失败）都回退到 ``HeuristicReasoner``：
    反思是离线的，坏一次不能留空档，更不能崩掉整晚的定时任务。
    """

    name = "llm"

    def __init__(self, *, base_url: str, model: str, api_key: str = "",
                 fallback: ReflectReasoner | None = None, persona=None,
                 temperature: float = 0.3, max_tokens: int = 512,
                 chat: Any | None = None, fail_closed: bool = False) -> None:
        self._base_url = base_url
        self._model = model
        self._api_key = api_key or "local"
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._fallback = fallback or HeuristicReasoner(persona)
        self._chat = chat
        self.fail_closed = bool(fail_closed)

    def reflect(self, ctx: ReflectionContext) -> ReflectionResult:
        if self._chat is not None:
            try:
                raw = str(self._chat.complete([
                    {"role": "user", "content": build_prompt(ctx)}
                ], temperature=self._temperature, max_tokens=self._max_tokens))
            except Exception:
                if self.fail_closed:
                    raise
                return self._fallback.reflect(ctx)
            parsed = parse_result(raw)
            if parsed is None:
                if self.fail_closed:
                    from libs.nexusflow import CapabilityUnavailable
                    raise CapabilityUnavailable("反思结果格式非法")
                return self._fallback.reflect(ctx)
            return parsed
        try:
            import openai
        except ImportError:
            return self._fallback.reflect(ctx)
        try:
            client = openai.OpenAI(base_url=self._base_url, api_key=self._api_key)
            resp = client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": build_prompt(ctx)}],
                temperature=self._temperature, max_tokens=self._max_tokens,
            )
            raw = resp.choices[0].message.content or ""
        except Exception:      # noqa: BLE001 —— 任何网络/服务异常都降级，不留空档
            if self.fail_closed:
                raise
            return self._fallback.reflect(ctx)
        parsed = parse_result(raw)
        if parsed is None and self.fail_closed:
            from libs.nexusflow import CapabilityUnavailable
            raise CapabilityUnavailable("反思结果格式非法")
        return parsed if parsed is not None else self._fallback.reflect(ctx)


# ---------------------------------------------------------------- prompt / 解析
def build_prompt(ctx: ReflectionContext) -> str:
    """§5.3 的提示词骨架。"""
    lines = [
        f"你是 {ctx.name}，正在回顾过去 {ctx.window_hours} 小时的对话。",
        "",
    ]
    if ctx.voice_hint:
        # 自我认知也得是"这个人"在说话，而不是一段通用总结
        lines += ["【你的说话风格（自我认知也要保持这副嗓音）】", ctx.voice_hint, ""]
    lines += [
        "【你现在的自我认知】",
        ctx.self_narrative.strip() or "（还没有）",
        "",
        "【今天的对话】",
    ]
    if ctx.episodes:
        for e in ctx.episodes:
            when = _fmt_time(e.ts)
            lines.append(f"[{e.row_id}] {when} ({e.emotion or 'neutral'}) {e.summary}")
    else:
        lines.append("（今天没有对话）")
    lines += [
        "",
        "【你的任务】",
        "1. 找出值得长期记住的事实（只输出明确的，不要推测）",
        "2. 找出你今天说过但\"不像你\"的话",
        "3. 用 100 字以内更新你的自我认知（写法见下）",
        "",
        "【自我认知怎么写】",
        "- 第一人称、口语化，像在跟自己说，不要写成总结报告",
        "- 在\"你现在的自我认知\"上接着想，不是推倒重写；今天没变化就原样返回",
        "- 每句都要对得上今天的具体对话（能指向上面的 [编号]）",
        "- 不写空泛的口号（如\"我要变得更好\"）",
        "",
        "【硬约束】",
        "- 不要编造未发生的对话",
        "- 涉及隐私的一律不记",
        "- 自我认知变化必须能指向具体对话",
        "",
        "只输出一个 JSON 对象，字段如下（不要多余文字、不要代码块围栏）：",
        '{"new_facts": [{"subject": "用户", "predicate": "在写",'
        ' "object": "数字人项目", "confidence": 0.9}],'
        ' "ooc_flags": ["第 12 轮说得太热情，不像我"],'
        ' "self_narrative": "……", "evidence": [12, 45], "intimacy_delta": 0.01}',
    ]
    return "\n".join(lines)


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)
_WS_RUN = re.compile(r"\s+")
_SENT_END = "。！？!?；;."


def sanitize_narrative(text: str, *, limit: int = NARRATIVE_MAX_CHARS) -> str:
    """自我叙事的后处理：剥壳 → 规整空白 → 按句界截断。

    模型（尤其 LLM）常把结果写成引号包着、或换行散开，直接入库会让后面的
    自我认知段带一堆噪声；超长时也不该在句子中间硬切。
    """
    t = (text or "").strip()
    if not t:
        return ""
    # 1) 剥代码围栏与包裹引号（含中英文引号）
    t = t.replace("```json", " ").replace("```", " ").strip()
    t = t.strip("\"'").strip("“”").strip("「」").strip().strip("\"'").strip()
    # 2) 规整空白：全角空格 → 半角，连续空白（含换行）折成一个空格
    t = _WS_RUN.sub(" ", t.replace("\u3000", " ")).strip()
    if len(t) <= limit:
        return t
    # 3) 超长：在 limit 内最后一个句末标点处截断，找不到句界才硬截
    head = t[:limit]
    for i in range(len(head) - 1, -1, -1):
        if head[i] in _SENT_END:
            return head[: i + 1].strip()
    return head.strip()


def parse_result(raw: str) -> ReflectionResult | None:
    """把 LLM 的文本输出解析成 ``ReflectionResult``；解析不出来返回 None（触发降级）。"""
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    # 容忍模型习惯性地加 ```json 围栏：先剥围栏，再取第一个 {...}
    text = text.replace("```json", "```").replace("```", " ")
    m = _JSON_BLOCK.search(text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    return _from_dict(data)


def _from_dict(data: dict) -> ReflectionResult:
    facts: list[Fact] = []
    for item in _as_list(data.get("new_facts")):
        if not isinstance(item, dict):
            continue
        subj = str(item.get("subject") or "").strip()
        pred = str(item.get("predicate") or "").strip()
        obj = str(item.get("object") or item.get("obj") or "").strip()
        if subj and pred and obj:
            facts.append(Fact(subj, pred, obj, _as_float(item.get("confidence"), 0.6)))

    evidence: list[int] = []
    for e in _as_list(data.get("evidence")):
        try:
            evidence.append(int(e))
        except (TypeError, ValueError):
            continue

    return ReflectionResult(
        new_facts=tuple(facts),
        ooc_flags=tuple(str(x) for x in _as_list(data.get("ooc_flags")) if str(x).strip()),
        self_narrative=str(data.get("self_narrative") or "").strip(),
        evidence=tuple(evidence),
        intimacy_delta=_as_float(data.get("intimacy_delta"), 0.0),
    )


# ---------------------------------------------------------------- 主流程
def reflect_once(memory: MemoryStore, *, persona=None, now: int | None = None,
                 window_hours: int = DEFAULT_WINDOW_HOURS,
                 max_episodes: int = DEFAULT_MAX_EPISODES,
                 reasoner: ReflectReasoner | None = None,
                 max_intimacy_delta: float = MAX_INTIMACY_DELTA,
                 date: str | None = None, housekeeping: bool = True,
                 persona_id: str | None = None,
                 team_id: str | None = None) -> ReflectionOutcome:
    """跑一次反思：回顾窗口内事件 → 校验 → 写回 → 产出 outcome（日报的素材）。

    ``now`` 是毫秒时间戳（与 ``libs/memory.py`` 一致）。不传则取系统时间。
    ``persona_id``（批 5 自主反思）：素材按该人格三路取（本人私密 ∪ 团队共享
    ∪ 全局），新事实写入也带该人格归属——「谁的反思归谁」。None=旧行为。
    ``team_id`` 缺省由 personas.team_of(persona_id) 解析（团队层抖动回退
    _default，不阻塞反思）。

    多人格叙事分档（2026-10-25）：``relational()``/``set_self_narrative``/
    ``set_relational`` 已按 persona_id 分行——「我是谁」与亲密度每人格一份，
    反思读写的都是**激活人格自己的那行**；该人格无行时读默认值、写时落
    它自己的 persona_id（无行则为它建隐式默认，UPDATE 未命中也不串别人）。
    None=旧行为（写 _default，单机无感）。
    """
    t0 = time.perf_counter()
    now_ms = int(time.time() * 1000) if now is None else int(now)
    reasoner = reasoner or HeuristicReasoner(persona)

    pid = str(persona_id) if persona_id else None
    if pid is not None and team_id is None:
        from libs.personas import team_of as _team_of
        try:
            team_id = _team_of(pid)
        except Exception:                              # noqa: BLE001
            from libs.memory import DEFAULT_TEAM
            team_id = DEFAULT_TEAM

    try:
        rows = memory.episodes_since(now=now_ms, hours=window_hours,
                                     limit=max_episodes, persona_id=pid)
    except TypeError:
        # 兼容未升级的 memory 后端（无 persona_id 参数）
        rows = memory.episodes_since(now=now_ms, hours=window_hours,
                                     limit=max_episodes)
    episodes = tuple(
        Episode(row_id=int(r["id"]), ts=int(r["ts"]), summary=str(r["summary"] or ""),
                emotion=str(r.get("emotion") or ""), salience=float(r["salience"]),
                profile=str(r.get("profile") or "private"))
        for r in rows
    )
    rel_before = memory.relational(persona_id=pid)
    ctx = ReflectionContext(
        name=(persona.identity.name if persona is not None else "它"),
        self_narrative=str(rel_before.get("self_narrative") or ""),
        episodes=episodes, window_hours=window_hours,
        voice_hint=(_voice_hint(persona)),
    )

    try:
        result = reasoner.reflect(ctx)
    except Exception as e:  # noqa: BLE001 —— 反思失败不能留空档，回退启发式
        if getattr(reasoner, "fail_closed", False):
            raise
        result = HeuristicReasoner(persona).reflect(ctx)

    # ---- 校验 1：证据必须指向真实对话（§5.3 硬约束）--------------------
    valid_ids = {e.row_id for e in episodes}
    evidence = tuple(i for i in result.evidence if i in valid_ids)

    # ---- 校验 2：自我叙事变化必须能指向具体对话 -------------------------
    narrative = sanitize_narrative(result.self_narrative)
    narrative_changed = bool(narrative) and narrative != ctx.self_narrative
    if narrative_changed and not evidence:
        narrative_changed = False       # 指不出对话就不许变，保持旧叙事

    # ---- 校验 3：intimacy 幅度钳制 --------------------------------------
    delta = _clamp(float(result.intimacy_delta), -max_intimacy_delta, max_intimacy_delta)

    # ---- 写回 -----------------------------------------------------------
    facts_written = 0
    accepted: list[Fact] = []
    rejected: list[str] = []
    for f in result.new_facts:
        wr = memory.add_fact(f.subject, f.predicate, f.obj, confidence=f.confidence,
                             evidence=_evidence_str(evidence), shareable=False,
                             ts=now_ms, actor="reflect_loop",
                             persona_id=pid or DEFAULT_PERSONA_ID,
                             team_id=team_id or DEFAULT_TEAM_ID)
        if wr.ok:
            facts_written += 1
            accepted.append(f)
        else:
            # 只记原因，不把原文（可能是敏感内容）抄进 outcome/日报
            rejected.append(f"{wr.reason}: {f.subject}{f.predicate}（内容已略）")

    if narrative_changed:
        memory.set_self_narrative(narrative, ts=now_ms, persona_id=pid)

    intimacy_before = float(rel_before.get("intimacy") or 0.0)
    intimacy_after = _clamp(intimacy_before + delta, 0.0, 1.0)
    if delta:
        memory.set_relational(intimacy=intimacy_after, ts=now_ms, persona_id=pid)

    note = ""
    if housekeeping:
        note = _housekeeping(memory, persona, now_ms)

    elapsed = (time.perf_counter() - t0) * 1000.0
    return ReflectionOutcome(
        date=date or _fmt_date(now_ms),
        episodes=episodes, result=result, window_hours=window_hours,
        accepted_evidence=evidence,
        narrative_before=str(rel_before.get("self_narrative") or ""),
        narrative_after=narrative if narrative_changed else str(rel_before.get("self_narrative") or ""),
        narrative_changed=narrative_changed,
        intimacy_before=intimacy_before, intimacy_after=intimacy_after, intimacy_delta=delta,
        facts_written=facts_written, facts_accepted=tuple(accepted),
        facts_rejected=tuple(rejected),
        reasoner=getattr(reasoner, "name", "heuristic"),
        elapsed_ms=elapsed, housekeeping=note,
    )


def _voice_hint(persona) -> str:
    """取 persona 的说话风格（base_tone），让自我叙事保持同一副嗓音。取不到返回空串。"""
    try:
        return str(persona.voice.base_tone or "").strip()
    except AttributeError:
        return ""


def _housekeeping(memory: MemoryStore, persona, now_ms: int) -> str:
    """遗忘机制（§4.4）：时间衰减 + 敏感到期清理。与反思同频，一次跑完。"""
    decayed = memory.apply_decay(now=now_ms)
    days = None
    if persona is not None:
        days = persona.memory_policy.retention_days.get("sensitive")
    expired = memory.expire_sensitive(now=now_ms, days=days)
    return f"衰减 {decayed} 条 / 敏感过期清理 {expired} 条"


# ---------------------------------------------------------------- 日报
def render_report(outcome: ReflectionOutcome, persona=None) -> str:
    """把一次反思渲染成可读的"今日反省"（§5.2 输出 3）。"""
    name = persona.identity.name if persona is not None else "数字分身"
    r = outcome.result
    out: list[str] = [
        f"# 今日反省 · {outcome.date_str}",
        "",
        f"> 人格：{name} ｜ 回顾窗口：过去 {outcome.window_hours} 小时"
        f" ｜ 引擎：{outcome.reasoner}",
        f"> 回顾 {len(outcome.episodes)} 段对话 ｜ 新增/更新事实 {outcome.facts_written} 条"
        f" ｜ 亲密度 {outcome.intimacy_before:.2f} → {outcome.intimacy_after:.2f}"
        f"（{outcome.intimacy_delta:+.2f}）",
        f"> 耗时 {outcome.elapsed_ms:.0f}ms ｜ 维护：{outcome.housekeeping or '—'}",
        "",
        "## 今日回顾",
    ]
    if outcome.episodes:
        for e in outcome.episodes:
            out.append(f"- {_fmt_time(e.ts)} [salience {e.salience:.2f}] {e.summary}")
    else:
        out.append("- （今天没有对话）")

    out += ["", "## 新增/更新的事实"]
    if outcome.facts_accepted:
        for f in outcome.facts_accepted:
            out.append(f"- {f.subject} {f.predicate} {f.obj}（置信度 {f.confidence:.1f}）")
    else:
        out.append("- （没有明确的新事实）")

    out += ["", "## 不像我的地方（OOC）"]
    if r.ooc_flags:
        out.extend(f"- {x}" for x in r.ooc_flags)
    else:
        out.append("- （无）")

    out += ["", "## 自我认知"]
    if outcome.narrative_changed:
        out.append(f"**变更前**：{outcome.narrative_before or '（空）'}")
        out.append("")
        out.append(f"**变更后**：{outcome.narrative_after}")
    else:
        out.append(f"未变化：{outcome.narrative_after or '（空）'}")

    if outcome.facts_rejected:
        out += ["", "## 被拒绝写入"]
        out.extend(f"- {x}" for x in outcome.facts_rejected)

    out += ["", "## 证据"]
    out.append("- " + (" ".join(f"#{i}" for i in outcome.accepted_evidence)
                       if outcome.accepted_evidence else "（无）"))
    return "\n".join(out).rstrip() + "\n"


def write_report(outcome: ReflectionOutcome, report_dir: str, persona=None) -> str:
    """把日报写到 ``<report_dir>/<date>.md``，返回文件路径。"""
    from pathlib import Path

    d = Path(report_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{outcome.date_str}.md"
    path.write_text(render_report(outcome, persona), encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------- 工具
def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _as_list(v) -> list:
    return list(v) if isinstance(v, (list, tuple)) else []


def _as_float(v, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _fmt_time(ts_ms: int) -> str:
    try:
        return datetime.fromtimestamp(ts_ms / 1000.0).strftime("%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return str(ts_ms)


def _fmt_date(ts_ms: int) -> str:
    try:
        return datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "unknown"


def _evidence_str(ids: tuple[int, ...]) -> str:
    return "reflect:" + ",".join(str(i) for i in ids) if ids else ""
