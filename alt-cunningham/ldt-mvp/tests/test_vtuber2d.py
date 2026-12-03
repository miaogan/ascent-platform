"""2D 虚拟主播参数层测试。

守的是"像不像虚拟主播"这条线，四件事错了就会露机器味：
  1. 情绪 → 表情参数的映射方向对（笑要嘴角上扬，不是眉毛上扬）
  2. 平滑过渡真的平滑（不跳变），且时间常数按参数分档
  3. 情绪滞留：说了开心的话，脸不会在话音刚落瞬间板回去
  4. 惯性动作确定可复现（给定种子 → 给定输出），且眨眼不是方波
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.viseme import VISEME_KEYS                       # noqa: E402
from libs.vtuber2d import (                               # noqa: E402
    Avatar2DController,
    Blinker2D,
    IdleMotionGen,
    _EXPRESSION_TABLE,
    _NEUTRAL,
    _mouth_shape_from_visemes,
    expression_params,
)


# ---------------------------------------------------------------- 表情映射
class TestExpressionParams:
    def test_neutral_at_zero_intensity(self):
        p = expression_params("excited", intensity=0.0)
        n = expression_params("neutral")
        assert p == n, "强度 0 必须完全退回中性"

    def test_full_intensity_matches_table(self):
        p = expression_params("positive", intensity=1.0)
        assert p["mouth_curve"] > 0.7, "positive 嘴角要明显上扬"

    def test_happy_is_smile_not_brow(self):
        """笑 = 嘴角上扬，不是挑眉毛。方向错了整张脸都很怪。"""
        p = expression_params("positive")
        assert p["mouth_curve"] > p["brow_raise"]

    def test_tired_half_closed_eyes(self):
        p = expression_params("tired")
        assert p["eye_open"] < 0.7

    def test_angry_furrows_brow(self):
        p = expression_params("angry")
        assert p["brow_furrow"] > 0.9

    def test_excited_opens_wide(self):
        p = expression_params("excited")
        assert p["eye_wide"] > 0.5
        assert p["pupil"] > 0.6

    def test_unknown_emotion_is_neutral(self):
        assert expression_params("martian") == expression_params("neutral")

    def test_all_params_in_range(self):
        for emo in ("neutral", "positive", "excited", "curious",
                    "negative", "tired", "hesitant", "angry"):
            p = expression_params(emo, intensity=1.0)
            assert set(p) == set(expression_params("neutral"))
            for k, v in p.items():
                assert 0.0 <= v <= 1.3, "%s/%s=%s" % (emo, k, v)

    def test_mid_intensity_between(self):
        lo = expression_params("positive", intensity=0.0)
        mid = expression_params("positive", intensity=0.5)
        hi = expression_params("positive", intensity=1.0)
        assert lo["mouth_curve"] < mid["mouth_curve"] < hi["mouth_curve"]


# ---------------------------------------------------------------- 平滑过渡
class TestSmoothing:
    def test_no_jump_on_switch(self):
        """切情绪的瞬间不能跳变——逐帧差值必须小于硬切幅度。"""
        c = Avatar2DController()
        c.set_emotion("neutral", 0)
        for t in range(0, 200, 16):
            c.frame(t)
        before = c.frame(200)
        c.set_emotion("excited", 200)
        after = c.frame(216)
        # 16ms 内不可能从 0 冲到 0.85
        assert abs(after.brow_raise - before.brow_raise) < 0.3

    def test_converges_to_target(self):
        """2 秒内必须追上目标（excited 的滞留是 2.6s，别跑过头——
        跑过去情绪已经回中性，这个断言就失去意义了）。"""
        c = Avatar2DController()
        c.set_emotion("excited", 0)
        f = None
        for t in range(0, 2000, 16):
            f = c.frame(t)
        assert f is not None
        assert f.brow_raise > 0.7, "追了半天没追上目标"

    def test_variable_dt_supported(self):
        """帧间隔不固定（浏览器掉帧、后端积压）也不能炸。"""
        c = Avatar2DController()
        c.set_emotion("positive", 0)
        for t in (0, 5, 900, 901, 1700):
            c.frame(t)
        assert True

    def test_reset_clears_state(self):
        c = Avatar2DController()
        c.set_emotion("angry", 0)
        for t in range(0, 2000, 16):
            c.frame(t)
        c.reset()
        f = c.frame(2000)
        assert f.emotion == "neutral"
        assert f.brow_furrow < 0.2


# ---------------------------------------------------------------- 情绪滞留
class TestEmotionHold:
    def test_expression_persists_after_hold(self):
        """happy 的滞留比 neutral 长：说完开心的事脸要挂一会儿。"""
        c = Avatar2DController()
        c.set_emotion("positive", 1000)
        for t in range(1000, 1500, 16):
            f = c.frame(t)
        assert f.emotion == "positive", "刚说完就变脸，太机器"

    def test_returns_to_neutral_after_hold(self):
        c = Avatar2DController()
        c.set_emotion("positive", 0)
        f = None
        for t in range(0, 6000, 16):
            f = c.frame(t)
        assert f.emotion == "neutral"
        assert f.mouth_curve < 0.4

    def test_custom_hold(self):
        c = Avatar2DController()
        c.set_emotion("positive", 0, hold_ms=500)
        for t in range(0, 400, 16):
            f = c.frame(t)
        assert f.emotion == "positive"
        for t in range(400, 900, 16):
            f = c.frame(t)
        assert f.emotion == "neutral"

    def test_hold_scale(self):
        """hold_scale 放大滞留——有人就是想要"反应慢半拍"的人设。"""
        c = Avatar2DController(hold_scale=3.0)
        c.set_emotion("excited", 0)
        f = None
        for t in range(0, 4000, 16):
            f = c.frame(t)
        assert f.emotion == "excited", "放大 3 倍后还在滞留期内"

    def test_invalid_hold_scale(self):
        import pytest
        with pytest.raises(ValueError):
            Avatar2DController(hold_scale=0)


# ---------------------------------------------------------------- 嘴形
class TestMouthShape:
    def test_empty_visemes_is_closed(self):
        assert _mouth_shape_from_visemes({}) == (0.5, 0.0)

    def test_all_zero_is_closed(self):
        assert _mouth_shape_from_visemes({k: 0.0 for k in VISEME_KEYS}) == (0.5, 0.0)

    def test_ih_is_widest(self):
        w, r = _mouth_shape_from_visemes({"ih": 1.0})
        assert w > 0.9 and r < 0.1

    def test_ou_is_roundest_and_narrow(self):
        w, r = _mouth_shape_from_visemes({"ou": 1.0})
        assert r > 0.9 and w < 0.3

    def test_aa_between(self):
        w, r = _mouth_shape_from_visemes({"aa": 1.0})
        assert 0.3 < w < 0.6 and 0.3 < r < 0.8

    def test_mixed_visemes_weighted(self):
        w, r = _mouth_shape_from_visemes({"ih": 1.0, "ou": 1.0})
        # 一半咧一半圆 → 中间值
        assert 0.4 < w < 0.7
        assert 0.3 < r < 0.6

    def test_shape_normalized_by_total(self):
        """放大一倍不影响形状——前端不关心绝对幅度。"""
        a = _mouth_shape_from_visemes({"aa": 0.5, "ih": 0.2})
        b = _mouth_shape_from_visemes({"aa": 1.0, "ih": 0.4})
        assert abs(a[0] - b[0]) < 0.05
        assert abs(a[1] - b[1]) < 0.05


# ---------------------------------------------------------------- 惯性动作
class TestIdleMotion:
    def test_deterministic_with_seed(self):
        a = IdleMotionGen(seed=42)
        b = IdleMotionGen(seed=42)
        for t in range(0, 5000, 50):
            assert a.frame(t) == b.frame(t), t

    def test_breath_oscillates(self):
        g = IdleMotionGen(seed=1)
        vals = [g.frame(t).breath for t in range(0, 9000, 100)]
        assert max(vals) > 0.9 and min(vals) < 0.1

    def test_gaze_stays_bounded(self):
        g = IdleMotionGen(seed=7)
        for t in range(0, 20000, 37):
            m = g.frame(t)
            assert -0.61 <= m.gaze_x <= 0.61, t
            assert -0.36 <= m.gaze_y <= 0.36, t

    def test_gaze_moves(self):
        """视线必须真的会动——不动就是死物。"""
        g = IdleMotionGen(seed=7)
        seen = {round(g.frame(t).gaze_x, 3) for t in range(0, 20000, 100)}
        assert len(seen) > 5

    def test_sway_bounded(self):
        g = IdleMotionGen(seed=3)
        for t in range(0, 20000, 53):
            assert 0.0 <= g.frame(t).sway <= 1.3

    def test_reset_restores(self):
        g = IdleMotionGen(seed=5)
        [g.frame(t) for t in range(0, 5000, 100)]
        g.reset()
        fresh = IdleMotionGen(seed=5)
        for t in range(0, 5000, 100):
            assert g.frame(t) == fresh.frame(t)


# ---------------------------------------------------------------- 眨眼
class TestBlinker2D:
    def test_not_square_wave(self):
        """方波眨眼一眼假。取一次眨眼的中间态，必须有很多非 0/1 值。"""
        b = Blinker2D(seed=11)
        vals = []
        for t in range(0, 60000, 4):
            v = b.value(t)
            if 0.0 < v < 1.0:
                vals.append(v)
        assert len(vals) > 50, "几乎没有过渡态 → 是方波"

    def test_blinks_occur(self):
        b = Blinker2D(seed=11)
        closed = sum(1 for t in range(0, 60000, 4) if b.value(t) > 0.9)
        assert closed > 5, "60 秒内几乎不眨眼"

    def test_deterministic(self):
        a, c = Blinker2D(seed=9), Blinker2D(seed=9)
        for t in range(0, 20000, 7):
            assert a.value(t) == c.value(t)

    def test_close_faster_than_open(self):
        """闭得快、张得慢——人眼是这样，反过来会很滑稽。"""
        b = Blinker2D(close_ms=40, open_ms=200, seed=1)
        # 找到一次闭合的起始
        prev = 0.0
        for t in range(0, 30000, 1):
            v = b.value(t)
            if prev == 0.0 and 0.0 < v < 1.0:
                # 记下从 0 到 1 用了多久
                t0 = t
                while b.value(t) < 1.0:
                    t += 1
                close_dur = t - t0
                t1 = t
                while b.value(t) > 0.0:
                    t += 1
                open_dur = t - t1
                assert close_dur < open_dur
                return
            prev = v

    def test_invalid_mean_interval(self):
        import pytest
        with pytest.raises(ValueError):
            Blinker2D(mean_interval_s=0)

    def test_reset(self):
        b = Blinker2D(seed=3)
        [b.value(t) for t in range(0, 30000, 5)]
        b.reset()
        fresh = Blinker2D(seed=3)
        for t in range(0, 30000, 5):
            assert b.value(t) == fresh.value(t)


# ---------------------------------------------------------------- 帧输出
class TestFrameOutput:
    def test_to_dict_is_json_friendly(self):
        import json
        c = Avatar2DController()
        c.set_emotion("positive", 0)
        f = c.frame(100, mouth=0.5, visemes={"aa": 1.0}, speaking=True, source="audio")
        d = f.to_dict()
        json.dumps(d)                     # 不能抛
        assert d["emotion"] == "positive"
        assert "visemes" in d

    def test_visemes_passed_through(self):
        c = Avatar2DController()
        f = c.frame(100, visemes={"aa": 0.8, "ih": 0.2}, speaking=True, source="audio")
        assert f.visemes["aa"] == 0.8
        assert f.mouth_width > 0.3

    def test_speaking_flag_and_source(self):
        c = Avatar2DController()
        f = c.frame(100, speaking=True, source="audio")
        assert f.speaking is True and f.source == "audio"

    def test_mouth_falls_back_to_rms_without_visemes(self):
        """没 viseme（合成链路/老前端）也不能嘴不动。"""
        c = Avatar2DController()
        f = c.frame(100, mouth=0.6, speaking=True)
        assert f.mouth_open > 0.5

    def test_idle_when_not_speaking(self):
        c = Avatar2DController()
        f = c.frame(100)
        assert f.speaking is False
        assert f.source == "idle"


# ---------------------------------------------------------------- 前后端表同步
class TestFrontendTableSync:
    """前端（demo/vtuber2d.html 的演示模式）有一份表情表的 JS 副本。

    为什么会有副本：演示模式（?demo=1）不连后端，表情只能在前端算。
    而**副本必然漂移**——改了后端忘了前端，表现为"演示里很兴奋，
    接上后端却很平静"这种最难查的观感差异。

    所以这里直接把 HTML 里的 JS 表解析出来跟 Python 表逐项比对。
    要加情绪/调参数，必须同时改两处，否则测试直接红。
    """

    HTML = ROOT.parent / "ldt-mvp-desktop" / "src" / "pages" / "Vtuber2DPage.tsx"

    def _js_table(self):
        """从 HTML 里抠出 DEMO_NEUTRAL / DEMO_EXPR 两个字面量并转成 Python。

        JS 对象字面量不是 Python 语法，要转三处：
          · 裸键  brow_raise: 0   → "brow_raise": 0
          · 缩写浮点  .5          → 0.5
          · 嵌套对象靠 \n} 定界（非贪婪会停在第一个内层 } 上）
        """
        import io
        import re
        src = io.open(self.HTML, encoding="utf-8").read()
        # TSX 版带类型注解（Record<string, number> = {...}），正则放宽到「冒号+类型+等号」可选
        m = re.search(
            r"const DEMO_NEUTRAL[^=]*=\s*(\{.*?\})\s*\n\s*const DEMO_EXPR[^=]*=\s*(\{.*?\n\})",
            src, re.S)
        assert m, "在 Vtuber2DPage.tsx 里找不到 DEMO_NEUTRAL / DEMO_EXPR——改名了？"

        def js2py(t: str):
            t = re.sub(r"([{,]\s*)([A-Za-z_$][\w$]*)\s*:", r'\1"\2":', t)
            t = re.sub(r"(?<![\d.])\.(\d)", r"0.\1", t)
            return t

        return eval(js2py(m.group(1))), eval(js2py(m.group(2)))   # noqa: S307

    def test_neutral_matches(self):
        js_neutral, _ = self._js_table()
        assert js_neutral == _NEUTRAL, (
            "DEMO_NEUTRAL 与 libs/vtuber2d.py::_NEUTRAL 不一致：%r vs %r"
            % (js_neutral, _NEUTRAL))

    def test_same_emotion_set(self):
        _, js_expr = self._js_table()
        assert set(js_expr) == set(_EXPRESSION_TABLE), (
            "情绪集合不一致：JS %s vs Python %s"
            % (sorted(js_expr), sorted(_EXPRESSION_TABLE)))

    def test_every_delta_matches(self):
        """逐情绪、逐参数比对**满强度**目标值。"""
        _, js_expr = self._js_table()
        for emo, py_full in _EXPRESSION_TABLE.items():
            js_full = dict(_NEUTRAL, **js_expr.get(emo, {}))
            for k, v in py_full.items():
                assert k in js_full, "%s 缺少参数 %s" % (emo, k)
                assert abs(js_full[k] - v) < 1e-6, (
                    "%s.%s：JS %s ≠ Python %s" % (emo, k, js_full[k], v))
            # 反向：JS 不能有 Python 没有的参数
            for k in js_full:
                assert k in py_full, "%s 多了参数 %s" % (emo, k)
