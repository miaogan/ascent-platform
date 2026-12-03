# -*- coding: utf-8 -*-
"""Wav2Lip 数值契约测试（需要 GPU 推理环境）。

为什么单独一个文件
------------------
2026-11-16 的 GPU 真机验证一口气挖出三个真 bug，**全部是"能跑通、不报错、
耗时正常、但输出是垃圾"**那一类：

  1. 网络结构：decoder 通道自造成 320→192 / 224→128 / output 144，
     与官方权重（320→128 / 160→64 / 80）不一致 → load_state_dict 直接 size mismatch，
     而调用方只是静默降级成静态人像，看起来像"没装权重"。
  2. mel 归一化：官方 hparams 是 symmetric_mels=True / max_abs_value=4.0（值域 [-4,4]），
     代码 clip 到 [0,1] → 负值全截成 0，实测"静音"与"语音"的 audio_embedding
     只差 1.8%，模型几乎不响应音频。
  3. 图像归一化：写成 /127.5-1（[-1,1]），官方是 /255（[0,1]）→ 输出整片蓝色噪声。

这三条都不能靠"跑起来没报错"发现，所以在这里钉成断言。
它们需要 torch / cv2 / librosa 与真实权重：在系统 Python（无 torch）下自动跳过，
在 `.venv-ml` 里跑才真正生效。用 ``pytest.importorskip`` 而不是 pytest.mark.skipif，
是为了换一台没装 torch 的机器也不会因为 ImportError 崩掉收集阶段。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = ROOT / "models" / "avatar" / "wav2lip.pth"


def _engine_stub():
    """只测纯数值逻辑（_mel / _face_input），绕开需要权重和 CUDA 的 _load。"""
    from services.avatar.wav2lip import Wav2LipEngine

    return object.__new__(Wav2LipEngine)


# --------------------------------------------------------------------- 图像侧
class TestFaceInput:
    """`_face_input` 的契约：6 通道、值域 [0,1]、前 3 通道遮下半部。"""

    def test_shape_and_range(self):
        pytest.importorskip("cv2")
        from services.avatar.wav2lip import Wav2LipEngine

        # 用固定灰阶构造，便于判断每段的值
        face = np.full((56, 136, 3), 200, dtype=np.uint8)
        out = Wav2LipEngine._face_input(face)

        assert out.shape == (6, 96, 96), "必须是 6 通道 96×96（不是 3 通道）"
        assert out.min() >= 0.0 and out.max() <= 1.0, (
            "值域必须是 [0,1]。写成 [-1,1] 不会报错，但输出会是整片蓝色噪声")

    def test_lower_half_of_first_three_channels_is_zero(self):
        pytest.importorskip("cv2")
        from services.avatar.wav2lip import Wav2LipEngine

        face = np.full((56, 136, 3), 200, dtype=np.uint8)
        out = Wav2LipEngine._face_input(face)

        # 前 3 通道 = 遮住下半部的脸
        assert np.all(out[:3, 48:, :] == 0.0), "前 3 通道的下半部必须被遮成 0"
        assert np.all(out[:3, :48, :] > 0.5), "前 3 通道的上半部应保留原脸"
        # 后 3 通道 = 原脸，不应被遮
        assert np.all(out[3:, 48:, :] > 0.5), "后 3 通道必须是未遮挡的原脸"

    def test_rgb_order_not_bgr(self):
        pytest.importorskip("cv2")
        from services.avatar.wav2lip import Wav2LipEngine

        # BGR 里的纯蓝 (255,0,0) → RGB 应是 (0,0,255)
        face = np.zeros((56, 136, 3), dtype=np.uint8)
        face[:, :, 0] = 255
        out = Wav2LipEngine._face_input(face)
        # 通道排布是 [masked_R, masked_G, masked_B, R, G, B]，
        # 所以后 3 通道里下标 3=R（纯蓝时 R=0）、下标 5=B（纯蓝时 B=255）。
        assert out[3, 60, 60] < 0.1, "后 3 通道的第 1 个应是 R=0（纯蓝）"
        assert out[5, 60, 60] > 0.9, "后 3 通道的第 3 个应是 B=1.0（纯蓝）"


# --------------------------------------------------------------------- 音频侧
class TestMel:
    """`_mel` 的契约：官方 symmetric 归一化，值域 [-4, 4]。"""

    def test_silence_is_fully_at_floor(self):
        pytest.importorskip("librosa")
        eng = _engine_stub()
        mel = eng._mel(np.zeros(16000, dtype="float32"), 16000)
        assert mel is not None
        assert mel.shape == (1, 80, 16), "返回 (1, 80, 16)，batch 维由 infer 补"
        # 静音 → dB 触底 → symmetric 归一化的下限 -4
        assert np.allclose(mel, -4.0, atol=1e-5), (
            "静音 mel 应全为 -4（symmetric_mels 下限）；若为 0 说明误用了 [0,1] 归一化")

    def test_speech_stays_within_range_and_has_signal(self):
        pytest.importorskip("librosa")
        eng = _engine_stub()
        rng = np.random.default_rng(0)
        # 全程有声的宽带噪声。注意 _mel 只取最后 16 帧（= 最后 200ms），
        # 所以测试信号不能"后半段静音"，否则取到的全是 -4。
        noise = (rng.standard_normal(16000) * 0.2).astype("float32")
        mel = eng._mel(noise, 16000)

        assert mel.min() >= -4.0 - 1e-5 and mel.max() <= 4.0 + 1e-5, (
            f"mel 必须落在 [-4, 4]，实测 [{mel.min():.2f}, {mel.max():.2f}]")
        # 核心判据：有声输入必须**脱离下限**。全贴 -4 等价于"音频没送进去"，
        # 症状是模型几乎不响应音频（实测静音/语音的 audio_embedding 只差 1.8%）。
        above = float((mel > -3.99).mean())
        assert above > 0.5, (
            f"只有 {above:.0%} 的 mel 值高于下限 -4，音频信息基本被压没了")
        assert mel.std() > 0.3, f"mel 标准差仅 {mel.std():.2f}，几乎没有变化"

    def test_resamples_non_16k_input(self):
        pytest.importorskip("librosa")
        eng = _engine_stub()
        rng = np.random.default_rng(1)
        audio = (rng.standard_normal(48000) * 0.2).astype("float32")
        mel = eng._mel(audio, 48000)          # 48k 输入，内部重采样到 16k
        assert mel is not None and mel.shape == (1, 80, 16)


# --------------------------------------------------------------------- 网络结构
class TestNetworkMatchesWeights:
    """网络结构必须与官方权重逐张量对齐——这是本轮最贵的一个教训。"""

    def test_state_dict_loads_strictly(self):
        torch = pytest.importorskip("torch")
        if not WEIGHTS.exists():
            pytest.skip(f"权重不存在：{WEIGHTS}（按本地模型准备说明放置）")

        from services.avatar.models_wav2lip import Wav2Lip

        state = torch.load(str(WEIGHTS), map_location="cpu", weights_only=False)
        state = state.get("state_dict", state)
        state = {k.removeprefix("module."): v for k, v in state.items()}

        net = Wav2Lip()
        # strict=True：任何缺键/多键/尺寸不符都会抛 RuntimeError。
        # 用 strict=False 再断言 missing/unexpected 是抓不到 size mismatch 的
        # （尺寸不符会直接抛，但那样错误信息混在 except 里，容易被当成"权重坏了"）。
        net.load_state_dict(state, strict=True)
        assert len(state) > 300, f"权重张量数异常：{len(state)}"

    def test_output_block_expects_80_channels(self):
        """output_block 的输入通道是整条 decoder 链的终点，最能反映结构是否自洽。

        官方是 80（64 + 编码器第一层 skip 的 16）。曾错写成 144。
        """
        pytest.importorskip("torch")
        from services.avatar.models_wav2lip import Wav2Lip

        net = Wav2Lip()
        first = net.output_block[0].conv_block[0]
        assert first.in_channels == 80, (
            f"output_block 输入通道应为 80，实测 {first.in_channels}；"
            f"若改过 decoder 通道，请先跑 scripts/check_gpu_env.py --load-weights")
