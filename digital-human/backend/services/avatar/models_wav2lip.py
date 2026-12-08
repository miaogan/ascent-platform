"""Wav2Lip 网络定义。

来源
----
结构对应 Rudrabha/Wav2Lip 官方 ``models/wav2lip.py``（代码 MIT）。
原仓库没有发 PyPI 包，只有源码 + 权重，所以这里把网络定义内置进来，
避免运行时 `from services.avatar.models_wav2lip import Wav2Lip` 直接 ImportError
（在补这个文件之前，AVATAR 的默认引擎 wav2lip 是**永远降级为静态人像**的，
而且日志里看不出来）。

⚠ 改动本文件前必读
------------------
通道数**必须与官方权重逐张量对齐**。2026-11-16 真机验证时发现，decoder 曾被
写成一串"自己反推出来、前向能跑通"的通道（320→192、224→128、output 144），
与官方 wav2lip.pth 完全对不上：

    size mismatch for face_decoder_blocks.5.0.conv_block.0.weight:
        checkpoint [320, 128, 3, 3] vs model [320, 192, 3, 3]

结果是这个引擎从加进来那天起就不可能出正确口型——但因为加载失败会被静默降级，
现象只是"嘴不动"，看起来像没装权重。

所以任何改动之后都要跑：

    .venv-ml/Scripts/python.exe scripts/check_gpu_env.py --load-weights

判据是「0 missing / 0 unexpected / 无 size mismatch」，不是"前向没报错"。

权重仍需自行获取：官方声明个人/研究/非商用，无公开直链。
放到 ``configs/default.yaml`` 的 ``avatar.model_path``（默认 models/avatar/wav2lip.pth）。

输入约定（与原版一致，容易踩错）
--------------------------------
``forward(audio_sequences, face_sequences)``：
  * ``audio_sequences``: ``(B, 1, 80, 16)`` —— 16 帧 mel，对应 200ms @16kHz
  * ``face_sequences`` : ``(B, 6, 96, 96)`` —— **6 通道**，不是 3 通道。
    前 3 通道是**遮住下半部**的脸，后 3 通道是原始脸。
    这个"下半部遮住"是 Wav2Lip 训练时的输入形式，
    推理时也必须照做，否则嘴部永远生成不对。
"""
from __future__ import annotations

import torch
from torch import nn
from torch.nn import functional as F  # noqa: F401 —— 与官方实现保持一致，便于后续扩展


