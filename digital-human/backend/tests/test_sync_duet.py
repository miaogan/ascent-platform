"""sync 的 DUET 混音集成测试：两路音频合流 + 单路直通 + 非 DUET 不受影响。"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.config import AppConfig  # noqa: E402
from libs.mode import Mode  # noqa: E402
from libs.packets import AudioPacket  # noqa: E402
from libs.queues import LatestQueue  # noqa: E402
from services.sync.main import SyncService  # noqa: E402

SR = 48000


class FakeState:
    def __init__(self, mode=Mode.DUET, buffer_ms=80):
        self.mode = mode
        self.buffer_ms = buffer_ms
        self.pitch = 0
        self.mute = False


def make_sync(mode=Mode.DUET, *, duet_mix_db=0.0, with_singing=True):
    cfg = AppConfig()
    cfg.singing.duet_mix_db = duet_mix_db
    qs = {
        "swapped_frames": LatestQueue(2),
        "converted_audio": LatestQueue(16),
        "singing_audio": LatestQueue(16),
        "audio_ready": LatestQueue(16),
        "video_ready": LatestQueue(2),
        "audio_clock": LatestQueue(1),
    }
    if not with_singing:
        qs.pop("singing_audio")
    state = FakeState(mode)
    svc = SyncService(cfg, qs, threading.Event(), {"state": state})
    svc.setup()
    return svc, qs


def ack(samples, seq=1, pts=0):
    return AudioPacket(pts_ns=pts, seq=seq, sample_rate=SR, channels=1,
                       samples=np.asarray(samples, dtype="float32"))


class TestDuetMix:
    def test_two_sources_are_mixed(self):
        svc, qs = make_sync(Mode.DUET)
        qs["converted_audio"].put(ack(np.full(100, 0.2)))
        qs["singing_audio"].put(ack(np.full(100, 0.3)))
        svc.step()
        out = qs["audio_ready"].get(timeout=0.1)
        assert out is not None
        assert float(out.samples[0]) == pytest.approx(0.5, rel=1e-5)
        # 注意：LatestQueue 在同进程内会把写入同时镜像到本地 deque 与跨进程管道，
        # 所以测试侧可能读到重复副本；生产环境生产/消费在不同进程，不会重复。
        assert svc._mixed_blocks >= 1

    def test_single_source_passthrough(self):
        svc, qs = make_sync(Mode.DUET)
        qs["converted_audio"].put(ack(np.full(100, 0.2)))     # 只有 mic
        svc.step()
        out = qs["audio_ready"].get(timeout=0.1)
        assert out is not None and float(out.samples[0]) == pytest.approx(0.2, rel=1e-5)
        assert svc._mixed_blocks == 0

    def test_avatar_only_passthrough(self):
        svc, qs = make_sync(Mode.DUET)
        qs["singing_audio"].put(ack(np.full(100, 0.35)))      # 只有分身
        svc.step()
        out = qs["audio_ready"].get(timeout=0.1)
        assert out is not None and float(out.samples[0]) == pytest.approx(0.35, rel=1e-5)

    def test_gain_db_applied_to_avatar(self):
        svc, qs = make_sync(Mode.DUET, duet_mix_db=-6.0)
        qs["converted_audio"].put(ack(np.full(100, 0.5)))
        qs["singing_audio"].put(ack(np.full(100, 0.5)))
        svc.step()
        out = qs["audio_ready"].get(timeout=0.1)
        # 0.5 + 0.5 * 10^(-6/20) ≈ 0.5 + 0.2506 = 0.7506
        assert float(out.samples[0]) == pytest.approx(0.7506, rel=1e-3)

    def test_not_duet_ignores_singing_audio(self):
        svc, qs = make_sync(Mode.MIRROR)
        qs["converted_audio"].put(ack(np.full(100, 0.2)))
        qs["singing_audio"].put(ack(np.full(100, 0.9)))       # 不应被混进来
        svc.step()
        out = qs["audio_ready"].get(timeout=0.1)
        assert float(out.samples[0]) == pytest.approx(0.2, rel=1e-5)

    def test_without_singing_queue_falls_back_to_passthrough(self):
        svc, qs = make_sync(Mode.DUET, with_singing=False)
        assert svc.singing_in is None
        qs["converted_audio"].put(ack(np.full(100, 0.2)))
        svc.step()
        out = qs["audio_ready"].get(timeout=0.1)
        assert float(out.samples[0]) == pytest.approx(0.2, rel=1e-5)
        assert svc._duet is False
