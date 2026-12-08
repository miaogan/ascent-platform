"""感知层测试：HeuristicPerception（零依赖，必须全过）。"""
from __future__ import annotations

import math
import pytest
import numpy as np

from libs.perception import (
    AudioFeatures,
    BasePerception,
    EnvironmentSnapshot,
    HeuristicPerception,
    PerceptionResult,
    TextEmotionResult,
    VisualResult,
    EMOTION_LABELS,
    build_perception,
)


# ============================================================ 工厂
class TestFactory:
    def test_default_is_heuristic(self):
        p = build_perception()
        assert isinstance(p, HeuristicPerception)

    def test_heuristic_ok(self):
        p = build_perception(model="heuristic")
        assert isinstance(p, HeuristicPerception)

    def test_clip_no_dep_falls_back(self):
        """没装 transformers → 自动回退 heuristic。"""
        p = build_perception(model="clip")
        assert isinstance(p, HeuristicPerception)


# ============================================================ Text Emotion
class TestTextEmotion:
    def _t(self, text, expected_label, min_conf=None):
        p = HeuristicPerception()
        r = p.analyze_text_emotion(text)
        assert r.label == expected_label, f"got {r.label} for {text!r}"
        assert r.model == "heuristic"
        assert r.label in EMOTION_LABELS
        assert 0.0 <= r.confidence <= 1.0
        for score in r.scores.values():
            assert 0.0 <= score <= 1.0
        if min_conf is not None:
            assert r.confidence >= min_conf, f"confidence={r.confidence} < {min_conf}"

    def test_positive(self):
        self._t("谢谢，太好了，我好开心啊", "positive")

    def test_negative(self):
        self._t("烦死了，好难受啊，讨厌这个", "negative")

    def test_curious(self):
        self._t("这是什么呢？是不是真的？", "curious")

    def test_excited(self):
        self._t("太棒了！真是的！！", "excited")

    def test_tired(self):
        self._t("好累，我想睡，我没力气了", "tired")

    def test_hesitant(self):
        self._t("嗯…那个…好像可能大概…", "hesitant")

    def test_neutral(self):
        self._t("文件在桌上", "neutral")

    def test_empty(self):
        self._t("", "neutral")


# ============================================================ Audio Features
def _mk_pcm(sr=16000, freq=440, dur_s=0.5) -> np.ndarray:
    t = np.linspace(0, dur_s, int(sr * dur_s), endpoint=False)
    return (0.5 * np.sin(2 * math.pi * freq * t)).astype(np.float32)


def _mk_silence(sr=16000, dur_s=0.5) -> np.ndarray:
    return np.zeros(int(sr * dur_s), dtype=np.float32)


class TestAudioFeatures:
    def test_sine_wave_rms_and_zcr(self):
        p = HeuristicPerception()
        pcm = _mk_pcm()
        f = p.analyze_audio_features(pcm, sample_rate=16000)
        assert f.duration_ms == 500
        assert f.rms > 0.2
        assert f.peak > 0.4
        assert f.noise_level in ("quiet", "moderate", "loud")
        assert f.model == "heuristic"

    def test_silence(self):
        p = HeuristicPerception()
        pcm = _mk_silence()
        f = p.analyze_audio_features(pcm, sample_rate=16000)
        assert f.rms < 0.001
        assert f.noise_level == "quiet"
        assert not f.is_speech

    def test_empty(self):
        p = HeuristicPerception()
        f = p.analyze_audio_features(np.array([], dtype=np.float32), sample_rate=16000)
        assert f.duration_ms == 0

    def test_noise_level_boundary(self):
        p = HeuristicPerception()
        quiet = np.full(16000, 0.005, dtype=np.float32)
        mid = np.full(16000, 0.03, dtype=np.float32)
        loud = np.full(16000, 0.1, dtype=np.float32)
        assert p.analyze_audio_features(quiet).noise_level == "quiet"
        assert p.analyze_audio_features(mid).noise_level == "moderate"
        assert p.analyze_audio_features(loud).noise_level == "loud"


# ============================================================ Visual
class TestVisual:
    def test_heuristic_returns_no_sensitive_detail(self):
        """启发式视觉**不**编造 person_present/screen_detected。"""
        p = HeuristicPerception()
        r = p.analyze_visual(None)
        assert r.person_present is False
        assert r.person_count == 0
        assert r.screen_detected is False
        assert r.model == "heuristic"
        assert r.latency_ms >= 0


# ============================================================ 综合 Environment
class TestEnvironment:
    def test_synthesizes_labels(self):
        p = HeuristicPerception()
        emo = TextEmotionResult(label="negative", confidence=0.8)
        audio = AudioFeatures(rms=0.1, noise_level="loud", is_speech=True,
                              estimated_speaker_count=2, duration_ms=1000)
        visual = VisualResult(scene_tags=["indoor"], person_present=True, person_count=2)
        env = p._build_env_labels(emo, audio, visual)
        assert "user_negative" in env
        assert "noisy" in env
        assert "multi_person_audio" in env

    def test_analyze_environment_text_only(self):
        p = HeuristicPerception()
        pr = p.analyze_environment(text="今天好烦啊")
        assert isinstance(pr, PerceptionResult)
        assert pr.text_emotion.label == "negative"
        assert pr.audio.duration_ms == 0
        assert pr.latency_ms < 20.0

    def test_analyze_environment_audio_only(self):
        p = HeuristicPerception()
        pr = p.analyze_environment(pcm_f32=_mk_pcm())
        assert pr.text_emotion.label == "neutral"
        assert pr.audio.is_speech is True

    def test_analyze_environment_disable_visual(self):
        p = HeuristicPerception(disable_visual=True)
        pr = p.analyze_environment(text="hi", pcm_f32=_mk_pcm())
        assert pr.visual.model == "heuristic"

    def test_latency_tracked(self):
        p = HeuristicPerception()
        pr = p.analyze_environment(text="test")
        assert pr.latency_ms >= 0


# ============================================================ 边界
class TestEdgeCases:
    def test_empty_text_emotion(self):
        p = HeuristicPerception()
        r = p.analyze_text_emotion("")
        assert r.label == "neutral"

    def test_noisy_text_emotion_keywords(self):
        p = HeuristicPerception()
        r = p.analyze_text_emotion("虽然好累但是谢谢，太好了！")
        assert r.label in ("positive", "tired", "excited")

    def test_audio_pure_math_fallback(self):
        """没有 numpy 时也能跑。"""
        p = HeuristicPerception()
        pcm = list(_mk_pcm().tolist())
        f = p.analyze_audio_features(pcm, sample_rate=16000)
        assert f.rms > 0.2
        assert f.duration_ms == 500
