import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.config import ControlConfig, load_config  # noqa: E402
from libs.packets import AudioPacket, ControlCommand, VideoPacket, now_ns  # noqa: E402
from libs.queues import LatestQueue, RingBuffer  # noqa: E402
from libs.sync_core import Decision, SyncCore  # noqa: E402


# ---------------------------------------------------------------- sync core
class TestSyncCore:
    def test_emit_within_tolerance(self):
        core = SyncCore(drift_tolerance_ms=40)
        assert core.decide(10_000_000, 10_000_000)[0] is Decision.EMIT

    def test_skip_when_video_slightly_lags(self):
        core = SyncCore(drift_tolerance_ms=40)
        assert core.decide(0, int(100e6))[0] is Decision.SKIP

    def test_drop_when_video_far_ahead(self):
        core = SyncCore(drift_tolerance_ms=40, max_video_ahead_ms=120)
        assert core.decide(int(500e6), 0)[0] is Decision.DROP_TOO_EARLY

    def test_slight_ahead_is_emitted_not_held(self):
        # 领先 40–120ms 直接放行，不再 HOLD：HOLD 会把帧压在本地，反而增加延迟
        core = SyncCore(drift_tolerance_ms=40, max_video_ahead_ms=120)
        assert core.decide(int(80e6), 0)[0] is Decision.EMIT

    def test_stats_accumulate(self):
        core = SyncCore()
        core.decide(0, int(100e6))              # -100ms → SKIP
        core.decide(int(100e6), int(100e6))     # 0ms   → EMIT
        assert core.stats.skipped == 1
        assert core.stats.emitted == 1
        assert core.stats.samples == 2


# ---------------------------------------------------------------- queues
class TestLatestQueue:
    def test_drops_oldest_on_overflow(self):
        q = LatestQueue(maxsize=2)
        assert q.put("a") == 0
        assert q.put("b") == 0
        assert q.put("c") == 1          # 挤掉 a
        assert q.dropped == 1
        assert q.get(0) == "b"
        assert q.get(0) == "c"

    def test_get_latest_drains(self):
        q = LatestQueue(maxsize=4)
        for i in range(4):
            q.put(i)
        assert q.get_latest() == 3
        assert len(q) == 0

    def test_get_timeout_returns_none(self):
        assert LatestQueue(2).get(0.001) is None


class TestRingBuffer:
    def test_write_read_roundtrip(self):
        rb = RingBuffer(capacity_frames=100, channels=1)
        data = np.arange(50, dtype="float32").reshape(-1, 1)
        assert rb.write(data) == 0
        assert len(rb) == 50
        out = rb.read(50)
        np.testing.assert_array_equal(out.reshape(-1), data.reshape(-1))

    def test_overflow_reports_lost(self):
        rb = RingBuffer(capacity_frames=10, channels=1)
        rb.write(np.ones((8, 1), dtype="float32"))
        lost = rb.write(np.ones((5, 1), dtype="float32"))
        assert lost == 3
        assert len(rb) == 10


# ---------------------------------------------------------------- packets
class TestPackets:
    def test_video_packet_latency(self):
        pkt = VideoPacket(pts_ns=now_ns(), frame_id=1, width=1280, height=720)
        pkt.touch("detect")
        pkt.touch("detect_done")
        assert pkt.stage_latency_ms("detect", "detect_done") >= 0
        assert pkt.shape == (720, 1280)

    def test_audio_packet_duration(self):
        pkt = AudioPacket(pts_ns=0, seq=1, sample_rate=48000, channels=1,
                          samples=np.zeros((480, 1), dtype="float32"))
        assert pkt.frames == 480
        assert pkt.duration_ms == pytest.approx(10.0)

    def test_control_cmd_validation(self):
        with pytest.raises(ValueError):
            ControlCommand(cmd="hack")


# ---------------------------------------------------------------- config
class TestConfig:
    def test_load_default(self):
        cfg = load_config(ROOT / "configs/default.yaml")
        assert cfg.video.width == 1280 and cfg.video.height == 720
        assert cfg.sync.max_video_queue == 2

    def test_reject_non_loopback(self):
        with pytest.raises(ValueError):
            ControlConfig(host="0.0.0.0")
