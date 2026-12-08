"""口型引擎测试：网络结构 + 降级是否"说实话"。

为什么要有这组
--------------
1. `services/avatar/models_wav2lip.py` 是手写补进去的网络定义（官方仓库没有
   PyPI 包）。不验证前向传播的话，权重将来加载成功也可能output 形状不对，
   而这种错在运行时表现为"嘴部糊一块"，很难定位。
2. 两个引擎的降级路径以前是**静默**的：musetalk 的 infer 无条件 return None，
   wav2lip 缺网络定义也 silently 降级。表现都是"一张不动的照片"，
   日志干净得看不出问题。这组测试把"必须说清楚原因"钉成契约。

需要 torch 才能跑网络结构部分；没装时自动跳过那部分，降级契约照测。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from services.avatar.musetalk import MuseTalkEngine  # noqa: E402
from services.avatar.wav2lip import Wav2LipEngine  # noqa: E402

try:
    import torch as _torch
except ImportError:
    _torch = None

needs_torch = pytest.mark.skipif(_torch is None, reason="需要 torch")


# ---------------------------------------------------------------- 降级契约
class TestEngineDegradationIsHonest:
    """引擎不可用时必须给出可读原因，不能只返回 None 让画面假装在工作。"""

    def test_musetalk_is_explicitly_unimplemented(self):
        """musetalk 以前会假装 ready=True 但永不推理 —— 那是最糟的失败模式。"""
        eng = MuseTalkEngine("models/avatar/musetalk", device="cpu")
        assert eng.ready is False, "MuseTalk 未实现前，ready 必须是 False"
        assert eng.IMPLEMENTED is False
        assert eng.hint, "必须给出为什么不可用"
        assert "静态" in eng.hint or "未实现" in eng.hint
        # infer 返回 None 是允许的（调用方保持底图），但原因必须可见
        assert eng.infer(np.zeros(1600, dtype=np.float32), 16000,
                         mouth_roi=np.zeros((96, 96, 3), np.uint8)) is None

    def test_wav2lip_missing_weights_says_why(self, tmp_path):
        """降级必须说清"当前环境缺的那样东西"，而不是笼统的"静态人像"。

        降级链有两道闸，先到哪道取决于环境：
          * 缺 torch（无 GPU 的开发机 / conda 环境丢失）→ import 阶段就返回，
            hint 说的是"缺 torch"，**根本走不到权重检查**；
          * 有 torch → 才走到"权重文件不存在"分支，hint 含"权重"。
        原断言写死"权重"，在无 torch 环境必红——那是测试假设错误，不是
        功能缺陷（产品报"缺 torch"是诚实的）。这里按环境断言对应关键词：
        既保留"必须说出具体缺失物"的契约，又让本用例在任何环境都能跑。
        """
        eng = Wav2LipEngine(str(tmp_path / "nope.pth"), device="cpu")
        assert eng.ready is False
        assert eng.hint, "必须给出原因"
        expected = "torch" if _torch is None else "权重"
        assert expected in eng.hint, (
            f"降级原因应点明当前缺失物 {expected!r}，实际 hint={eng.hint!r}")

    def test_wav2lip_empty_path_says_so(self):
        eng = Wav2LipEngine("", device="cpu")
        assert eng.ready is False
        assert eng.hint

    def test_wav2lip_infer_returns_none_when_not_ready(self):
        eng = Wav2LipEngine("", device="cpu")
        assert eng.infer(np.zeros(1600, dtype=np.float32), 16000,
                         mouth_roi=np.zeros((96, 96, 3), np.uint8)) is None


# ---------------------------------------------------------------- 网络结构
@needs_torch
class TestWav2LipNetwork:
    """手写网络定义必须与官方结构一致：输入 6 通道 mel 16 帧，输出 96×96×3。"""

    def test_build_and_param_count(self):
        from services.avatar.models_wav2lip import Wav2Lip
        net = Wav2Lip()
        n = sum(p.numel() for p in net.parameters())
        # 官方 Wav2Lip 生成器约 2.5e7 量级；给一个宽松区间防止结构写歪
        assert 1.0e7 < n < 8.0e7, f"参数量 {n} 不在合理区间，结构可能写错了"

    def test_forward_shape(self):
        """(B,1,80,16) mel + (B,6,96,96) 脸 → (B,3,96,96)。"""
        from services.avatar.models_wav2lip import Wav2Lip
        net = Wav2Lip().eval()
        mel = _torch.randn(1, 1, 80, 16)
        face = _torch.randn(1, 6, 96, 96)
        with _torch.inference_mode():
            out = net(mel, face)
        assert out.shape == (1, 3, 96, 96), f"输出形状 {tuple(out.shape)} 不对"
        # output_block 结尾是 Sigmoid
        assert float(out.min()) >= 0.0 and float(out.max()) <= 1.0

    def test_input_must_be_six_channels(self):
        """3 通道必然报错——以前 wav2lip.py 就是只送 3 通道，模型输出是错的。"""
        from services.avatar.models_wav2lip import Wav2Lip
        net = Wav2Lip().eval()
        mel = _torch.randn(1, 1, 80, 16)
        face3 = _torch.randn(1, 3, 96, 96)
        with _torch.inference_mode():
            with pytest.raises((RuntimeError, ValueError)):
                net(mel, face3)


@needs_torch
class TestWav2LipInferBuildsSixChannels:
    """infer() 必须把 3 通道 ROI 拼成 6 通道（masked + original）。"""

    def test_six_channel_construction(self):
        """用假网络替换，只验证 infer 的输入构造逻辑。"""
        eng = Wav2LipEngine("", device="cpu")

        captured = {}

        class _FakeNet:
            def __call__(self, mel_t, img_t):
                captured["mel"] = tuple(mel_t.shape)
                captured["img"] = tuple(img_t.shape)
                return _torch.zeros(1, 3, 96, 96)

        eng.ready = True
        eng._torch = _torch
        eng.nets = _FakeNet()
        # 绕开 .half() / cuda：fake net 不吃这些
        eng.device = "cpu"

        roi = np.full((96, 96, 3), 128, dtype=np.uint8)
        out = eng.infer(np.zeros(16000, dtype=np.float32), 16000, mouth_roi=roi)

        assert captured["img"] == (1, 6, 96, 96), \
            f"送入网络的通道数是 {captured['img'][1]}，必须是 6（masked+original）"
        assert captured["mel"] == (1, 1, 80, 16)
        assert out is not None and out.shape == (96, 96, 3)


# ---------------------------------------------------------------- 配置层拦截
class TestMusetalkIsRejectedAtConfigLevel:
    """配了未实现的引擎应该在配置校验阶段就失败，而不是让画面假装工作。"""

    def test_musetalk_config_rejected(self, tmp_path):
        import yaml
        from libs.config import load_config

        raw = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / "configs" / "default.yaml")
            .read_text(encoding="utf-8"))
        raw["avatar"]["engine"] = "musetalk"
        p = tmp_path / "musetalk.yaml"
        p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

        with pytest.raises(ValueError, match="未实现"):
            load_config(str(p))

    def test_wav2lip_config_still_ok(self):
        from libs.config import load_config
        cfg = load_config("configs/default.yaml")
        assert cfg.avatar.engine == "wav2lip"
