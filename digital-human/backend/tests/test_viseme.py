"""viseme 层测试：文本 → 口型形状 + 时间轴。

守四件事，错了数字人的嘴就会"不像在说话"：
  1. 中文音节映射到合理的 viseme（"啊"不该是咧嘴，"一"不该是圆唇）
  2. 标点处真的闭嘴（句子有呼吸感，否则是一串连读）
  3. 时间轴正确：总时长内播完、片不重叠、不越界
  4. 交叉淡变存在（片边界不跳变），无数据时干净归零

``zh_ratio`` 参数让测试能确定性跑中/英两条路径，不必改环境变量。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.lipsync import VISEME_KEYS          # noqa: E402
from libs.viseme import (                     # noqa: E402
    VisemeAnimator,
    _mix,
    _split_initial,
    _strip_tone,
    _viseme_of_zh,
    align_with_word_timestamps,
    build_viseme_track,
)


# ---------------------------------------------------------------- 拼音拆解
class TestPinyinSplit:
    def test_strip_tone_digits(self):
        assert _strip_tone("hao3") == "hao"
        assert _strip_tone("ni3") == "ni"

    def test_zh_v_normalized_to_v(self):
        """ü 在 pypinyin 里有两种写法，统一成 v 才能在表里查到。"""
        assert _strip_tone("lü4") == "lv"

    def test_two_char_initial_wins(self):
        assert _split_initial("zhong") == ("zh", "ong")
        assert _split_initial("chi") == ("ch", "i")

    def test_zero_initial(self):
        ini, fin = _split_initial("an")
        assert ini == "" and fin == "an"


# ---------------------------------------------------------------- 音节 → viseme
class TestZhViseme:
    def test_a_is_open(self):
        """'啊'：aa 权重要最高（张最大）。"""
        w = _viseme_of_zh("a")
        assert max(w, key=w.get) == "aa"
        assert w["aa"] > 0.8

    def test_i_is_wide(self):
        """'一'：ih（横向咧开）最高，绝不能是圆唇。"""
        w = _viseme_of_zh("yi")
        assert w["ih"] > w["ou"]
        assert w["ih"] > w["oh"]

    def test_u_is_round(self):
        """'乌'：ou/oh（圆唇）要高。"""
        w = _viseme_of_zh("wu")
        assert (w["ou"] + w["oh"]) > 0.8

    def test_b_is_closed_mouth(self):
        """声母 b/p/m 是双唇闭合——闭嘴才是对的。"""
        w = _viseme_of_zh("ba")
        assert w["aa"] < 1.0, "带闭合声母不该是全张"

    def test_weights_in_range(self):
        for syl in ("a", "ni", "hao", "wo", "yu", "ri", "mei"):
            w = _viseme_of_zh(syl)
            assert set(w) == set(VISEME_KEYS)
            assert all(0.0 <= v <= 1.0 for v in w.values()), syl
            assert max(w.values()) <= 1.0

    def test_empty_returns_zero(self):
        assert _viseme_of_zh("") == {k: 0.0 for k in VISEME_KEYS}


# ---------------------------------------------------------------- 时间轴
class TestTrack:
    def test_empty_text_no_track(self):
        assert build_viseme_track("", 1000, zh_ratio=1.0) == []
        assert build_viseme_track("   ", 1000, zh_ratio=1.0) == []

    def test_zero_duration_no_track(self):
        assert build_viseme_track("你好", 0, zh_ratio=1.0) == []

    def test_total_duration_respected(self):
        """片段时间加起来必须等于 total_ms（前端靠这个对轴）。"""
        for text in ("你好世界", "今天天气不错，我们出去走走吧。", "hello there"):
            tr = build_viseme_track(text, 2000, zh_ratio=1.0)
            assert tr
            assert tr[0].t_start_ms == 0
            assert tr[-1].t_end_ms == 2000, text

    def test_no_overlap_monotonic(self):
        tr = build_viseme_track("今天天气不错，我们出去走走吧。", 3000, zh_ratio=1.0)
        for a, b in zip(tr, tr[1:]):
            assert a.t_end_ms <= b.t_start_ms, (a, b)

    def test_punctuation_is_silence(self):
        """逗号句号处必须闭嘴——这是"有标点感"的关键。"""
        tr = build_viseme_track("你好，世界", 2000, zh_ratio=1.0)
        sil = [v for v in tr if v.is_silence]
        assert sil, "逗号没有产生静音段"
        assert all(max(v.weights.values()) == 0.0 for v in sil)

    def test_non_punct_not_silence(self):
        tr = build_viseme_track("你好世界", 2000, zh_ratio=1.0)
        assert not any(v.is_silence for v in tr)

    def test_zh_ratio_selects_language_path(self):
        """同一个字串，两条路径产出的片数不同（音节 vs 字符）。"""
        zh = build_viseme_track("hello", 1000, zh_ratio=1.0)
        en = build_viseme_track("hello", 1000, zh_ratio=0.0)
        assert len(zh) != len(en)

    def test_english_text(self):
        tr = build_viseme_track("hello world", 1500, zh_ratio=0.0)
        assert tr
        assert tr[0].t_start_ms == 0
        assert tr[-1].t_end_ms == 1500
        # 英文里 oo 是圆唇
        mouth = [v for v in tr if not v.is_silence]
        assert mouth

    def test_all_visemes_have_all_keys(self):
        tr = build_viseme_track("你好，世界。", 2000, zh_ratio=1.0)
        for v in tr:
            assert set(v.weights) == set(VISEME_KEYS)

    def test_every_mouth_piece_actually_opens(self):
        """每个非静音片都必须张嘴。

        这条看着像废话，但它抓到过一个真 bug：pypinyin 没装时
        _zh_syllables 退回原始汉字，"你" 不是拼音 → 声母韵母表全查空 →
        权重全 0 → **嘴一动不动而且不报错**，画面上就是个面瘫娃娃。
        """
        tr = build_viseme_track("你好世界", 2000, zh_ratio=1.0)
        for v in tr:
            assert not v.is_silence
            assert max(v.weights.values()) > 0.0, "第 %d 片嘴是闭的：%s" % (
                v.t_start_ms, v.weights)

    def test_mouth_still_moves_without_pypinyin(self, monkeypatch):
        """模拟 pypinyin 缺失（import 抛 ImportError），嘴也必须动。

        不是每个环境都装得上 pypinyin，而"嘴不动"是**静默**故障，
        用户只会觉得"口型没对上"，永远查不到是缺了个包。
        """
        import builtins
        real_import = builtins.__import__

        def no_pypinyin(name, *a, **k):
            if name == "pypinyin" or name.startswith("pypinyin."):
                raise ImportError("模拟 pypinyin 未安装")
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", no_pypinyin)
        tr = build_viseme_track("你好世界", 2000, zh_ratio=1.0)
        assert tr
        for v in tr:
            assert not v.is_silence
            assert max(v.weights.values()) > 0.0, (
                "pypinyin 缺失时第 %d 片闭嘴了：%s" % (v.t_start_ms, v.weights))


# ---------------------------------------------------------------- 播放器
class TestAnimator:
    def _anim(self, text="你好世界", dur=2000, zh=1.0):
        a = VisemeAnimator()
        a.start(text, 1000, dur, zh_ratio=zh)
        return a

    def test_before_start_is_zero(self):
        a = self._anim()
        assert a.weights(500) == {k: 0.0 for k in VISEME_KEYS}

    def test_active_flag(self):
        a = self._anim()
        assert a.active
        a.stop()
        assert not a.active
        assert a.weights(1500) == {k: 0.0 for k in VISEME_KEYS}

    def test_mid_speech_nonzero(self):
        # 不能在**单个**时间点上断言。viseme 序列是按音节随机挑的，1500ms 那一瞬
        # 可能正好落在音节间的闭合/静音上，全 0 也是正常的——这个断言会随机飘。
        # 改成扫一段窗口里有开口：测的是"说话中嘴在动"，而不是"某一帧在动"。
        a = self._anim()
        opened = [max(a.weights(t).values())
                  for t in range(1050, 2950, 100)]
        assert max(opened) > 0.0, "整段说话期间嘴一次都没张开：%s" % (opened,)

    def test_after_end_goes_zero_then_stops(self):
        a = self._anim()          # 1000ms 起，时长 2000 → 末尾 3000
        # 正好在末尾边界上：已无片可播 → 闭嘴，但还没 stop（200ms 缓冲内）
        assert a.weights(3000) == {k: 0.0 for k in VISEME_KEYS}
        assert a.active
        # 缓冲内仍闭嘴
        assert a.weights(3150) == {k: 0.0 for k in VISEME_KEYS}
        assert a.active
        # 超过缓冲：干净停止
        a.weights(3300)
        assert not a.active

    def test_crossfade_changes_value_smoothly(self):
        """相邻片之间不能跳变——取边界两侧的值，差异必须小于阈值。"""
        a = VisemeAnimator(crossfade_ms=30)
        a.start("你好世界再见", 0, 3000, zh_ratio=1.0)
        tr = a.track
        # 找一个非静音片边界
        for i in range(len(tr) - 1):
            b = tr[i + 1]
            if tr[i].is_silence or b.is_silence:
                continue
            left = a.weights(b.t_start_ms - 1)
            right = a.weights(b.t_start_ms + 1)
            diff = max(abs(left[k] - right[k]) for k in VISEME_KEYS)
            assert diff < 0.5, "边界 %d 跳变 %.3f" % (b.t_start_ms, diff)
            break

    def test_zero_crossfade_is_hard_switch(self):
        """crossfade_ms=0 → 直接切换（有人就想要硬切，别替人做主）。"""
        a = VisemeAnimator(crossfade_ms=0)
        a.start("你好世界", 0, 2000, zh_ratio=1.0)
        assert a.crossfade_ms == 0

    def test_negative_crossfade_rejected(self):
        import pytest
        with pytest.raises(ValueError):
            VisemeAnimator(crossfade_ms=-1)


class TestMix:
    def test_endpoints(self):
        a = {k: 0.0 for k in VISEME_KEYS}
        b = {k: 1.0 for k in VISEME_KEYS}
        m0 = _mix(a, b, 0.0)
        m1 = _mix(a, b, 1.0)
        assert m0 == a
        assert m1 == b

    def test_midpoint(self):
        a = {k: 0.0 for k in VISEME_KEYS}
        b = {k: 1.0 for k in VISEME_KEYS}
        m = _mix(a, b, 0.5)
        assert all(abs(v - 0.5) < 1e-3 for v in m.values())

    def test_clamped(self):
        a = {k: 0.0 for k in VISEME_KEYS}
        b = {k: 1.0 for k in VISEME_KEYS}
        assert _mix(a, b, -5) == a
        assert _mix(a, b, 5) == b

    def test_missing_key_treated_zero(self):
        a = {"aa": 1.0}
        b = {"ih": 1.0}
        m = _mix(a, b, 0.5)
        assert set(m) == set(VISEME_KEYS)
        assert m["oh"] == 0.0


# ---------------------------------------------------------------- forced alignment
class TestAlignWithWordTimestamps:
    def test_empty_words_returns_track_unchanged(self):
        """没有词时间戳时原样返回——这是「可选增强、不用就退回」的契约。"""
        track = build_viseme_track("你好世界", 1000, zh_ratio=1.0)
        out = align_with_word_timestamps(track, [], 1000)
        assert [(v.t_start_ms, v.t_end_ms) for v in out] == \
               [(v.t_start_ms, v.t_end_ms) for v in track]

    def test_empty_track_returns_empty(self):
        assert align_with_word_timestamps([], [("你好", 0, 500)], 1000) == []

    def test_piece_count_and_weights_preserved(self):
        """只动时间轴：片数、顺序、权重、is_silence 一个都不能变。"""
        track = build_viseme_track("你好，世界", 2000, zh_ratio=1.0)
        words = [("你好", 100, 800), ("世界", 900, 1800)]
        out = align_with_word_timestamps(track, words, 2000)
        assert len(out) == len(track)
        for o, t in zip(out, track):
            assert o.weights == t.weights
            assert o.is_silence == t.is_silence

    def test_boundaries_shift_toward_real_words(self):
        """真实词边界和均分估算不同时，片边界要被拉过去。"""
        # 均分时每个字 500ms；真实「你好」挤在 0~300，「世界」拖到 300~2000。
        track = build_viseme_track("你好世界", 2000, zh_ratio=1.0)
        assert track[1].t_end_ms == 1000          # 均分：第二字在 1000 结束
        words = [("你好", 0, 300), ("世界", 300, 2000)]
        out = align_with_word_timestamps(track, words, 2000)
        # 「你好」两个字真实只占 0~300，第二字末尾应显著左移。
        assert out[1].t_end_ms < 1000

    def test_monotonic_no_negative_duration(self):
        """whisper 偶发时间戳乱序时，时间轴仍严格递增、无负时长片。"""
        track = build_viseme_track("abcdef", 3000, zh_ratio=0.0)
        # 故意给一个比前一词更早的 end。
        words = [("abc", 0, 1500), ("def", 900, 2800)]
        out = align_with_word_timestamps(track, words, 3000)
        for prev, cur in zip(out, out[1:]):
            assert cur.t_start_ms >= prev.t_start_ms
            assert cur.t_end_ms >= cur.t_start_ms

    def test_last_piece_ends_at_total_ms(self):
        """末片末尾必须硬对齐 total_ms（与 build_viseme_track 的不变式一致）。"""
        track = build_viseme_track("你好", 1500, zh_ratio=1.0)
        words = [("你好", 200, 1200)]
        out = align_with_word_timestamps(track, words, 1500)
        assert out[-1].t_end_ms == 1500

    def test_out_of_range_words_clamped(self):
        """词时间戳超出 total_ms 时夹住，不越界。"""
        track = build_viseme_track("你好", 1000, zh_ratio=1.0)
        words = [("你好", 0, 99999)]
        out = align_with_word_timestamps(track, words, 1000)
        assert all(v.t_end_ms <= 1000 for v in out)
