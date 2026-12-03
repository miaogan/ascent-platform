"""libs/danmaku.py 的单测：弹幕加权节流挑选器。

全程显式时钟（now_ms 参数），不依赖真实时间，可复现。
"""
from __future__ import annotations

import pytest

from libs.danmaku import Danmaku, DanmakuPicker, PickPolicy, is_question

T0 = 1_000_000_000_000  # 任意起点（毫秒）


def mk(user="u1", text="你好", ts=T0, nick=""):
    return Danmaku(user_id=user, nickname=nick or user, text=text, ts_ms=ts)


@pytest.fixture()
def picker():
    return DanmakuPicker(PickPolicy(reply_interval_ms=8_000, user_cooldown_ms=60_000))


class TestIsQuestion:
    @pytest.mark.parametrize("text", ["主播多大了？", "可以唱首歌吗", "为什么呀",
                                      "怎么吃这个", "你是不是AI", "what?"])
    def test_questions(self, text):
        assert is_question(text)

    @pytest.mark.parametrize("text", ["666", "来了来了", "好听", ""])
    def test_non_questions(self, text):
        assert not is_question(text)


class TestSubmit:
    def test_reject_empty_and_overlong(self, picker):
        assert not picker.submit(mk(text="   "))
        assert not picker.submit(mk(text="x" * 81))
        assert picker.submit(mk(text="正常弹幕"))

    def test_reject_pure_emoji(self, picker):
        assert not picker.submit(mk(text="🐳🐳🐳"))

    def test_blacklist(self):
        p = DanmakuPicker(blacklist=("垃圾",))
        assert not p.submit(mk(text="太垃圾了"))
        assert p.submit(mk(text="挺好的"))

    def test_overflow_drops_lowest_score_not_fifo(self):
        p = DanmakuPicker(PickPolicy(max_pending=3))
        p.submit(mk("a", "666", T0))                    # 短 → 低分
        p.submit(mk("b", "主播今天状态怎么样呀？", T0))  # 提问+长 → 高分
        p.submit(mk("c", "好听好听好听好听好听好听", T0))
        p.submit(mk("d", "鲸宝晚上好呀今天播什么", T0))  # 第4条溢出，踢掉最低的"666"
        texts = [d.text for d in p._pending]
        assert "666" not in texts and len(texts) == 3


class TestThrottle:
    def test_reply_interval(self, picker):
        picker.submit(mk(text="第一句"))
        assert picker.pick({}, T0) is not None          # 首次可回
        picker.submit(mk("u2", "第二句", T0 + 1000))
        assert picker.pick({}, T0 + 1000) is None       # 间隔内不回
        assert picker.pick({}, T0 + 8_000) is not None  # 到点回

    def test_empty_queue_returns_none(self, picker):
        assert picker.pick({}, T0) is None


class TestScoring:
    def _fresh_picker(self):
        # 放宽节流，专注打分
        return DanmakuPicker(PickPolicy(reply_interval_ms=0, user_cooldown_ms=0,
                                        min_score=0.0))

    def test_question_beats_plain_same_weight(self):
        p = self._fresh_picker()
        p.submit(mk("a", "好听"))
        p.submit(mk("b", "主播喜欢吃什么呀？"))
        picked = p.pick({}, T0)
        assert picked.user_id == "b"

    def test_guard_weight_beats_stranger_question(self):
        p = self._fresh_picker()
        p.submit(mk("stranger", "主播在吗？在吗在吗在吗？"))
        p.submit(mk("captain", "总督驾到，今天播什么内容呢"))
        # 总督 w=100，路人提问 w=1×1.8×1.3 —— 差距不可逾越（合理：金主就该优先）
        picked = p.pick({"captain": 100.0}, T0)
        assert picked.user_id == "captain"

    def test_stranger_question_can_beat_silent_low_medal(self):
        p = self._fresh_picker()
        p.submit(mk("fan", "666"))                       # 关注+低牌 w≈3.8 ×0.4 ≈ 1.5
        p.submit(mk("newbie", "第一次来，主播是AI吗？"))  # 路人 1×1.8×1.3 ≈ 2.3
        picked = p.pick({"fan": 3.8}, T0)
        assert picked.user_id == "newbie"

    def test_freshness_decay(self):
        p = self._fresh_picker()
        p.submit(mk("old", "老弹幕提问？", T0))
        p.submit(mk("new", "新弹幕提问？", T0 + 30_000))
        picked = p.pick({}, T0 + 30_000)   # old 已过一个半衰期
        assert picked.user_id == "new"


class TestCooldown:
    def test_same_user_cooled_after_picked(self):
        p = DanmakuPicker(PickPolicy(reply_interval_ms=0, user_cooldown_ms=60_000))
        p.submit(mk("a", "第一条问题？", T0))
        assert p.pick({}, T0).user_id == "a"
        p.submit(mk("a", "第二条问题？", T0 + 1000))
        p.submit(mk("b", "别人的问题？", T0 + 1000))
        picked = p.pick({}, T0 + 1000)
        assert picked.user_id == "b"          # a 在冷却，轮到 b

    def test_cooldown_expires(self):
        p = DanmakuPicker(PickPolicy(reply_interval_ms=0, user_cooldown_ms=60_000))
        p.submit(mk("a", "第一条问题？", T0))
        p.pick({}, T0)
        p.submit(mk("a", "冷却完的问题？", T0 + 61_000))
        assert p.pick({}, T0 + 61_000).user_id == "a"


class TestMinScore:
    def test_all_sunk_means_silence(self):
        p = DanmakuPicker(PickPolicy(reply_interval_ms=0, min_score=0.5,
                                     half_life_ms=10_000))
        p.submit(mk("a", "很久以前的弹幕", T0))
        assert p.pick({}, T0 + 200_000) is None   # 衰减到 min_score 以下 → 宁可沉默
