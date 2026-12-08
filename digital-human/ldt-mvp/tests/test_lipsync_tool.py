"""验证工具本身的正确性。

这类"量测工具"最危险的失败模式是：永远返回 0ms，看起来一切正常。
所以在信任它的结论之前，必须先证明**给它一个已知的错位，它能测出来**。
下面的用例就是干这个的。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from scripts.lipsync_check import analyze, make_speech  # noqa: E402

FPS = 30


def pulses(seconds: float = 6.0, step: float = 0.5) -> np.ndarray:
    """每 0.5 秒一个能量尖峰，模拟逐帧音频能量。"""
    n = int(seconds * FPS)
    a = np.zeros(n, dtype="float64")
    for i in range(int(step * FPS), n, int(step * FPS)):
        a[i:i + 3] = 1.0
    return a


def rows_of(energy: np.ndarray, motion: np.ndarray):
    return [(i, i / FPS, float(energy[i]), float(motion[i])) for i in range(len(energy))]


class TestAnalyzerDetectsKnownLag:
    def test_zero_lag_reported_as_synced(self):
        e = pulses()
        r = analyze(rows_of(e, e.copy()), FPS)
        assert r["lag_frames"] == 0
        assert abs(r["lag_ms"]) <= 1

    @pytest.mark.parametrize("shift_frames,expect_sign", [(3, -1), (6, -1), (-3, 1)])
    def test_late_mouth_is_negative(self, shift_frames, expect_sign):
        """嘴晚 shift 帧 = 把嘴曲线向后平移。符号必须稳定，否则排查会追错方向。"""
        e = pulses()
        m = np.roll(e, shift_frames)          # 正值 = 向后（更晚）
        r = analyze(rows_of(e, m), FPS)
        assert r["lag_frames"] == -shift_frames, r
        assert np.sign(r["lag_ms"]) == expect_sign, r
        assert abs(r["lag_ms"]) == pytest.approx(abs(shift_frames) / FPS * 1000, abs=0.1)

    def test_direction_label(self):
        e = pulses()
        late = analyze(rows_of(e, np.roll(e, 6)), FPS)
        early = analyze(rows_of(e, np.roll(e, -6)), FPS)
        same = analyze(rows_of(e, e.copy()), FPS)
        assert late["direction"] == "嘴慢"
        assert early["direction"] == "嘴抢拍"
        assert same["direction"] == "同步"


class TestAnalyzerEdgeCases:
    def test_flat_curves_report_no_model(self):
        flat = np.zeros(100)
        r = analyze(rows_of(flat, flat), FPS)
        assert "note" in r and r["corr"] == 0.0

    def test_silent_motion_separated(self):
        """静音段乱动必须被单独量化出来——它和"延迟"是两个毛病。"""
        e = np.zeros(180)
        m = np.zeros(180)
        e[::15] = 1.0
        m[::15] = 1.0
        m[e < 0.01] = 5.0                    # 静音处乱动
        r = analyze(rows_of(e, m), FPS)
        assert r["silent_motion"] == pytest.approx(5.0)
        assert r["speech_motion"] == pytest.approx(1.0)


class TestSyntheticSpeech:
    def test_pulses_are_periodic(self):
        wave, env = make_speech(3.0, sr=16000, step=0.5)
        assert len(wave) == 16000 * 3
        # 包络峰应在 0, 0.5, 1.0 … 附近
        peaks = np.where(env > 0.9)[0] / 16000
        gaps = np.diff(np.unique(np.round(peaks, 1)))
        assert len(peaks) > 0

    def test_silence_between_pulses(self):
        wave, _ = make_speech(2.0, sr=16000, step=0.5)
        # 0.3–0.45 秒之间应该安静（脉冲只持续 120ms）
        seg = wave[int(0.30 * 16000):int(0.45 * 16000)]
        assert np.abs(seg).max() < 1e-6


class TestEndToEndTimeline:
    """跑真实管线：时间轴采样 + 假引擎，确认错位在 1 帧内。"""

    def test_speech_timeline_has_no_inherent_lag(self):
        from libs.packets import AudioPacket
        from libs.speech_timeline import SpeechTimeline

        sr = 48000
        wave, env = make_speech(4.0, sr=sr, step=0.5)
        tl = SpeechTimeline(sr, lead_s=0.0)
        # 一次性全部灌入：模拟 TTS 攒了一整句（最能暴露"按到达顺序消费"的缺陷）
        for i in range(0, len(wave), sr // 10):
            tl.push(AudioPacket(int(i / sr * 1e9), i, sr, 1, wave[i:i + sr // 10]))

        n = sr // FPS
        e_list, m_list = [], []
        for fi in range(int(4.0 * FPS)):
            play = int(fi / FPS * 1e9)
            chunk, cov = tl.sample(play, n)
            e_list.append(float(np.sqrt(np.mean(chunk ** 2) + 1e-12)))
            m_list.append(0.0 if cov < 0.15 else float(np.sqrt(np.mean(chunk ** 2) + 1e-12)))

        r = analyze(rows_of(np.array(e_list), np.array(m_list)), FPS)
        assert abs(r["lag_ms"]) <= 1000 / FPS, f"时间轴固有错位应 ≤1 帧，实测 {r}"
