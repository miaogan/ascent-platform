"""DUET 混音测试：增益 / 对齐 / 削波保护。纯数学，零依赖。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.mixer import (  # noqa: E402
    Mixer,
    build_duet_mixer,
    db_to_gain,
    gain_to_db,
)


class TestDbMath:
    def test_zero_db_is_unity(self):
        assert db_to_gain(0.0) == pytest.approx(1.0)

    def test_minus_six_db_half(self):
        assert db_to_gain(-6.0) == pytest.approx(0.5012, rel=1e-3)

    def test_roundtrip(self):
        assert gain_to_db(db_to_gain(-3.0)) == pytest.approx(-3.0, rel=1e-4)

    def test_zero_gain_is_neg_inf(self):
        assert gain_to_db(0.0) == float("-inf")


class TestMix:
    def test_two_equal_signals_sum(self):
        a = np.full(100, 0.3, dtype="float32")
        b = np.full(100, 0.2, dtype="float32")
        out = Mixer(limiter=False, clip=False).mix_pair(a, b).samples
        assert out.shape[0] == 100
        assert float(out[0]) == pytest.approx(0.5, rel=1e-5)

    def test_gain_db_applied(self):
        a = np.full(100, 0.4, dtype="float32")
        b = np.zeros(100, dtype="float32")
        m = Mixer(gains_db={"avatar": -6.0}, limiter=False, clip=False)
        out = m.mix_pair(a, b, name_a="avatar", name_b="mic").samples
        assert float(out[0]) == pytest.approx(0.4 * db_to_gain(-6.0), rel=1e-4)

    def test_shorter_is_zero_padded(self):
        a = np.ones(100, dtype="float32") * 0.2
        b = np.ones(60, dtype="float32") * 0.2
        out = Mixer(limiter=False, clip=False).mix_pair(a, b).samples
        assert out.shape[0] == 100
        assert float(out[50]) == pytest.approx(0.4, rel=1e-5)
        assert float(out[80]) == pytest.approx(0.2, rel=1e-5)   # 后半段只剩 a

    def test_empty_returns_empty(self):
        r = Mixer().mix_pair(np.zeros(0, dtype="float32"), np.zeros(0, dtype="float32"))
        assert r.samples.size == 0 and r.sources == 0

    def test_mono_fits_stereo(self):
        a = np.ones((50, 1), dtype="float32") * 0.1
        b = np.ones((50, 2), dtype="float32") * 0.1
        out = Mixer(limiter=False, clip=False).mix_pair(a, b).samples
        assert out.shape == (50, 2)
        assert float(out[0, 1]) == pytest.approx(0.2, rel=1e-5)


class TestProtection:
    def test_limiter_scales_below_ceiling(self):
        a = np.full(100, 0.9, dtype="float32")
        b = np.full(100, 0.9, dtype="float32")     # 和 = 1.8 > ceiling
        r = Mixer(ceiling=0.98).mix_pair(a, b)
        assert r.limited is True
        assert r.peak_after <= 0.98 + 1e-6
        assert r.peak_before > 1.0
        assert r.gain_reduction_db > 0

    def test_clip_when_limiter_off(self):
        a = np.full(100, 0.9, dtype="float32")
        b = np.full(100, 0.9, dtype="float32")
        r = Mixer(limiter=False, clip=True).mix_pair(a, b)
        assert r.clipped == 100
        assert float(np.max(np.abs(r.samples))) <= 1.0

    def test_no_limit_when_quiet(self):
        a = np.full(100, 0.1, dtype="float32")
        b = np.full(100, 0.1, dtype="float32")
        r = Mixer().mix_pair(a, b)
        assert r.limited is False and r.clipped == 0


class TestDuetFactory:
    def test_factory_attaches_avatar_gain(self):
        m = build_duet_mixer(avatar_gain_db=-6.0)
        assert m.gains_db["avatar"] == -6.0
        assert m.gains_db["mic"] == 0.0

    def test_factory_mix_end_to_end(self):
        m = build_duet_mixer(avatar_gain_db=-6.0)
        mic = np.full(80, 0.5, dtype="float32")
        avatar = np.full(80, 0.5, dtype="float32")
        r = m.mix_pair(mic, avatar, name_a="mic", name_b="avatar")
        # 0.5 + 0.5*0.5012 ≈ 0.7506
        assert float(r.samples[0]) == pytest.approx(0.7506, rel=1e-3)
        assert r.limited is False
