"""整脸口型驱动契约：正方形化、整脸优先、只改下半脸、颜色对齐。

为什么单列一组
--------------
2026-11-21 之前的实现把**嘴部条带**（240×117，宽高比 2.05）当模型输入，
`_face_input` 又硬拉成 96×96 —— 等于给 Wav2Lip 看一张横向压扁的脸。
后果是「唇线几乎不动 + 嘴下出彩色斑块」，而当时的结论被写成
"动漫底图 + Wav2Lip 走不通，别再调参"。

真因是喂错了东西：Wav2Lip 训练时输入是**整张对齐人脸**（遮下半部）。
修好之后实测（同 3s 中文语音，90 帧）：

    | 路径            | 嘴部帧间差异 | vs 底图差异 |
    |-----------------|--------------|-------------|
    | 整脸 513²       | 2.62  ✅      | 7.19        |
    | 嘴部条带 240×117| 0.33  ❌      | 2.97        |

这组测试把三条不变量钉住，防止将来又被"优化"回条带：

1. 整脸框必须正方形（等比裁，不拉伸）；
2. `infer` 有 `face_img` 就必须用它，`mouth_roi` 只是兜底；
3. 合成时**上半脸逐像素等于底图**——眼睛/眉毛永远是原图，不许被 96×96 的重建污染。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.avatar.main import square_box  # noqa: E402
from services.avatar.wav2lip import Wav2LipEngine  # noqa: E402


# ------------------------------------------------------------------ 正方形化
class TestSquareBox:
    def test_widens_to_square_keeping_center(self):
        # 400×300 的人脸框 → 边长取长边 400，中心不动
        x, y, w, h = square_box((100, 100, 400, 300), (1280, 720))
        assert (w, h) == (400, 400)
        assert x == 100
        assert y == 100 + 150 - 200          # 中心 250 → 上边 50

    def test_tall_box_also_squared(self):
        x, y, w, h = square_box((100, 100, 300, 400), (1280, 720))
        assert (w, h) == (400, 400)
        assert x == 100 + 150 - 200

    def test_shifts_inside_frame_instead_of_shrinking(self):
        """贴边时平移而不是缩小——缩小会改变脸在框内的占比，模型对占比敏感。"""
        x, y, w, h = square_box((0, 0, 400, 400), (1280, 720))
        assert x == 0 and y == 0
        x, y, w, h = square_box((1200, 700, 400, 400), (1280, 720))
        assert x == 1280 - 400
        assert y == 720 - 400
        assert (w, h) == (400, 400)

    def test_side_clamped_to_frame(self):
        """框比画面还大时，边长夹到画面短边，仍保持正方形。"""
        x, y, w, h = square_box((-100, -100, 2000, 2000), (1280, 720))
        assert (w, h) == (720, 720)
        assert x >= 0 and y >= 0
        assert x + w <= 1280 and y + h <= 720


# ------------------------------------------------------------------ 输入分派
class TestInferPrefersFace:
    """不依赖 torch：把 _mel / _face_input 打桩，只验证"选哪个区域"。"""

    @staticmethod
    def _bare_engine(monkeypatch):
        eng = Wav2LipEngine.__new__(Wav2LipEngine)
        eng.ready = True
        eng.fp16 = False
        eng.device = "cpu"
        eng.hint = ""
        eng._warned_aspect = False
        eng._torch = object()                       # 到不了网络那一步
        monkeypatch.setattr(eng, "_mel",
                            lambda a, sr: np.zeros((1, 80, 16), dtype="float32"))
        return eng

    def test_face_img_wins_over_mouth_roi(self, monkeypatch):
        eng = self._bare_engine(monkeypatch)
        face = np.zeros((513, 513, 3), dtype="uint8")
        mouth = np.zeros((117, 240, 3), dtype="uint8")
        seen = {}

        def spy(img):
            seen["shape"] = img.shape
            raise RuntimeError("stop-before-network")

        monkeypatch.setattr(eng, "_face_input", staticmethod(spy))
        with pytest.raises(RuntimeError, match="stop-before-network"):
            eng.infer(np.zeros(4800, dtype="float32"), 48000,
                      mouth_roi=mouth, face_img=face)
        assert seen["shape"] == face.shape

    def test_falls_back_to_mouth_roi(self, monkeypatch):
        eng = self._bare_engine(monkeypatch)
        mouth = np.zeros((117, 240, 3), dtype="uint8")
        seen = {}

        def spy(img):
            seen["shape"] = img.shape
            raise RuntimeError("stop-before-network")

        monkeypatch.setattr(eng, "_face_input", staticmethod(spy))
        with pytest.raises(RuntimeError, match="stop-before-network"):
            eng.infer(np.zeros(4800, dtype="float32"), 48000, mouth_roi=mouth)
        assert seen["shape"] == mouth.shape

    def test_wide_region_warns_once(self, monkeypatch, caplog):
        """宽扁输入是"喂错了"的指纹，必须留下痕迹，但只留一次。"""
        import logging

        eng = self._bare_engine(monkeypatch)
        monkeypatch.setattr(eng, "_face_input",
                            staticmethod(lambda img: (_ for _ in ()).throw(
                                RuntimeError("stop"))))
        mouth = np.zeros((117, 240, 3), dtype="uint8")
        with caplog.at_level(logging.WARNING, logger="avatar.wav2lip"):
            for _ in range(3):
                with pytest.raises(RuntimeError):
                    eng.infer(np.zeros(4800, dtype="float32"), 48000, mouth_roi=mouth)
        hits = [r for r in caplog.records if "宽扁" in r.getMessage()]
        assert len(hits) == 1, f"应只告警一次，实际 {len(hits)} 次"

    def test_no_input_returns_none(self, monkeypatch):
        eng = self._bare_engine(monkeypatch)
        assert eng.infer(np.zeros(4800, dtype="float32"), 48000) is None


# ------------------------------------------------------------------ 合成
# 只让合成那组依赖 cv2：正方形化与输入分派是纯 numpy，主进程 py313 也要能测。
# （曾经的写法是模块级 importorskip，结果 py313 上整组 8 个测试一起消失。）
try:
    import cv2  # noqa: F401
    _HAS_CV2 = True
except ImportError:                                     # pragma: no cover
    _HAS_CV2 = False

from services.avatar.main import AvatarService  # noqa: E402


def _bare_service(base: np.ndarray, face_box):
    svc = object.__new__(AvatarService)
    svc.base = base
    svc.face_box = face_box
    return svc


@pytest.mark.skipif(not _HAS_CV2, reason="像素合成需要 opencv（装在本机 .venv-ml）")
class TestCompositeFace:
    def test_upper_face_is_bit_identical_to_base(self):
        """上半脸必须是**原图像素**（不是"看起来差不多"）。

        模型只值 96×96，重建出来的眼睛一定不如原图；一旦参与混合，
        观感立刻变成"眼珠子换了个人"。
        """
        rng = np.random.default_rng(0)
        base = rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)
        box = (380, 61, 513, 513)
        svc = _bare_service(base, box)
        patch = np.full((96, 96, 3), 200, dtype=np.uint8)     # 全白脸，最容易看出来

        out = svc._composite_face(base, patch)

        x, y, w, h = box
        cut = int(h * 0.42)
        np.testing.assert_array_equal(out[y:y + cut, x:x + w], base[y:y + cut, x:x + w])
        # 框外区域也必须原样
        np.testing.assert_array_equal(out[:y], base[:y])

    def test_mouth_region_actually_changes(self):
        rng = np.random.default_rng(1)
        base = rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)
        box = (380, 61, 513, 513)
        svc = _bare_service(base, box)
        patch = np.full((96, 96, 3), 250, dtype=np.uint8)

        out = svc._composite_face(base, patch)

        x, y, w, h = box
        mouth = (slice(y + int(h * 0.66), y + int(h * 0.82)), slice(x + w // 3, x + 2 * w // 3))
        assert np.abs(out[mouth].astype("int16") - base[mouth].astype("int16")).mean() > 5

    def test_color_is_pulled_back_towards_base(self):
        """Reinhard 对齐后，下半脸通道均值应接近底图，抑制"黄绿嘴"。

        不对齐时全白的 patch 贴上去会让下半脸整体亮到 200+；
        对齐后应落在底图原有水平附近。
        """
        rng = np.random.default_rng(2)
        base = np.full((720, 1280, 3), 120, dtype=np.uint8)
        base[..., 2] = 150                                    # 偏红的肤色（BGR）
        box = (380, 61, 513, 513)
        svc = _bare_service(base, box)
        patch = np.full((96, 96, 3), 240, dtype=np.uint8)

        out = svc._composite_face(base, patch)

        x, y, w, h = box
        lower = out[y + int(h * 0.70):y + int(h * 0.80), x + w // 3:x + 2 * w // 3]
        ref = base[y + int(h * 0.70):y + int(h * 0.80), x + w // 3:x + 2 * w // 3]
        for c in range(3):
            assert abs(float(lower[..., c].mean()) - float(ref[..., c].mean())) < 25
