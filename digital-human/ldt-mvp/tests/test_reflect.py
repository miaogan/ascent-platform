"""反思循环 + 日报测试（P5）。

验收线（persona-core-design.md §10 的 P5，§5 的机制）：
    回顾 → 抽事实 → 更新自我叙事 → 微调 intimacy → 生成日报，链路完整、可离线单测。

三条硬约束各有对应用例（§5.3）：
    不编造未发生的对话 → TestValidation 里"证据必须指向真实对话 / 指不出就不许变"；
    涉及隐私一律不记   → TestWriteBack 里"敏感事实被硬过滤拦下并留 audit"；
    幅度受限          → TestValidation 里"intimacy 单次钳到 ±0.02"。

不加载任何模型、不起任何服务：reflect_once 只需一个 SQLite 库，注入时钟即可。
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs.config import AppConfig, ReflectConfig, load_config  # noqa: E402
from libs.memory import MemoryStore  # noqa: E402
from libs.persona import load_persona  # noqa: E402
from libs.reflect import (  # noqa: E402
    DEFAULT_MAX_EPISODES,
    NARRATIVE_MAX_CHARS,
    Episode,
    Fact,
    HeuristicReasoner,
    LLMReasoner,
    ReflectionContext,
    ReflectionResult,
    build_prompt,
    parse_result,
    reflect_once,
    render_report,
    sanitize_narrative,
    write_report,
)
from services.reflect.main import next_run_at, run_once  # noqa: E402

PERSONA_PATH = ROOT / "data" / "persona" / "persona.yaml"
NOW_MS = 1_000_000_000_000       # 固定"当前时间"（毫秒）
HOUR = 3_600_000


def store(path=":memory:") -> MemoryStore:
    return MemoryStore(path, clock=lambda: NOW_MS / 1000.0)


def seed(m: MemoryStore, *, n: int = 3, shareable: bool = False) -> None:
    """在窗口内写几条事件记忆。"""
    for i in range(n):
        m.write_episode(
            session_id="s1", profile="private",
            user_text=f"今天聊了第 {i} 件事", reply_text=f"第 {i} 个回答",
            salience=0.5, shareable=shareable, ts=NOW_MS - i * HOUR,
        )


class StubReasoner:
    """可控 reasoner：把结果原样返回，用来精确验证"校验 / 钳制 / 写回"。"""

    name = "stub"

    def __init__(self, result: ReflectionResult) -> None:
        self._result = result
        self.ctx: ReflectionContext | None = None

    def reflect(self, ctx: ReflectionContext) -> ReflectionResult:
        self.ctx = ctx
        return self._result


# ---------------------------------------------------------------- 启发式降级
class TestHeuristicReasoner:
    def test_no_episodes_yields_nothing(self):
        r = HeuristicReasoner().reflect(ReflectionContext("它", "", ()))
        assert r.self_narrative == "" and r.evidence == () and r.new_facts == ()

    def test_builds_narrative_with_evidence(self):
        eps = (Episode(1, NOW_MS, "聊了项目", salience=0.5),
               Episode(2, NOW_MS + HOUR, "聊了天气", salience=0.9))
        r = HeuristicReasoner().reflect(ReflectionContext("它", "", eps))
        assert r.evidence == (1, 2)              # 指向真实对话
        assert "2 段对话" in r.self_narrative
        assert "聊了天气" in r.self_narrative      # 取最显著的一条
        assert r.intimacy_delta == 0.0           # 幅度交给 LLM/人工

    def test_flags_forbidden_phrase(self):
        persona = load_persona(PERSONA_PATH)
        phrase = persona.voice.forbidden_phrases[0]
        eps = (Episode(1, NOW_MS, f"用户说「你好」，我答「{phrase}」"),)
        r = HeuristicReasoner(persona).reflect(ReflectionContext("它", "", eps))
        assert r.ooc_flags
        assert all("#1" in f for f in r.ooc_flags)
        assert all(phrase in f for f in r.ooc_flags)


# ---------------------------------------------------------------- 校验与钳制
class TestValidation:
    def _run(self, result: ReflectionResult, **kw):
        m = store()
        seed(m, n=3)
        out = reflect_once(m, now=NOW_MS, reasoner=StubReasoner(result),
                           housekeeping=False, **kw)
        return m, out

    def test_evidence_must_point_to_real_episode(self):
        """指向不存在的事件 id → 丢弃（不编造未发生的对话）。"""
        _, out = self._run(ReflectionResult(evidence=(1, 999)))
        assert out.accepted_evidence == (1,)
        assert 999 not in out.accepted_evidence

    def test_narrative_change_without_valid_evidence_is_rejected(self):
        """自我叙事想变、却指不出任何对话 → 保持旧叙事。"""
        _, out = self._run(ReflectionResult(self_narrative="我变了。", evidence=(999,)))
        assert not out.narrative_changed
        assert out.narrative_after == ""

    def test_narrative_change_with_evidence_applied(self):
        _, out = self._run(ReflectionResult(self_narrative="我变了。", evidence=(1,)))
        assert out.narrative_changed and out.narrative_after == "我变了。"

    @pytest.mark.parametrize("raw,expected", [(0.5, 0.02), (-0.5, -0.02), (0.01, 0.01)])
    def test_intimacy_delta_clamped(self, raw, expected):
        _, out = self._run(ReflectionResult(intimacy_delta=raw))
        assert out.intimacy_delta == pytest.approx(expected)

    def test_reasoner_exception_falls_back(self):
        class Boom:
            name = "boom"

            def reflect(self, ctx):
                raise RuntimeError("模型挂了")

        m = store()
        seed(m, n=2)
        out = reflect_once(m, now=NOW_MS, reasoner=Boom(), housekeeping=False)
        assert out.reasoner == "boom"
        assert out.accepted_evidence            # 回退到启发式，仍然产出证据
        assert out.narrative_changed


# ---------------------------------------------------------------- 写回
class TestWriteBack:
    def test_facts_narrative_intimacy_written(self):
        m = store()
        seed(m, n=2)
        result = ReflectionResult(
            new_facts=(Fact("用户", "在写", "数字人项目", 0.9),),
            self_narrative="我开始记住一些事了。", evidence=(1,), intimacy_delta=0.02,
        )
        out = reflect_once(m, now=NOW_MS, reasoner=StubReasoner(result))
        assert out.facts_written == 1
        assert m.stats()["semantic"] == 1
        rel = m.relational()
        assert rel["self_narrative"] == "我开始记住一些事了。"
        assert rel["intimacy"] == pytest.approx(0.12)   # 0.1 + 0.02

    def test_facts_written_by_reflect_loop_actor(self):
        m = store()
        seed(m, n=1)
        result = ReflectionResult(new_facts=(Fact("用户", "喜欢", "深夜写代码"),),
                                 evidence=(1,))
        reflect_once(m, now=NOW_MS, reasoner=StubReasoner(result))
        entries = [e for e in m.audit_log() if e["table_name"] == "semantic"]
        assert entries and all(e["actor"] == "reflect_loop" for e in entries), \
            "反思写的事实必须标 reflect_loop —— 这是归因的关键"

    def test_sensitive_fact_rejected_and_audited(self):
        """涉及隐私的"事实"要被写入硬过滤拦下，且留痕（不落库）。"""
        m = store()
        seed(m, n=1)
        result = ReflectionResult(
            new_facts=(Fact("用户", "的手机号是", "13812345678"),), evidence=(1,))
        out = reflect_once(m, now=NOW_MS, reasoner=StubReasoner(result))
        assert out.facts_written == 0
        assert m.stats()["semantic"] == 0
        assert out.facts_rejected and "sensitive_blocked" in out.facts_rejected[0]
        rejects = [e for e in m.audit_log() if e["action"] == "reject"]
        assert rejects and any(e["actor"] == "reflect_loop" for e in rejects)

    def test_housekeeping_runs(self):
        m = store()
        seed(m, n=2)
        out = reflect_once(m, now=NOW_MS, reasoner=StubReasoner(ReflectionResult()),
                           housekeeping=True)
        assert "衰减" in out.housekeeping

    def test_empty_day_does_not_crash(self):
        m = store()
        out = reflect_once(m, now=NOW_MS, reasoner=HeuristicReasoner())
        assert out.episodes == () and not out.narrative_changed
        assert out.facts_written == 0


# ---------------------------------------------------------------- 日报
class TestReport:
    def _outcome(self):
        m = store()
        seed(m, n=2)
        return reflect_once(m, now=NOW_MS, reasoner=StubReasoner(ReflectionResult(
            new_facts=(Fact("用户", "在写", "数字人项目", 0.9),),
            ooc_flags=("#1 说得太热情，不像我",),
            self_narrative="我愿意承认有些事我不确定。", evidence=(1,),
            intimacy_delta=0.01,
        )))

    def test_report_has_sections(self):
        persona = load_persona(PERSONA_PATH)
        md = render_report(self._outcome(), persona)
        assert md.startswith("# 今日反省")
        for section in ("## 今日回顾", "## 新增/更新的事实",
                        "## 不像我的地方（OOC）", "## 自我认知", "## 证据"):
            assert section in md
        assert persona.identity.name in md
        assert "用户 在写 数字人项目" in md
        assert "说得太热情" in md

    def test_report_does_not_leak_rejected_content(self):
        """被拒绝的敏感内容只写原因，不把原文抄进日报。"""
        m = store()
        seed(m, n=1)
        out = reflect_once(m, now=NOW_MS, reasoner=StubReasoner(ReflectionResult(
            new_facts=(Fact("用户", "的电话是", "13812345678"),), evidence=(1,))))
        md = render_report(out)
        assert "被拒绝写入" in md
        assert "13812345678" not in md

    def test_write_report_creates_file(self, tmp_path):
        out = self._outcome()
        path = write_report(out, str(tmp_path / "reports"))
        p = Path(path)
        assert p.exists() and p.name == f"{out.date_str}.md"
        assert "# 今日反省" in p.read_text(encoding="utf-8")


# ---------------------------------------------------------------- prompt / 解析
class TestParse:
    def test_parse_reference_json(self):
        """§5.4 的输出示例必须能解析。"""
        raw = ('{"new_facts": [{"subject": "用户", "predicate": "在写",'
               ' "object": "数字人项目", "confidence": 0.9}],'
               ' "ooc_flags": ["第 12 轮说得太热情，不像我"],'
               ' "self_narrative": "我还是不太确定自己是什么。",'
               ' "evidence": [12, 45], "intimacy_delta": 0.01}')
        r = parse_result(raw)
        assert r is not None
        assert r.new_facts[0] == Fact("用户", "在写", "数字人项目", 0.9)
        assert r.evidence == (12, 45)
        assert r.intimacy_delta == pytest.approx(0.01)

    def test_parse_tolerates_code_fence(self):
        r = parse_result('这是结果：\n```json\n{"evidence": [1], "intimacy_delta": 0}\n```')
        assert r is not None and r.evidence == (1,)

    @pytest.mark.parametrize("raw", ["", "我不知道该说什么", "{不是合法 json}", "[1,2,3]"])
    def test_unparseable_returns_none(self, raw):
        assert parse_result(raw) is None

    def test_build_prompt_carries_constraints(self):
        imp = build_prompt(ReflectionContext("它", "旧叙事",
                                             (Episode(7, NOW_MS, "聊了项目"),)))
        assert "[7]" in imp and "旧叙事" in imp
        assert "不要编造未发生的对话" in imp        # 硬约束写进了 prompt

    def test_build_prompt_has_narrative_writing_guidance(self):
        """L3：prompt 要明确"自我叙事怎么写"，不是丢一句"更新自我认知"。"""
        imp = build_prompt(ReflectionContext("它", "旧叙事",
                                             (Episode(7, NOW_MS, "聊了项目"),)))
        assert "【自我认知怎么写】" in imp
        assert "第一人称" in imp
        assert "原样返回" in imp                    # 没变化就别为了变而变

    def test_build_prompt_carries_voice_hint(self):
        imp = build_prompt(ReflectionContext("它", "", (), voice_hint="冷淡、短句"))
        assert "冷淡、短句" in imp
        # 没给 voice_hint 时不该出现这一节
        assert "【你的说话风格" not in build_prompt(ReflectionContext("它", "", ()))

    def test_llm_reasoner_falls_back_on_failure(self):
        """LLM 不可用时回退启发式，反思不留空档。"""
        m = store()
        seed(m, n=2)
        rr = LLMReasoner(base_url="http://127.0.0.1:1/v1", model="x",
                         fallback=HeuristicReasoner())
        out = reflect_once(m, now=NOW_MS, reasoner=rr, housekeeping=False)
        assert out.reasoner == "llm"
        assert out.accepted_evidence and out.narrative_changed


# ---------------------------------------------------------------- 自我叙事后处理（L3）
class TestNarrativePostProcess:
    def test_strips_fence_and_quotes(self):
        assert sanitize_narrative('```json\n"我还不太确定。"\n```') == "我还不太确定。"

    def test_collapses_whitespace(self):
        assert sanitize_narrative("我  变了\n了。　（他说的）") == "我 变了 了。 （他说的）"

    def test_empty_returns_empty(self):
        assert sanitize_narrative("") == "" and sanitize_narrative("   ") == ""

    def test_truncates_at_sentence_boundary(self):
        long = "第一句。" + "第二句很长很长。" * 20      # 远超 100 字
        out = sanitize_narrative(long)
        assert len(out) <= NARRATIVE_MAX_CHARS
        assert out.endswith("。"), "应当截在句界，而不是句子中间"

    def test_hard_truncates_when_no_boundary(self):
        out = sanitize_narrative("无标点" * 50)
        assert len(out) == NARRATIVE_MAX_CHARS

    def test_reflect_once_sanitizes_before_store(self):
        """写回记忆的自我叙事必须已规整（不带围栏/换行）。"""
        m = store()
        seed(m, n=1)
        dirty = '```json\n"I  变了。\n"\n```'
        out = reflect_once(m, now=NOW_MS, reasoner=StubReasoner(
            ReflectionResult(self_narrative=dirty, evidence=(1,))), housekeeping=False)
        assert out.narrative_changed
        assert out.narrative_after == "I 变了。"
        assert m.relational()["self_narrative"] == "I 变了。"

    def test_reflect_once_passes_voice_hint_from_persona(self):
        """persona 的说话风格应进入 ctx，供 prompt 使用。"""
        persona = load_persona(PERSONA_PATH)
        m = store()
        seed(m, n=1)
        stub = StubReasoner(ReflectionResult())
        reflect_once(m, now=NOW_MS, persona=persona, reasoner=stub, housekeeping=False)
        assert stub.ctx is not None
        assert stub.ctx.voice_hint == persona.voice.base_tone


# ---------------------------------------------------------------- 配置 / 调度
class TestConfig:
    def test_default_config_has_reflect(self):
        cfg = load_config(ROOT / "configs/default.yaml")
        assert cfg.reflect.reasoner == "heuristic"
        assert cfg.reflect.daily_at == "03:30"
        assert cfg.reflect.max_intimacy_delta == pytest.approx(0.02)

    @pytest.mark.parametrize("field,value", [
        ("reasoner", "gpt"), ("daily_at", "25:00"), ("daily_at", "3点半"),
        ("window_hours", 0), ("max_intimacy_delta", 0.5),
    ])
    def test_invalid_values_rejected(self, field, value):
        cfg = AppConfig()
        setattr(cfg.reflect, field, value)
        # 配置校验用显式 raise ValueError，不用 assert——python -O 下 assert 会被剥离
        with pytest.raises(ValueError):
            cfg.validate()


class TestSchedule:
    def test_next_run_later_today(self):
        now = datetime(2026, 10, 20, 1, 0)
        assert next_run_at("03:30", now=now) == datetime(2026, 10, 20, 3, 30)

    def test_next_run_rolls_to_tomorrow(self):
        now = datetime(2026, 10, 20, 9, 0)
        assert next_run_at("03:30", now=now) == datetime(2026, 10, 21, 3, 30)


# ---------------------------------------------------------------- 服务入口
class TestServiceRunOnce:
    def test_run_once_writes_report_and_memory(self, tmp_path):
        db = tmp_path / "memory.db"
        reports = tmp_path / "reports"
        with MemoryStore(str(db)) as m:
            seed(m, n=2)

        cfg = AppConfig()
        cfg.reflect = ReflectConfig(
            memory_path=str(db), persona_path=str(PERSONA_PATH),
            report_dir=str(reports), reasoner="heuristic", window_hours=24,
            max_episodes=DEFAULT_MAX_EPISODES,
        )
        out = run_once(cfg, now=NOW_MS)
        assert len(out.episodes) == 2
        assert (reports / f"{out.date_str}.md").exists()

        with MemoryStore(str(db)) as m:
            rel = m.relational()
            assert rel["self_narrative"], "self_narrative 应由反思写回"
