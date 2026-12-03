"""口型驱动层测试。

覆盖四件事——这四件错了，数字人的嘴就会"不像在说话"：
    * RMS 包络本身算得对
    * attack/release 不对称（张嘴快、闭嘴慢）真的生效
    * 没有音频时能干净地回落到 idle（而不是卡在半张)
    * 合成兜底与 viseme 钩子的行为边界
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.lipsync import (  # noqa: E402
    Blinker,
    DriveFrame,
    DriveTracker,
    SyntheticDrive,
    VISEME_KEYS,
    rms,
)

SR = 48000


def _tone(ms: int, amp: float) -> np.ndarray:
    """一段等幅 PCM（ms 毫秒）。"""
    n = int(SR * ms / 1000)
    return np.full(n, amp, dtype=np.float32)


# ---------------------------------------------------------------- rms
class TestRms:
    def test_unit_signal(self):
        assert rms(np.ones(100, dtype=np.float32)) == pytest.approx(1.0)

    def test_constant_half(self):
        assert rms(_tone(50, 0.5)) == pytest.approx(0.5)

    def test_empty_is_zero_not_nan(self):
        assert rms(np.zeros(0, dtype=np.float32)) == 0.0

    def test_accepts_nested_shape(self):
        # 立体声 (n, 2) 也要能算（取整体均方根）
        x = np.ones((100, 2), dtype=np.float32) * 0.5
        assert rms(x) == pytest.approx(0.5)


# ---------------------------------------------------------------- 包络与平滑
class TestDriveTracker:
    def test_ctor_rejects_bad_args(self):
        with pytest.raises(ValueError):
            DriveTracker(sample_rate=0)
        with pytest.raises(ValueError):
            DriveTracker(rate_hz=0)

    def test_fresh_tracker_is_idle(self):
        f = DriveTracker().frame(ts_ms=0)
        assert f.source == "idle" and f.mouth == 0.0

    def test_loud_audio_opens_mouth(self):
        t = DriveTracker(gain=1.0, floor=0.0)
        t.push(_tone(100, 0.8), ts_ms=0)
        assert t.frame(ts_ms=0).mouth > 0.4

    def test_mouth_opens_faster_than_it_closes(self):
        """同一个 60ms 窗口：上升幅度应显著大于下降幅度。"""
        t = DriveTracker(gain=1.0, floor=0.0, attack_ms=25.0, release_ms=180.0)
        loud = t.push(_tone(60, 0.6), ts_ms=0)
        quiet = t.push(_tone(60, 0.0), ts_ms=60)
        rise, fall = loud, loud - quiet
        assert rise > 2.0 * fall

    def test_floor_kills_mic_noise(self):
        t = DriveTracker(gain=1.0, floor=0.05)
        t.push(_tone(100, 0.01), ts_ms=0)          # 远低于 floor
        assert t.frame(ts_ms=0).mouth == 0.0

    def test_gain_amplifies_quiet_tts(self):
        quiet = _tone(100, 0.05)
        low = DriveTracker(gain=0.5, floor=0.0, attack_ms=1.0)
        high = DriveTracker(gain=4.0, floor=0.0, attack_ms=1.0)
        low.push(quiet, ts_ms=0)
        high.push(quiet, ts_ms=0)
        assert high.frame(ts_ms=0).mouth > low.frame(ts_ms=0).mouth

    def test_gap_lets_mouth_close(self):
        """喂完音频后不再有新音频 → 按 release 曲线自然回落。"""
        t = DriveTracker(gain=1.0, floor=0.0, release_ms=180.0)
        t.push(_tone(60, 1.0), ts_ms=0)
        opened = t.frame(ts_ms=0).mouth
        closed = t.frame(ts_ms=180).mouth
        assert 0.0 < closed < opened

    def test_long_silence_falls_back_to_idle(self):
        t = DriveTracker(gain=1.0, floor=0.0, release_ms=180.0)
        t.push(_tone(60, 1.0), ts_ms=0)
        f = t.frame(ts_ms=5000)                    # > 4 * release
        assert f.source == "idle" and f.mouth == 0.0

    def test_frame_does_not_mutate_state(self):
        """frame() 必须是纯读——否则同一帧连发两次会越读越小。"""
        t = DriveTracker(gain=1.0, floor=0.0)
        t.push(_tone(60, 1.0), ts_ms=0)
        a = t.frame(ts_ms=0)
        b = t.frame(ts_ms=0)
        assert a == b

    def test_empty_push_is_safe(self):
        t = DriveTracker()
        assert t.push(np.zeros(0, dtype=np.float32), ts_ms=0) == 0.0

    def test_reset_clears(self):
        t = DriveTracker(gain=1.0, floor=0.0)
        t.push(_tone(60, 1.0), ts_ms=0)
        t.reset()
        assert t.frame(ts_ms=100).source == "idle"

    def test_source_is_audio_when_fresh(self):
        t = DriveTracker(gain=1.0, floor=0.0)
        t.push(_tone(20, 0.5), ts_ms=0)
        assert t.frame(ts_ms=20).source == "audio"


# ---------------------------------------------------------------- viseme 钩子
class TestVisemeHook:
    def test_disabled_by_default(self):
        t = DriveTracker(gain=1.0, floor=0.0)
        t.push(_tone(60, 1.0), ts_ms=0)
        assert t.frame(ts_ms=0).visemes == {}

    def test_hook_fills_five_presets(self):
        t = DriveTracker(gain=1.0, floor=0.0,
                         viseme_fn=lambda text: {"aa": 1.0, "ih": 0.0,
                                                 "ou": 0.0, "ee": 0.0, "oh": 0.0})
        t.push(_tone(60, 1.0), ts_ms=0)
        f = t.frame(ts_ms=0, text="你好")
        assert set(f.visemes) == set(VISEME_KEYS)
        assert f.visemes["aa"] == 1.0

    def test_broken_hook_does_not_break_mouth(self):
        def boom(_text):
            raise RuntimeError("音素表没加载")
        t = DriveTracker(gain=1.0, floor=0.0, viseme_fn=boom)
        t.push(_tone(60, 1.0), ts_ms=0)
        f = t.frame(ts_ms=0, text="你好")
        assert f.visemes == {} and f.mouth > 0.0

    def test_silent_frame_skips_hook(self):
        calls = []
        t = DriveTracker(gain=1.0, floor=0.0,
                         viseme_fn=lambda text: calls.append(text) or {})
        t.push(_tone(60, 1.0), ts_ms=0)
        t.frame(ts_ms=5000, text="不该被调用")      # idle
        assert calls == []


# ---------------------------------------------------------------- 合成兜底
class TestSyntheticDrive:
    def test_inactive_before_start(self):
        sd = SyntheticDrive()
        assert sd.active is False
        assert sd.frame(ts_ms=0).source == "idle"

    def test_empty_text_yields_nothing(self):
        sd = SyntheticDrive()
        assert sd.start("", ts_ms=0) == 0
        assert sd.active is False

    def test_frames_are_labelled_synthetic(self):
        sd = SyntheticDrive()
        dur = sd.start("你好啊你好啊", ts_ms=1000)
        assert dur > 0
        assert dur == sd.duration_ms()
        f = sd.frame(ts_ms=1010)
        assert f.source == "synthetic"

    def test_envelope_actually_moves(self):
        """窗口内既要有张开也要有闭合，否则前端看不到"说话"。"""
        sd = SyntheticDrive()
        dur = sd.start("今天天气不错啊真的不错", ts_ms=0)
        vals = [sd.frame(ts_ms=t).mouth for t in range(0, dur, 20)]
        assert any(v > 0.2 for v in vals)
        assert any(v == 0.0 for v in vals)

    def test_punctuation_is_a_pause(self):
        sd = SyntheticDrive()
        dur = sd.start("，。！？", ts_ms=0)
        vals = [sd.frame(ts_ms=t).mouth for t in range(0, dur, 20)]
        assert max(vals) == 0.0

    def test_falls_back_to_idle_when_done(self):
        sd = SyntheticDrive()
        dur = sd.start("你好", ts_ms=0)
        f = sd.frame(ts_ms=dur + 500)
        assert f.source == "idle" and sd.active is False

    def test_stop_is_immediate(self):
        sd = SyntheticDrive()
        sd.start("你好啊", ts_ms=0)
        sd.stop()
        assert sd.active is False and sd.frame(ts_ms=0).source == "idle"

    def test_same_text_is_reproducible(self):
        a, b = SyntheticDrive(), SyntheticDrive()
        da = a.start("同一句话", ts_ms=0)
        db = b.start("同一句话", ts_ms=0)
        assert da == db
        assert [a.frame(ts_ms=t).mouth for t in range(0, da, 20)] == \
               [b.frame(ts_ms=t).mouth for t in range(0, db, 20)]

    def test_ctor_rejects_bad_args(self):
        with pytest.raises(ValueError):
            SyntheticDrive(rate_hz=0)
        with pytest.raises(ValueError):
            SyntheticDrive(chars_per_sec=0)


# ---------------------------------------------------------------- 眨眼
class TestBlinker:
    def test_returns_only_zero_or_one(self):
        b = Blinker(seed=7)
        assert {b.value(t) for t in range(0, 20000, 37)} <= {0.0, 1.0}

    def test_blinks_within_period(self):
        b = Blinker(period_s=4.0, duration_ms=100, seed=7)
        vals = [b.value(t) for t in range(0, 4000, 10)]
        assert vals.count(1.0) > 0                      # 眨过
        # 占空比 = duration_ms / period_ms = 100 / 4000 = 0.025
        assert sum(vals) / len(vals) == pytest.approx(0.025, abs=0.005)

    def test_offset_makes_instances_desync(self):
        a, b = Blinker(period_s=4.0, seed=1), Blinker(period_s=4.0, seed=2)
        assert a.offset_ms != b.offset_ms

    def test_ctor_rejects_bad_period(self):
        with pytest.raises(ValueError):
            Blinker(period_s=0)


# ---------------------------------------------------------------- 序列化
class TestDriveFrameWire:
    def test_dict_shape(self):
        d = DriveFrame(mouth=0.123456, blink=1.0, energy=0.5, expr="excited",
                       source="audio", ts_ms=42).to_dict()
        assert d == {"mouth": 0.1235, "blink": 1.0, "energy": 0.5,
                     "expr": "excited", "source": "audio", "ts_ms": 42}

    def test_empty_visemes_omitted(self):
        assert "visemes" not in DriveFrame().to_dict()

    def test_visemes_rounded(self):
        d = DriveFrame(visemes={"aa": 0.123456}).to_dict()
        assert d["visemes"] == {"aa": 0.1235}

    def test_is_hashable_frozen(self):
        assert DriveFrame(mouth=1.0) == DriveFrame(mouth=1.0)
