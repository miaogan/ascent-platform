"""表达层测试：情感韵律映射 + 多语言路由 + PCM 兜底。

不加载任何模型、不发网络请求：这里全是纯函数逻辑。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.expression import (  # noqa: E402
    DEFAULT_LANGUAGE,
    EMOTION_LABELS,
    Prosody,
    SpeechPlan,
    apply_prosody,
    detect_language,
    intensity_from_confidence,
    plan_speech,
    prosody_for,
    route_voice,
    shape_text,
    split_sentences,
)
from libs.perception import EMOTION_LABELS as PERCEPTION_EMOTIONS  # noqa: E402

SR = 16000


# ---------------------------------------------------------------- 标签对齐
class TestEmotionAlignment:
    def test_label_set_matches_perception(self):
        # 感知层新增情绪标签时，这里必须同步——否则映射会落空
        assert EMOTION_LABELS == PERCEPTION_EMOTIONS


# ---------------------------------------------------------------- 韵律映射
class TestProsody:
    def test_neutral_is_origin(self):
        p = prosody_for("neutral")
        assert p.rate == 1.0 and p.pitch_semitones == 0.0 and p.energy == 1.0
        assert p.is_neutral()

    def test_intensity_zero_collapses_to_neutral(self):
        for emo in EMOTION_LABELS:
            p = prosody_for(emo, intensity=0.0)
            assert p.is_neutral(), f"{emo} 在强度 0 时未退回中性"

    def test_excited_faster_higher_louder(self):
        p = prosody_for("excited")
        assert p.rate > 1.0 and p.pitch_semitones > 0 and p.energy > 1.0

    def test_tired_slower_lower_quieter(self):
        p = prosody_for("tired")
        assert p.rate < 1.0 and p.pitch_semitones < 0 and p.energy < 1.0

    def test_intensity_scales_monotonically(self):
        lo = prosody_for("excited", intensity=0.3)
        hi = prosody_for("excited", intensity=1.0)
        assert lo.rate < hi.rate and lo.pitch_semitones < hi.pitch_semitones

    def test_unknown_emotion_falls_back_to_neutral(self):
        p = prosody_for("沮丧")
        assert p.emotion == "neutral" and p.is_neutral()

    def test_out_of_range_intensity_clamped(self):
        assert prosody_for("excited", intensity=5.0) == prosody_for("excited", intensity=1.0)
        assert prosody_for("excited", intensity=-3.0) == prosody_for("excited", intensity=0.0)


# ---------------------------------------------------------------- 语言识别
class TestDetectLanguage:
    @pytest.mark.parametrize("text,expected", [
        ("今天天气不错", "zh"),
        ("hello world", "en"),
        ("こんにちは", "ja"),
        ("안녕하세요", "ko"),
        ("", DEFAULT_LANGUAGE),
        ("123 ?!。", DEFAULT_LANGUAGE),
    ])
    def test_detects(self, text, expected):
        assert detect_language(text) == expected

    def test_kana_wins_even_with_kanji(self):
        # 日文夹汉字仍应判为 ja（假名优先）
        assert detect_language("今日はいい天気ですね") == "ja"

    def test_mixed_picks_dominant_script(self):
        # "hello" 5 个拉丁字母 > 4 个汉字 → en
        assert detect_language("hello 你好世界") == "en"
        # 汉字更多时 → zh
        assert detect_language("你好世界啊 hello") == "zh"

    def test_route_voice_uses_map_then_default(self):
        m = {"zh": "alloy", "en": "echo"}
        assert route_voice("en", m, "fallback") == "echo"
        assert route_voice("fr", m, "fallback") == "fallback"
        assert route_voice("zh", None, "fallback") == "fallback"


# ---------------------------------------------------------------- 语音计划
class TestPlanSpeech:
    def test_plan_picks_language_and_voice(self):
        plan = plan_speech("你好", voice_map={"zh": "alloy"}, default_voice="base")
        assert isinstance(plan, SpeechPlan)
        assert plan.language == "zh" and plan.voice == "alloy"

    def test_plan_default_voice_when_no_map(self):
        plan = plan_speech("hello", default_voice="base")
        assert plan.language == "en" and plan.voice == "base"

    def test_tts_kwargs_only_when_deviating(self):
        neutral = plan_speech("x", emotion="neutral")
        assert neutral.tts_kwargs() == {"voice": ""}          # 中性不塞多余参数
        excited = plan_speech("x", emotion="excited")
        kw = excited.tts_kwargs()
        assert "speed" in kw and "pitch" in kw

    def test_explicit_language_overrides_detection(self):
        plan = plan_speech("hello", language="zh")
        assert plan.language == "zh"


# ---------------------------------------------------------------- PCM 兜底
class TestApplyProsody:
    def _tone(self, n=1600):
        return (0.5 * np.sin(np.linspace(0, 40, n))).astype("float32")

    def test_energy_scales_amplitude(self):
        x = self._tone()
        out = apply_prosody(x, SR, prosody_for("excited", intensity=1.0))
        assert float(np.max(np.abs(out))) > float(np.max(np.abs(x)))

    def test_rate_changes_length(self):
        x = self._tone()
        fast = apply_prosody(x, SR, prosody_for("excited"))
        slow = apply_prosody(x, SR, prosody_for("tired"))
        assert fast.size < x.size < slow.size

    def test_pitch_shift_preserves_length(self):
        x = self._tone()
        out = apply_prosody(x, SR, Prosody(pitch_semitones=3.0))   # 只有变调，无变速
        # 变调实现保时长：长度应与原长一致
        assert out.size == x.size
        assert not np.allclose(out, x), "变调后波形应发生变化"

    def test_output_is_clipped(self):
        x = np.full(100, 0.9, dtype="float32")
        out = apply_prosody(x, SR, prosody_for("angry"))    # energy 1.3
        assert float(np.max(np.abs(out))) <= 1.0

    def test_empty_input_is_safe(self):
        assert apply_prosody(np.zeros(0, dtype="float32"), SR, prosody_for("angry")).size == 0


# ------------------------------------------------------- pyrubberband 高保真路径
class TestRubberbandPath:
    """装了 pyrubberband 就走高保真（保共振峰），没装退回线性兜底。

    用 monkeypatch 控制 `_try_rubberband` 的返回值来隔离"机器上装没装"，
    这样两条路径在任意环境都能稳定测到。
    """

    def _tone(self, n=1600):
        return (0.5 * np.sin(np.linspace(0, 40, n))).astype("float32")

    def test_rubberband_is_used_when_available(self, monkeypatch):
        import libs.expression as expr
        called = {}

        def fake_rb(x, sr, *, semitones, rate):
            called["semitones"] = semitones
            called["rate"] = rate
            return x * 1.0  # 直通，便于断言"确实走了这条路径"

        monkeypatch.setattr(expr, "_try_rubberband", fake_rb)
        out = expr.apply_prosody(self._tone(), SR,
                                 Prosody(pitch_semitones=2.0, rate=1.2))
        assert called["semitones"] == 2.0 and called["rate"] == 1.2
        # 走了高保真路径后，不应再走线性变调（波形应与直通一致）
        assert out.size == self._tone().size

    def test_fallback_when_rubberband_unavailable(self, monkeypatch):
        import libs.expression as expr
        monkeypatch.setattr(expr, "_try_rubberband", lambda *a, **k: None)
        x = self._tone()
        out = expr.apply_prosody(x, SR, Prosody(pitch_semitones=3.0))
        # 退回线性兜底：变调仍保时长、波形有变化
        assert out.size == x.size and not np.allclose(out, x)

    def test_rate_only_passes_through_rubberband(self, monkeypatch):
        """只变速不变调时，高保真路径同样生效（rate 传给 time_stretch）。"""
        import libs.expression as expr
        captured = {}
        monkeypatch.setattr(expr, "_try_rubberband",
                            lambda x, sr, *, semitones, rate: captured.update(
                                semitones=semitones, rate=rate) or x[: max(1, len(x)//2)])
        out = expr.apply_prosody(self._tone(), SR, Prosody(rate=2.0))
        assert captured["rate"] == 2.0 and captured["semitones"] == 0.0

    def test_no_prosody_skips_rubberband(self, monkeypatch):
        """中性（无变调无变速）时根本不该调高保真路径。"""
        import libs.expression as expr
        hit = []
        monkeypatch.setattr(expr, "_try_rubberband",
                            lambda *a, **k: hit.append(1) or None)
        expr.apply_prosody(self._tone(), SR, Prosody())
        assert hit == []


# ---------------------------------------------------------------- 句子切分
# 按句切是"念旁白"的对立面：整段只套一套韵律，念出来就是旁白。
class TestSplitSentences:
    def test_keeps_trailing_punctuation(self):
        parts = split_sentences("太好了！不过我有点累。")
        assert parts == ["太好了！", "不过我有点累。"], parts

    def test_ellipsis_is_one_unit(self):
        parts = split_sentences("我也不知道……算了。")
        assert parts == ["我也不知道……", "算了。"], parts

    def test_no_split_on_comma(self):
        # 逗号是语气停顿，短句切开会碎成一字一顿
        assert split_sentences("你好，世界，我来了。") == ["你好，世界，我来了。"]

    def test_very_long_sentence_splits_on_comma(self):
        # 38 字一口气念不完；但也不能每个逗号都切，否则各起一次调像报流水账
        long = "我昨天去了海边，看到了一只很大的鲸鱼，它一直跟着船游了很久，最后消失在海里。"
        parts = split_sentences(long)
        assert len(parts) == 2, parts
        assert all(len(p) >= 12 for p in parts), "切出了过短的片段：%s" % parts
        assert "".join(parts) == long

    def test_no_punctuation_is_one_sentence(self):
        assert split_sentences("今天天气不错") == ["今天天气不错"]

    def test_tiny_fragment_merges_back(self):
        # 为"嗯"单独发一次合成请求不值，且单独成句会被重新起调
        assert split_sentences("好的。嗯") == ["好的。嗯"]

    def test_empty_is_empty(self):
        assert split_sentences("") == []
        assert split_sentences("   ") == []

    def test_caps_number_of_parts(self):
        # 一长段不能发十几次合成请求
        para = "".join("第%d句。" % i for i in range(20))
        parts = split_sentences(para)
        assert len(parts) <= 5, "切了 %d 段，超过上限" % len(parts)
        assert "".join(parts) == para, "切分不能丢字"

    def test_lossless(self):
        for s in ("太好了！不过我有点累。", "真的吗？我要想想……嗯，好。", "没有标点的一段话"):
            assert "".join(split_sentences(s)) == s, s


# ---------------------------------------------------------------- 文本整形
# 对 Edge 这类只认 rate/pitch/volume 的引擎，**标点比参数更管用**。
class TestShapeText:
    def test_strong_emotion_gets_exclamation(self):
        t = shape_text("今天天气不错", prosody_for("excited", intensity=0.9))
        assert t.endswith("！"), t

    def test_weak_emotion_does_not_shout(self):
        # 情绪不到位就别乱加感叹号，否则每句都在喊
        t = shape_text("今天天气不错", prosody_for("excited", intensity=0.3))
        assert not t.endswith("！"), t
        assert t.endswith("。"), t

    def test_curious_gets_question_mark(self):
        t = shape_text("你真的这么想", prosody_for("curious", intensity=0.9))
        assert t.endswith("？"), t

    def test_tired_gets_ellipsis(self):
        t = shape_text("我有点累", prosody_for("tired", intensity=0.9))
        assert t.endswith("……"), t

    def test_existing_punctuation_is_not_duplicated(self):
        # 别在已有的感叹号后面再叠一个
        t = shape_text("太好了！", prosody_for("excited", intensity=0.9))
        assert t == "太好了！", t

    def test_upgrades_period_when_emotion_is_strong(self):
        assert shape_text("我好开心。", prosody_for("excited", intensity=0.9)) == "我好开心！"

    def test_keeps_period_when_emotion_is_weak(self):
        assert shape_text("我好开心。", prosody_for("excited", intensity=0.5)) == "我好开心。"

    def test_words_are_never_changed(self):
        # 只动标点，不动字词：字幕和语音必须对得上
        src = "我昨天去了海边然后看到了一只很大的鲸鱼它一直跟着船游了很久"
        out = shape_text(src, prosody_for("neutral", intensity=0.0))
        assert out.replace("，", "").replace("。", "") == src, out

    def test_long_breathless_sentence_gets_one_comma(self):
        src = "我昨天去了海边然后看到了一只很大的鲸鱼它一直跟着船游了很久"
        out = shape_text(src, prosody_for("neutral", intensity=0.0))
        assert out.count("，") == 1, out

    def test_none_prosody_only_reformats(self):
        # 没韵律信息时不给文本染情绪色彩
        assert shape_text("你好", None) == "你好"


# ---------------------------------------------------------------- 强度标定
class TestIntensityFromConfidence:
    def test_no_markers_is_neutral(self):
        # 8 个标签各有 0.1 底分 → 毫无情绪标记也有 ~0.125 置信度
        assert intensity_from_confidence(0.125) == 0.0

    def test_monotonic(self):
        vals = [intensity_from_confidence(c) for c in (0.2, 0.3, 0.4, 0.5)]
        assert vals == sorted(vals)
        assert vals[0] < vals[-1]

    def test_clamped(self):
        assert intensity_from_confidence(0.0) == 0.0
        assert intensity_from_confidence(1.0) == 1.0

    def test_typical_values_land_in_usable_range(self):
        # 1~3 个情绪标记应当落在"能听出差别"的区间，不是全部挤在 0 附近
        one = intensity_from_confidence(0.33)
        two = intensity_from_confidence(0.46)
        assert 0.4 < one < 0.7, one
        assert two > 0.8, two
