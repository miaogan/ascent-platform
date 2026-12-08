"""同步补偿逻辑测试：这是最容易出错、也最难在真机上复现的部分。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs.sync_core import ClockAction, Decision, SyncCore  # noqa: E402

MS = 1_000_000


class TestDecisionZones:
    @pytest.mark.parametrize("drift_ms,expected", [
        (0, Decision.EMIT),
        (30, Decision.EMIT),
        (-30, Decision.EMIT),
        (-80, Decision.SKIP),        # 小落后 → 丢帧追
        (-200, Decision.RESYNC),     # 大落后 → 拨时钟
        (150, Decision.DROP_TOO_EARLY),
    ])
    def test_zone(self, drift_ms, expected):
        core = SyncCore(drift_tolerance_ms=40, skip_threshold_ms=120, max_video_ahead_ms=120)
        d, _, _ = core.decide(drift_ms * MS, 0)
        assert d is expected

    def test_resync_returns_shift(self):
        core = SyncCore(drift_tolerance_ms=40, skip_threshold_ms=120)
        d, action, shift = core.decide(-300 * MS, 0)
        assert d is Decision.RESYNC
        assert action is ClockAction.DELAY_AUDIO
        # 只需拨到容差边界：300 - 40 = 260ms
        assert shift == pytest.approx(260 * MS, rel=0.01)

    def test_resync_is_capped(self):
        core = SyncCore(drift_tolerance_ms=40, skip_threshold_ms=120, max_resync_ms=200)
        _, _, shift = core.decide(-2000 * MS, 0)
        assert shift == pytest.approx(200 * MS, rel=0.01)


class TestConvergence:
    """核心诉求：持续落后时，系统必须能自己追回来，而不是一直丢帧。"""

    def test_skip_converges(self):
        core = SyncCore(drift_tolerance_ms=40, skip_threshold_ms=120)
        video_pts, audio_clock = -100 * MS, 0
        hops = skipped = 0
        dec = Decision.SKIP
        while dec is not Decision.EMIT and hops < 20:
            dec, _, _ = core.decide(video_pts, audio_clock)
            if dec is Decision.SKIP:
                skipped += 1
                video_pts += 33 * MS      # 丢一帧，等下一帧（30fps）
            hops += 1
        assert dec is Decision.EMIT
        assert skipped <= 3, f"追上 100ms 用了 {skipped} 帧"

    def test_resync_converges_in_one_step(self):
        core = SyncCore(drift_tolerance_ms=40, skip_threshold_ms=120)
        d, action, shift = core.decide(-500 * MS, 0)
        assert action is ClockAction.DELAY_AUDIO
        # 应用补偿后重判：应落在可放行区间
        d2, _, _ = core.decide(-500 * MS + shift, 0)
        assert d2 is Decision.EMIT

    def test_never_oscillates(self):
        """容差边界附近：-39ms 必放行；-41ms 在小落后区只丢这一帧，不触发拨时钟。"""
        core = SyncCore(drift_tolerance_ms=40, skip_threshold_ms=120)
        seq = [core.decide(d, 0)[0] for d in (-39 * MS, -41 * MS, -39 * MS, -41 * MS)]
        assert seq == [Decision.EMIT, Decision.SKIP, Decision.EMIT, Decision.SKIP]
        assert core.stats.resyncs == 0          # 关键：不升级为时钟拨动


class TestStats:
    def test_p95_tracks_drift(self):
        core = SyncCore()
        for _ in range(100):
            core.decide(10 * MS, 0)     # 稳定 10ms
        for _ in range(5):
            core.decide(100 * MS, 0)    # 少量大偏移
        assert core.stats.drift_p95_ms >= 10
        assert core.healthy is True

    def test_unhealthy_when_persistent_drift(self):
        core = SyncCore(drift_tolerance_ms=40)
        for _ in range(50):
            # 每轮都拨到容差边界，但视频始终没追上（模拟持续掉帧）
            core.decide(-300 * MS, 0)
        assert core.healthy is False
        assert core.stats.injected_ms > 0
        assert core.stats.resyncs == 50
