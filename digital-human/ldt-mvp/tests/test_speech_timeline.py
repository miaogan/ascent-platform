"""时间轴测试：这是口型同步的根，必须逐像素对得上。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.packets import AudioPacket  # noqa: E402
from libs.speech_timeline import SpeechTimeline  # noqa: E402

SR = 48000
MS = 1_000_000
BLOCK = 480          # 10ms


def make_pkt(start_ms: float, values: np.ndarray) -> AudioPacket:
    """start_ms 为毫秒（可带小数）。"""
    return AudioPacket(
        pts_ns=int(start_ms * MS), seq=1, sample_rate=SR, channels=1, samples=values,
    )


class TestSampling:
    def test_exact_roundtrip(self):
        tl = SpeechTimeline(SR, lead_s=0.0)
        data = np.arange(BLOCK, dtype="float32")
        tl.push(make_pkt(0, data))
        out, cov = tl.sample(0, BLOCK)
        np.testing.assert_allclose(out, data)
        assert cov == pytest.approx(1.0)

    def test_sampling_future_is_silence(self):
        tl = SpeechTimeline(SR, lead_s=0.0)
        tl.push(make_pkt(0, np.ones(BLOCK, dtype="float32")))
        out, cov = tl.sample(500 * MS, BLOCK)   # 500ms 处还没数据
        assert cov == 0.0
        assert np.allclose(out, 0.0)

    def test_partial_coverage(self):
        tl = SpeechTimeline(SR, lead_s=0.0)
        # 只写到 100 个采样
        tl.push(make_pkt(0, np.ones(100, dtype="float32")))
        out, cov = tl.sample(0, BLOCK)
        assert cov == pytest.approx(100 / BLOCK)
        assert np.allclose(out[:100], 1.0)
        assert np.allclose(out[100:], 0.0)

    def test_gap_stays_silent(self):
        """块之间有空隙时，空隙处必须是静音，不能错位填充。"""
        tl = SpeechTimeline(SR, lead_s=0.0)
        tl.push(make_pkt(0, np.full(BLOCK, 1.0, dtype="float32")))       # 0–10ms
        tl.push(make_pkt(50, np.full(BLOCK, 2.0, dtype="float32")))      # 50–60ms
        out, cov = tl.sample(0, int(SR * 0.06))
        assert np.allclose(out[:BLOCK], 1.0)
        assert np.allclose(out[BLOCK:int(SR * 0.05)], 0.0)      # 中间静音
        assert np.allclose(out[int(SR * 0.05):int(SR * 0.05) + BLOCK], 2.0)

    def test_lead_shifts_sample_earlier(self):
        """lead>0 时，同一播放时刻应采到稍早的音频（嘴早于声）。"""
        tl = SpeechTimeline(SR, lead_s=0.02)     # 20ms
        tl.push(make_pkt(0, np.full(SR, 1.0, dtype="float32")))
        # 播放到 100ms，实际采样起点 = 80ms，仍然是 1.0，覆盖率满
        _, cov = tl.sample(100 * MS, BLOCK)
        assert cov == pytest.approx(1.0)


class TestRobustness:
    def test_partially_overlapping_block_aligned(self):
        """起点早于 origin 的块：裁掉超前的部分，剩余部分仍按正确位置落位。

        起点 = origin - 10ms，但块长 40ms，因此后 30ms 仍落在 origin 之后，
        属于"部分重叠"，裁掉前 10ms 后必须精确拼到 origin 处。
        """
        tl = SpeechTimeline(SR, lead_s=0.0)
        tl.push(make_pkt(20, np.full(BLOCK * 2, 9.0, dtype="float32")))   # 20–40ms
        # 起点 10ms、长 40ms 的块：覆盖 10–50ms
        tl.push(make_pkt(10, np.full(BLOCK * 4, 1.0, dtype="float32")))
        out, cov = tl.sample(20 * MS, BLOCK * 4)
        assert cov == pytest.approx(0.75)            # 20–50ms 有数据，50–60ms 无
        assert np.allclose(out[:BLOCK * 3], 1.0)     # 20–40ms 被晚到块覆盖，40–50ms 仅新块
        assert np.allclose(out[BLOCK * 3:], 0.0)     # 50ms 之后没有数据

    def test_fully_expired_block_dropped(self):
        """整块都早于 origin 时必须丢弃，否则会把音频挪到错误时刻。"""
        tl = SpeechTimeline(SR, lead_s=0.0)
        tl.push(make_pkt(100, np.full(BLOCK, 9.0, dtype="float32")))
        tl.push(make_pkt(0, np.full(BLOCK, 1.0, dtype="float32")))
        _, cov = tl.sample(0, BLOCK)
        assert cov == 0.0                     # 0ms 处没有数据
        out, _ = tl.sample(100 * MS, BLOCK)   # sample 收纳秒
        assert np.allclose(out, 9.0)          # 原有数据未被污染

    def test_empty_block_ignored(self):
        tl = SpeechTimeline(SR, lead_s=0.0)
        tl.push(make_pkt(0, np.zeros(0, dtype="float32")))
        assert not tl.has_audio

    def test_trim_keeps_future(self):
        tl = SpeechTimeline(SR, lead_s=0.0, max_seconds=2)
        tl.push(make_pkt(0, np.ones(SR, dtype="float32")))
        assert tl.buffered_s == pytest.approx(1.0, abs=0.01)
        tl.trim_before(800 * MS)
        # 淘汰后仍能正确采到 800ms 之后的内容
        out, cov = tl.sample(900 * MS, BLOCK)
        assert cov == pytest.approx(1.0)
        assert np.allclose(out, 1.0)

    def test_trim_does_not_lose_unplayed(self):
        tl = SpeechTimeline(SR, lead_s=0.0)
        marker = np.zeros(SR, dtype="float32")
        marker[-BLOCK:] = 7.0                       # 末尾打标记
        tl.push(make_pkt(0, marker))
        tl.trim_before(100 * MS)
        out, _ = tl.sample(1000 * MS - 10 * MS, BLOCK)
        assert np.allclose(out, 7.0)

    def test_discontinuity_resets(self):
        """长时间断流后 pts 跳到很远处，不应越界也不应崩。"""
        tl = SpeechTimeline(SR, lead_s=0.0, max_seconds=1)
        tl.push(make_pkt(0, np.ones(SR, dtype="float32")))
        tl.push(make_pkt(60_000, np.full(BLOCK, 3.0, dtype="float32")))   # 60 秒后
        out, cov = tl.sample(60_000 * MS, BLOCK)
        assert cov == pytest.approx(1.0)
        assert np.allclose(out, 3.0)


class TestTimelineAlignment:
    """端到端：不管块多长、灌多快，采样结果都应与播放时刻严格对齐。"""

    @pytest.mark.parametrize("block_ms", [10, 40, 400])
    def test_lag_independent_of_block_size(self, block_ms):
        sr = SR
        total = 2 * sr
        # 用"脉冲串"做探针：每 200ms 一个尖峰
        wave = np.zeros(total, dtype="float32")
        pulse_pos = list(range(0, total, int(0.2 * sr)))
        for p in pulse_pos:
            wave[p:p + 96] = 1.0

        n = int(sr * block_ms / 1000)
        tl = SpeechTimeline(sr, lead_s=0.0, max_seconds=3)
        for i in range(0, total, n):
            tl.push(AudioPacket(int(i / sr * 1e9), i // n, sr, 1, wave[i:i + n]))

        # 在 1.2 秒处采样，应正好落在第二个脉冲之后
        pos = int(1.2 * sr)
        out, cov = tl.sample(int(pos / sr * 1e9), 480)
        assert cov == pytest.approx(1.0)
        # 采样窗口起点对应的原始波形片段应完全一致
        np.testing.assert_allclose(out, wave[pos:pos + 480], atol=1e-6)
