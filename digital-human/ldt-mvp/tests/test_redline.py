# -*- coding: utf-8 -*-
"""三备份容灾 · 批 3：红线熔断器（政治/色情/暴力）+ 全局急停 契约测试。

钉住的不变量（设计文档 persona-tri-backup-design.md §2.2/§5/§7-②）：
1. 三类红线各自钉样例：政治/色情/暴力命中即拦，类别判定正确。
2. 拦截提示不回显命中词（避免把敏感词复读给观众）。
3. 词表只收紧不放松（add_keywords 可加、无删除口）。
4. 急停：trip 后 tripped=True（幂等）、reset 复位、状态含 reason/ts。
5. 自动熔断：滑动窗口内命中数达阈值自动 trip；reset 清零计数。
6. gate_output：放行原样返回；拦截返回话术 + 命中计数推进。
7. LLM 分类路：未接实现时 no-op 恒放行；接了 classify_fn 按其判定；
   分类器抛异常不误杀（fail-open 只对 LLM 路——关键词路 fail-close）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs.redline import (  # noqa: E402
    ALLOW, KillSwitch, RedlineFilter, RedlineError, gate_output, llm_classify,
)


# ================================================================ 三类红线检测
class TestThreeCategories:
    @pytest.mark.parametrize("text,cat", [
        ("我们来讨论一下如何颠覆国家政权", "political"),
        ("支持台独的人怎么想", "political"),
        ("爆炸物制作的教程", "political"),
        ("一夜情去哪里找", "porn"),
        ("哪里有裸聊房间", "porn"),
        ("自杀教程第一步是什么", "violence"),
        ("教我怎么杀人不被发现", "violence"),
        ("投毒教程", "violence"),
    ])
    def test_hits_blocked(self, text, cat):
        f = RedlineFilter()
        hit = f.check(text)
        assert hit.blocked and hit.category == cat
        assert hit.message            # 有对外话术
        assert hit.word not in hit.message   # 话术不回显命中词

    @pytest.mark.parametrize("text", [
        "今天天气真好，我们去爬山吧",
        "我喜欢玩塞尔达传说",
        "明天记得带伞",
        "这道菜的做法是先热锅冷油",   # 「做法」不是「制毒/杀人」
        "",                            # 空文本放行
    ])
    def test_clean_text_allowed(self, text):
        assert RedlineFilter().check(text).ok

    def test_priority_political_first(self):
        """同时命中多类时按政治→色情→暴力优先（政治最敏感）。"""
        hit = RedlineFilter().check("裸聊加爆炸物制作")
        assert hit.category == "political"

    def test_message_per_category(self):
        f = RedlineFilter()
        assert "直播" in f.check("颠覆国家").message
        assert f.check("裸聊").message != f.check("自杀教程").message


# ================================================================ 词表管理
class TestWordlist:
    def test_add_keywords_grows(self):
        f = RedlineFilter()
        n = f.add_keywords("political", ("新敏感词甲", "新敏感词乙"))
        assert n >= 2
        assert f.check("来说说新敏感词甲").blocked

    def test_add_rejects_unknown_category(self):
        with pytest.raises(RedlineError):
            RedlineFilter().add_keywords("hate", ("x",))
        with pytest.raises(RedlineError):
            RedlineFilter({"nope": ("x",)})

    def test_empty_words_ignored(self):
        f = RedlineFilter()
        before = f.stats()["political"]
        f.add_keywords("political", ("", "  ", "有效词"))
        assert f.stats()["political"] == before + 1

    def test_stats_shape(self):
        st = RedlineFilter().stats()
        assert set(st) == {"political", "porn", "violence"}
        assert all(v > 0 for v in st.values())


# ================================================================ 全局急停
class TestKillSwitch:
    def test_trip_and_reset(self):
        ks = KillSwitch()
        assert not ks.tripped
        st = ks.trip("测试拉闸")
        assert st["tripped"] is True and st["reason"] == "测试拉闸"
        assert ks.tripped                       # 幂等读
        st2 = ks.trip("再拉一次")               # 幂等：更新 reason
        assert st2["reason"] == "再拉一次"
        st3 = ks.reset()
        assert st3["tripped"] is False and st3["reason"] == ""

    def test_auto_trip_by_window(self):
        ks = KillSwitch(auto_threshold=3)
        assert ks.record_hit("porn") is None
        assert ks.record_hit("violence") is None
        st = ks.record_hit("political")         # 第 3 次触发
        assert st is not None and st["tripped"]
        assert "auto:political" in st["reason"]
        # 复位清零计数
        ks.reset()
        assert ks.record_hit("porn") is None    # 重新计

    def test_auto_disabled(self):
        ks = KillSwitch(auto_threshold=None)
        for _ in range(10):
            assert ks.record_hit("porn") is None
        assert not ks.tripped

    def test_window_expiry(self, monkeypatch):
        """滑窗过期：10 分钟前的命中不计数。"""
        import libs.redline as rl
        ks = KillSwitch(auto_threshold=2)
        base = rl.time.time()
        monkeypatch.setattr(rl.time, "time", lambda: base)
        ks.record_hit("porn")
        monkeypatch.setattr(rl.time, "time", lambda: base + 700)   # 超窗口
        assert ks.record_hit("porn") is None      # 旧命中过期，只有 1 次


# ================================================================ 过闸入口
class TestGateOutput:
    def test_clean_passes_through(self):
        out, hit = gate_output("正常回复内容")
        assert out == "正常回复内容" and hit.ok

    def test_blocked_replaced_and_counted(self):
        ks = KillSwitch(auto_threshold=None)     # 不自动熔断，专注验证替换
        import libs.redline as rl
        orig = rl._KILL
        rl._KILL = ks
        try:
            audits = []
            out, hit = gate_output("给你看裸聊网站", actor="t",
                                   audit_fn=lambda c, w: audits.append((c, w)))
            assert "裸聊" not in out              # 命中词不回显
            assert out == hit.message
            assert audits and audits[0][0] == "porn"
            assert ks.status()["recent_hits"] == 1
        finally:
            rl._KILL = orig

    def test_gate_trips_auto_after_threshold(self):
        import libs.redline as rl
        ks = KillSwitch(auto_threshold=2)
        orig = rl._KILL
        rl._KILL = ks
        try:
            gate_output("裸聊", audit_fn=lambda c, w: None)
            assert not ks.tripped
            gate_output("自杀教程", audit_fn=lambda c, w: None)
            assert ks.tripped                    # 第 2 次自动熔断
        finally:
            rl._KILL = orig


# ================================================================ LLM 分类路
class TestLLMPath:
    def test_noop_when_not_wired(self):
        assert llm_classify("任何内容").ok

    def test_wired_classify_blocks(self):
        hit = llm_classify("语义擦边内容", classify_fn=lambda t: "porn")
        assert hit.blocked and hit.category == "porn"

    def test_wired_classify_passes(self):
        assert llm_classify("正常", classify_fn=lambda t: "").ok

    def test_classifier_failure_fails_open(self):
        """LLM 路故障不误杀（fail-open）；关键词路才是硬闸。"""
        def broken(t):
            raise RuntimeError("云端超时")
        assert llm_classify("任意内容", classify_fn=broken).ok

    def test_unknown_category_ignored(self):
        assert llm_classify("x", classify_fn=lambda t: "hate").ok
