"""目标变更授权、定点替换、语义预审降级。

这组覆盖三件互相独立但同属"改错了很难回头"的东西：

1. **目标变更授权**：改「要做什么」比改「怎么做」危险，因为后续所有改动都会朝新目标去。
   保守人格必须在**调用 LLM 之前**被拦（0 次调用、0 行改动）。
2. **定点替换**：`old` 找不到或多处命中都必须拒绝——模糊匹配会改到不该改的地方。
3. **预审降级**：审核通道不可用时只能出 ``needs_human``，绝不能降级成 approve。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.code_proposal import Proposal, gate_check  # noqa: E402
from libs.engineering_policy import EngineeringPolicy, is_intent_doc  # noqa: E402
from libs.intent_review import ReviewVerdict, review_proposal  # noqa: E402
from scripts.propose_code_change import (  # noqa: E402
    PatchApplyError, apply_text_patches, parse_patches)


def _pol(**kw) -> EngineeringPolicy:
    base = dict(persona_id="t", stance="balanced", score=0.0,
                max_diff_lines=100, max_files=3, require_tests_green=True,
                allow_delete=False, allow_test_edit=False, allow_intent_edit=False)
    base.update(kw)
    return EngineeringPolicy(**base)


class TestIntentDocs:
    def test_intent_doc_recognised(self):
        assert is_intent_doc("digital-human/docs/current/architecture.md")
        assert is_intent_doc("./digital-human/docs/research/persona-core-design.md")
        assert not is_intent_doc("digital-human/docs/research/wheel-audit.md")

    def test_conservative_cannot_touch_intent(self):
        p = _pol(stance="conservative", allow_intent_edit=False)
        ok, why = p.path_allowed("digital-human/docs/current/architecture.md")
        assert not ok and "目标变更授权" in why

    def test_bold_can_touch_intent(self):
        p = _pol(stance="bold", allow_intent_edit=True)
        assert p.path_allowed("digital-human/docs/current/architecture.md")[0]

    def test_ordinary_doc_is_not_intent(self):
        p = _pol(allow_intent_edit=False)
        assert p.path_allowed("digital-human/docs/research/wheel-audit.md")[0]

    def test_gate_marks_intent_change_as_top_risk(self):
        prop = Proposal(proposal_id="p", persona_id="t", stance="bold",
                        task="x", worktree="")
        p = _pol(stance="bold", allow_intent_edit=True, require_tests_green=False)
        ok, _, risks = gate_check(
            prop,
            "",
            p,
            ("digital-human/docs/current/architecture.md",),
            5,
            5,
        )
        assert ok
        assert any("intent_change" in r for r in risks)
        assert any("判断基准" in r for r in risks)


class TestPatchApply:
    OLD = "第一段\n第二段\n第三段\n"

    def test_single_replacement(self):
        out = apply_text_patches(self.OLD, [{"old": "第二段", "new": "改过的第二段"}])
        assert out == "第一段\n改过的第二段\n第三段\n"

    def test_delete_fragment(self):
        out = apply_text_patches(self.OLD, [{"old": "第二段\n", "new": ""}])
        assert out == "第一段\n第三段\n"

    def test_missing_old_is_rejected(self):
        with pytest.raises(PatchApplyError, match="找不到"):
            apply_text_patches(self.OLD, [{"old": "不存在的段落", "new": "x"}])

    def test_ambiguous_old_is_rejected(self):
        """同一片段出现两次必须拒绝——模糊匹配会改到不该改的地方。"""
        old = "重复\n重复\n"
        with pytest.raises(PatchApplyError, match="歧义"):
            apply_text_patches(old, [{"old": "重复", "new": "改"}])

    def test_empty_patches_rejected(self):
        with pytest.raises(PatchApplyError, match="没有给出"):
            apply_text_patches(self.OLD, [])

    def test_parse_from_fenced_json(self):
        raw = '```json\n{"patches": [{"old": "a", "new": "b"}]}\n```'
        assert parse_patches(raw) == [{"old": "a", "new": "b"}]

    def test_parse_from_chatty_output(self):
        raw = '好的，改动如下：\n{"patches": [{"old": "a", "new": "b"}]}\n希望有用。'
        assert parse_patches(raw) == [{"old": "a", "new": "b"}]

    def test_parse_without_patches_raises(self):
        with pytest.raises(PatchApplyError):
            parse_patches('{"foo": 1}')


class TestReviewFallback:
    def _prop(self):
        return Proposal(proposal_id="p", persona_id="johnny", stance="bold",
                        task="改目标", worktree="", diff="+x", added=1,
                        files=("digital-human/docs/current/architecture.md",),
                        intent_change=True,
                        intent_files=("digital-human/docs/current/architecture.md",))

    def test_no_chat_degrades_to_needs_human(self):
        """审核通道不可用 → needs_human。绝不能降级成 approve。"""
        rv = review_proposal(self._prop(), None, policy=_pol())
        assert rv.verdict == "needs_human"
        assert not rv.ok

    def test_chat_exception_degrades(self):
        class Bad:
            name = "bad"
            def complete(self, msgs):
                raise RuntimeError("boom")
        rv = review_proposal(self._prop(), Bad(), policy=_pol())
        assert rv.verdict == "needs_human"

    def test_unparsable_output_degrades(self):
        class Chatty:
            name = "chatty"
            def complete(self, msgs):
                return "我觉得还行吧"
        rv = review_proposal(self._prop(), Chatty(), policy=_pol())
        assert rv.verdict == "needs_human"

    def test_parses_reject_verdict(self):
        class Rejecter:
            name = "rj"
            def complete(self, msgs):
                return '{"verdict": "reject", "reasons": ["推翻既定决策"], "risks": ["口径漂移"]}'
        rv = review_proposal(self._prop(), Rejecter(), policy=_pol())
        assert rv.verdict == "reject"
        assert "推翻既定决策" in rv.reasons
        assert "口径漂移" in rv.risks

    def test_unknown_verdict_normalised(self):
        class Weird:
            name = "w"
            def complete(self, msgs):
                return '{"verdict": "maybe"}'
        rv = review_proposal(self._prop(), Weird(), policy=_pol())
        assert rv.verdict == "needs_human"