class Conv2d(nn.Module):
    """官方实现的带 BN 卷积块（可选残差）。"""

    def __init__(self, cin, cout, kernel_size, stride, padding, residual=False,
                 *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.conv_block = nn.Sequential(
            nn.Conv2d(cin, cout, kernel_size, stride, padding),
            nn.BatchNorm2d(cout),
        )
        self.act = nn.ReLU()
        self.residual = residual

    def forward(self, x):
        out = self.conv_block(x)
        if self.residual:
            out += x
        return self.act(out)


class Conv2dTranspose(nn.Module):
    """官方实现的转置卷积块（解码器用）。"""

    def __init__(self, cin, cout, kernel_size, stride, padding, output_padding=0,
                 *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.conv_block = nn.Sequential(
            nn.ConvTranspose2d(cin, cout, kernel_size, stride, padding, output_padding),
            nn.BatchNorm2d(cout),
        )
        self.act = nn.ReLU()

    def forward(self, x):
        return self.act(self.conv_block(x))


class Wav2Lip(nn.Module):
    """Wav2Lip 生成器：音频 mel + 嘴部 ROI → 96×96 嘴部图。"""

    def __init__(self) -> None:
        super().__init__()

        # 输入 6 通道（masked + original），逐级下采样到 1×1
        self.face_encoder_blocks = nn.ModuleList([
            nn.Sequential(Conv2d(6, 16, kernel_size=7, stride=1, padding=3)),   # 96

            nn.Sequential(Conv2d(16, 32, kernel_size=3, stride=2, padding=1),   # 48
                          Conv2d(32, 32, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(32, 32, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2d(32, 64, kernel_size=3, stride=2, padding=1),   # 24
                          Conv2d(64, 64, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(64, 64, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(64, 64, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2d(64, 128, kernel_size=3, stride=2, padding=1),  # 12
                          Conv2d(128, 128, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(128, 128, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2d(128, 256, kernel_size=3, stride=2, padding=1),  # 6
                          Conv2d(256, 256, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(256, 256, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2d(256, 512, kernel_size=3, stride=2, padding=1),  # 3
                          Conv2d(512, 512, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2d(512, 512, kernel_size=3, stride=1, padding=0),  # 1
                          Conv2d(512, 512, kernel_size=1, stride=1, padding=0)),
        ])

        self.audio_encoder = nn.Sequential(
            Conv2d(1, 32, kernel_size=3, stride=1, padding=1),
            Conv2d(32, 32, kernel_size=3, stride=1, padding=1, residual=True),
            Conv2d(32, 32, kernel_size=3, stride=1, padding=1, residual=True),

            Conv2d(32, 64, kernel_size=3, stride=(3, 1), padding=1),
            Conv2d(64, 64, kernel_size=3, stride=1, padding=1, residual=True),
            Conv2d(64, 64, kernel_size=3, stride=1, padding=1, residual=True),

            Conv2d(64, 128, kernel_size=3, stride=3, padding=1),
            Conv2d(128, 128, kernel_size=3, stride=1, padding=1, residual=True),
            Conv2d(128, 128, kernel_size=3, stride=1, padding=1, residual=True),

            Conv2d(128, 256, kernel_size=3, stride=(3, 2), padding=1),
            Conv2d(256, 256, kernel_size=3, stride=1, padding=1, residual=True),

            Conv2d(256, 512, kernel_size=3, stride=1, padding=0),
            Conv2d(512, 512, kernel_size=1, stride=1, padding=0),
        )

        # 解码器：每级上采样后与编码器对应层做 skip connect。
        #
        # ⚠ 这里的通道数**必须与官方权重逐张量对齐**，不能自行推导。
        # 2026-11-16 真机验证时发现：本文件曾按「skip 通道反推」写了一套
        # 320→192 / 224→128 / output 144 的自洽链路，前向能跑通、不报错，
        # 但与官方 wav2lip.pth 完全对不上——load_state_dict 抛
        # "size mismatch ... [320,128,3,3] vs [320,192,3,3]"，
        # 也就是说这个引擎从加进来那天起就不可能出正确口型。
        #
        # 官方真实链路（feats 依次被 pop，cat 之后作为下一级的输入通道）：
        #   编码器各块输出 = [16, 32, 64, 128, 256, 512, 512]
        #   dec0: 512(音频)          → 512  cat 512 → 1024  → dec1 的 Cin
        #   dec1: 1024               → 512  cat 512 → 1024  → dec2 的 Cin
        #   dec2: 1024               → 512  cat 256 →  768  → dec3 的 Cin
        #   dec3:  768               → 384  cat 128 →  512  → dec4 的 Cin
        #   dec4:  512               → 256  cat  64 →  320  → dec5 的 Cin
        #   dec5:  320               → 128  cat  32 →  160  → dec6 的 Cin
        #   dec6:  160               →  64  cat  16 →   80  → output_block
        # 判据不是"看起来合理"，而是 check_gpu_env.py --load-weights 必须
        # 报「0 missing / 0 unexpected」。
        self.face_decoder_blocks = nn.ModuleList([
            nn.Sequential(Conv2d(512, 512, kernel_size=1, stride=1, padding=0)),

            nn.Sequential(Conv2dTranspose(1024, 512, kernel_size=3, stride=1, padding=0),
                          Conv2d(512, 512, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2dTranspose(1024, 512, kernel_size=3, stride=2,
                                          padding=1, output_padding=1),
                          Conv2d(512, 512, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(512, 512, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2dTranspose(768, 384, kernel_size=3, stride=2,
                                          padding=1, output_padding=1),
                          Conv2d(384, 384, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(384, 384, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2dTranspose(512, 256, kernel_size=3, stride=2,
                                          padding=1, output_padding=1),
                          Conv2d(256, 256, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(256, 256, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2dTranspose(320, 128, kernel_size=3, stride=2,
                                          padding=1, output_padding=1),
                          Conv2d(128, 128, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(128, 128, kernel_size=3, stride=1, padding=1, residual=True)),

            nn.Sequential(Conv2dTranspose(160, 64, kernel_size=3, stride=2,
                                          padding=1, output_padding=1),
                          Conv2d(64, 64, kernel_size=3, stride=1, padding=1, residual=True),
                          Conv2d(64, 64, kernel_size=3, stride=1, padding=1, residual=True)),
        ])

        # 64（解码最后一层）+ 16（编码器第一层 skip）= 80
        self.output_block = nn.Sequential(
            Conv2d(80, 32, kernel_size=3, stride=1, padding=1),
            nn.Conv2d(32, 3, kernel_size=1, stride=1, padding=0),
            nn.Sigmoid(),
        )

    def forward(self, audio_sequences, face_sequences):
        # 4 维形态：(B, 1, 80, 16) + (B, 6, 96, 96) —— 本项目 infer() 走这条
        # 5 维形态：(B, T, 1, 80, 16) + (B, 6, T, 96, 96) —— 官方训练/批量推理形态
        #
        # 原来这里写了个 a // (x // (a // a)) 的表达式来算 split 的份数，
        # 数学上退化成 1，5 维输入会切错。改用官方的 B 变量：
        # 展平后 total = B*T，按 B 切正好得到 T 份，再 stack 回 dim=2。
        B = audio_sequences.size(0)
        input_dim_size = len(face_sequences.size())
        if input_dim_size > 4:
            audio_sequences = torch.cat(
                [audio_sequences[:, i] for i in range(audio_sequences.size(1))], dim=0)
            face_sequences = torch.cat(
                [face_sequences[:, :, i] for i in range(face_sequences.size(2))], dim=0)

        # 音频编码到 (B, 512, 1, 1)，作为解码器起点
        x = self.audio_encoder(audio_sequences)

        feats = []
        fx = face_sequences
        for f in self.face_encoder_blocks:
            fx = f(fx)
            feats.append(fx)

        for f in self.face_decoder_blocks:
            x = f(x)
            x = torch.cat((x, feats[-1]), dim=1)
            feats.pop()

        x = self.output_block(x)

        if input_dim_size > 4:
            x = torch.split(x, B, dim=0)
            outputs = torch.stack(x, dim=2)
        else:
            outputs = x
        return outputs
