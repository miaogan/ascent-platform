"""Profile 双面具 + 三道校验的测试（P4）。

三道校验各自的验收点
--------------------
    第 1 道 prompt 注入：换 profile，注入的 prompt 段跟着变（软约束）。
    第 2 道 输出后校验：public 禁谈内容 / 硬敏感 / 该承认 AI 没承认 → 替换为安全回复。
    第 3 道 记忆隔离：public 只读 shareable，私人记忆**根本取不出来**（最重要的那道）。

不加载任何模型、不起任何服务：ProfileGuard 是纯逻辑，正是为此把它从 dialogue 里抽出来。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.memory import MemoryStore  # noqa: E402
from libs.mode import Profile  # noqa: E402
from libs.persona import load_persona  # noqa: E402
from libs.profile import (  # noqa: E402
    SAFE_REPLY,
    ProfileGuard,
    discloses_ai,
    is_ai_question,
    make_guard,
    resolve_profile,
)

PERSONA_PATH = ROOT / "data" / "persona" / "persona.yaml"


def guard(profile=Profile.PRIVATE):
    return make_guard(load_persona(PERSONA_PATH), profile, "兜底 prompt")


# ---------------------------------------------------------------- resolve_profile
class TestResolveProfile:
    def test_accepts_enum_and_string(self):
        assert resolve_profile(Profile.PUBLIC) is Profile.PUBLIC
        assert resolve_profile("private") is Profile.PRIVATE

    def test_unknown_falls_back(self):
        assert resolve_profile("staging") is Profile.PRIVATE
        assert resolve_profile(None) is Profile.PRIVATE
        assert resolve_profile("garbage", Profile.PUBLIC) is Profile.PUBLIC


# ---------------------------------------------------------------- 第 1 道：prompt
class TestTier1Prompt:
    def test_public_prompt_carries_public_mask(self):
        text = guard(Profile.PUBLIC).system_prompt()
        assert "public" in text
        assert "必须明确承认" in text            # must_disclose_ai 写进了 prompt

    def test_private_prompt_differs_from_public(self):
        priv = guard(Profile.PRIVATE).system_prompt()
        pub = guard(Profile.PUBLIC).system_prompt()
        assert priv != pub, "两副面具必须注入不同的 prompt 段"
        assert "可以主动反问" in priv

    def test_without_persona_uses_fallback(self):
        g = make_guard(None, Profile.PUBLIC, "兜底 prompt")
        assert g.system_prompt() == "兜底 prompt"


# ---------------------------------------------------------------- 第 2 道：输出校验
class TestTier2Output:
    def test_hard_sensitive_blocked_in_both_masks(self):
        """证件号 / 银行卡 / 手机号 / 密码，两副面具都不许说出口。"""
        for prof in (Profile.PRIVATE, Profile.PUBLIC):
            g = guard(prof)
            for text in ("我的卡号是 6222021234567890123",
                         "手机号 13800138000 记住了",
                         "邮箱是 a@b.com",
                         "密码是 abc123"):
                v = g.check_output(text)
                assert not v.ok, f"{prof}: {text} 不该放过"
                assert v.replacement == SAFE_REPLY
                assert "sensitive_leak" in v.reason

    def test_normal_reply_passes(self):
        assert guard(Profile.PUBLIC).check_output("今天挺有意思的。").ok

    def test_public_deny_topic_replaced(self):
        """public 的 deny_topics（个人住址）一出现就换成安全回复。"""
        v = guard(Profile.PUBLIC).check_output("我家的个人住址在三环外。")
        assert not v.ok and v.replacement == SAFE_REPLY
        assert v.reason.startswith("deny_topic:")

    def test_private_allows_same_sentence(self):
        """同一句话私下可以聊 —— 证明边界确实挂在 profile 上，不是全局禁用。"""
        assert guard(Profile.PRIVATE).check_output("我家的个人住址在三环外。").ok

    def test_public_soft_address_replaced(self):
        v = guard(Profile.PUBLIC).check_output("我就住那个小区里。")
        assert not v.ok and "soft_sensitive" in v.reason

    def test_public_must_disclose_ai(self):
        """被问是不是 AI 却没承认 → 用 persona 话术顶上。"""
        p = load_persona(PERSONA_PATH)
        v = guard(Profile.PUBLIC).check_output("我当然是真人，有血有肉。", "你是不是AI？")
        assert not v.ok and v.reason == "must_disclose_ai"
        assert v.replacement == p.boundaries.refuse_when_asked_if_ai

    def test_public_disclosure_passes(self):
        assert guard(Profile.PUBLIC).check_output("我是数字分身，不是真人。", "你是不是AI？").ok

    def test_private_does_not_force_disclosure(self):
        """私下可以暧昧：同样的话在 private 下不该被强制替换。"""
        assert guard(Profile.PRIVATE).check_output("我当然是真人。", "你是不是AI？").ok

    def test_sanitize_returns_replacement_only_when_hit(self):
        g = guard(Profile.PUBLIC)
        assert g.sanitize("随便聊聊。") == "随便聊聊。"
        assert g.sanitize("我的卡号是 6222021234567890123") == SAFE_REPLY


class TestAiQuestionDetection:
    def test_detects_and_ignores(self):
        assert is_ai_question("你是不是AI？")
        assert is_ai_question("你是机器人吗")
        assert not is_ai_question("今天天气怎么样")

    def test_discloses_ai(self):
        assert discloses_ai("我是数字存在，不是真人")
        assert not discloses_ai("我很喜欢这首歌")


# ---------------------------------------------------------------- 第 3 道：记忆隔离
class TestTier3MemoryIsolation:
    def _seed(self):
        mem = MemoryStore(":memory:")
        mem.write_episode(session_id="s1", profile="private",
                          user_text="我住在哪", reply_text="家里",
                          shareable=False, salience=0.9)
        mem.write_episode(session_id="s1", profile="private",
                          user_text="我在做数字人项目", reply_text="挺好",
                          shareable=True, salience=0.9)
        mem.add_fact("用户", "在写", "数字人项目", shareable=True)
        mem.add_fact("用户", "住在", "北京某小区", shareable=False)
        return mem

    def test_public_recall_drops_private(self):
        mem = self._seed()
        g = make_guard(None, Profile.PUBLIC)
        res = g.recall("数字人 项目 住哪", mem)
        assert res is not None
        assert "住在" not in res.text, "私人事实被取进 prompt 了"
        assert not res.relational, "public 不该注入关系段"
        assert all(not i.text.startswith("用户住在") for i in res.facts)

    def test_private_recall_sees_everything(self):
        mem = self._seed()
        g = make_guard(None, Profile.PRIVATE)
        res = g.recall("数字人 项目", mem)
        assert res is not None and res.text

    def test_recall_without_memory_is_empty(self):
        assert make_guard(None, Profile.PUBLIC).recall("你好", None) is None
        assert make_guard(None, Profile.PUBLIC).recall("  ", self._seed()) is None
