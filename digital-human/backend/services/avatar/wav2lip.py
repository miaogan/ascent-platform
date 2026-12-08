"""Wav2Lip 驱动引擎（MVP 默认）。

输入：一张**整脸对齐图** + 一段音频块（任意采样率）
输出：整张人脸图 (H, W, 3) uint8，由调用方裁下半部羽化融合回底图

喂什么由模型决定，不由我们省事决定
----------------------------------
Wav2Lip 训练时输入是「整张 96×96 对齐人脸（下半部遮住）+ 原脸」共 6 通道，
输出也是**整张 96×96 人脸**。所以推理必须喂整脸 bbox，不是嘴部条带。

2026-11-21 才改对这一点。此前传的是 240×117 的嘴部 ROI（宽高比 2.05:1），
被 ``_face_input`` 硬拉成 96×96 正方形——等于给模型看了一张脸被横向压扁的怪物，
输出当然贴不回去：实测表现为「唇线几乎不动 + 嘴下出彩色斑块」。
当时的结论写成"动漫底图 + Wav2Lip 走不通，别再调参"，一半原因其实是喂错了东西。

相对原版的其余改动
------------------
1. **音频按帧对齐**：Wav2Lip 需要 16 帧 mel（对应 200ms），不足时 edge-pad，
   不做补零——补零会让静止段嘴唇持续抽动。
2. **无参时优雅降级**：返回 None，调用方保持底图，链路不崩。

显存：权重 ~400MB；fp32 推理峰值实测约 2.9GB(1280×720 底图 + 单帧 96×96)，
可与其他服务分时共存。官方常用 fp16 省显存，但**本机实测 fp16 会出 NaN**，
故默认 fp32，见 ``AvatarConfig.fp16`` 的注释。
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np


class Wav2LipEngine:
    def __init__(self, model_path: str, checkpoint: str = "", device: str = "cuda",
                 fp16: bool = False) -> None:
        self.device = device
        self.ready = False
        self.hint = ""            # 不可用时说清原因，调用方据此打警告
        self.fp16 = bool(fp16)
        self._warned_aspect = False
        self._load(model_path, checkpoint)

    # ------------------------------------------------------------------ load
    def _load(self, model_path: str, checkpoint: str) -> None:
        try:
            import torch
            from services.avatar.models_wav2lip import Wav2Lip
        except ImportError as e:
            # 缺少网络定义/官方权重时降级，不阻塞 AVATAR 链路其余部分
            self.hint = (f"Wav2Lip 不可用（{e}）：渲染降级为静态人像。"
                         f"需要 torch + services/avatar/models_wav2lip.py。")
            return
        try:
            path = checkpoint or model_path
            if not path or not Path(path).exists():
                self.hint = (f"Wav2Lip 权重不存在: {path or '(未配置)'}。"
                             f"官方声明个人/研究/非商用、无公开直链，需自行获取后放入。"
                             f"渲染降级为静态人像。")
                return
        except Exception:                                  # noqa: BLE001
            pass

        self._torch = torch
        try:
            self.nets = Wav2Lip().to(self.device).eval()
            state = torch.load(checkpoint or model_path, map_location=self.device)
            state = state.get("state_dict", state)
            state = {k.removeprefix("module."): v for k, v in state.items()}
            self.nets.load_state_dict(state)
        except Exception as e:                             # noqa: BLE001
            self.hint = (f"Wav2Lip 权重加载失败（{e}）：渲染降级为静态人像。"
                         f"常见原因是权重与网络结构不匹配（需官方 Wav2Lip 权重）。")
            return
        for p in self.nets.parameters():
            p.requires_grad = False
        if self.fp16:
            self.nets = self.nets.half()      # fp16，显存减半
        torch.backends.cudnn.benchmark = True
        self.ready = True

    # ------------------------------------------------------------------ infer
    def infer(self, audio_block: np.ndarray, sample_rate: int,
              mouth_roi: np.ndarray | None = None,
              face_img: np.ndarray | None = None) -> np.ndarray | None:
        """返回生成的人脸图；None 表示本帧不更新（调用方保持底图）。

        **必须喂整张对齐人脸**（``face_img``），不是嘴部 ROI。

        ``mouth_roi`` 仅为向后兼容保留：合成底图检不出人脸、拿不到整脸框时
        才会退回它。这条路几何上就是错的（宽扁条带压成正方形），
        只在"能动总比不动好"的意义上存在，不要拿它评估画质。
        """
        if not self.ready:
            return None
        src = face_img if face_img is not None else mouth_roi
        if src is None:
            return None
        h, w = src.shape[:2]
        # 整脸框应接近正方形。宽高比明显偏扁说明喂进了嘴部 ROI，
        # 模型看到的是被横向压扁的脸 —— 能跑，但输出是垃圾。只警告一次，不刷屏。
        if not self._warned_aspect and w > h * 1.35 and face_img is None:
            self._warned_aspect = True
            logging.getLogger("avatar.wav2lip").warning(
                "Wav2Lip 收到 %dx%d 的宽扁区域（宽高比 %.2f），不是整脸框。"
                "模型按 96×96 正方形整脸训练，这样喂会畸变；"
                "请在底图上用 InsightFace 检出整脸框后走 face_img 参数。",
                w, h, w / max(1, h))

        mel = self._mel(audio_block, sample_rate)
        if mel is None:
            return None

        img_arr = self._face_input(src)
        torch = self._torch
        dtype = torch.float16 if self.fp16 else torch.float32
        img_t = torch.from_numpy(img_arr).unsqueeze(0).to(self.device, dtype)
        mel_t = torch.from_numpy(mel).unsqueeze(0).to(self.device, dtype)

        with torch.inference_mode():
            out = self.nets(mel_t, img_t)

        # fp16 在部分卡/驱动/torch 版本组合下会让 decoder 溢出成 NaN。
        # 它**不报错**，只是整块 ROI 变成垃圾值（实测 96×96×3 里 12687 个 NaN，
        # 表现为嘴部区域糊成一团、且每帧都一样）。这里主动检测并永久回退 fp32
        # 重算这一帧，而不是让调用方去猜"嘴为什么是花的"。
        if self.fp16 and torch.isnan(out).any():
            self._fallback_fp32()
            with torch.inference_mode():
                out = self.nets(mel_t.float(), img_t.float())

        # 输出 [0,1]，转回 uint8 RGB→BGR
        arr = out.squeeze(0).clamp(0, 1).float().cpu().numpy()
        arr = (arr.transpose(1, 2, 0) * 255.0).astype("uint8")
        return arr[:, :, ::-1]

    @staticmethod
    def _face_input(face_bgr: np.ndarray) -> np.ndarray:
        """整脸裁剪 → Wav2Lip 的 6 通道输入，返回 (6, 96, 96) float32，值域 [0, 1]。

        传进来的必须是**整张对齐人脸**（理想是正方形 bbox）。这里只负责
        resize 到 96×96 并拼通道，不做构图判断——所以上游裁错了它也不知道，
        只会忠实地把畸变放大（见本模块顶部那段 2026-11-21 的记录）。

        前 3 通道是**遮住下半部**的 RGB（让模型"看着上半张脸去补嘴"），
        后 3 通道是原始 RGB。这个"遮下半部"是训练时的输入形式，推理也必须照做。

        抽成独立静态方法是为了能被测试直接断言。这里的两点历史上各错过一次，
        而且**都不会报错**：
          * 值域：曾写成 ``/127.5 - 1.0``（[-1,1]，GAN 的常见写法），
            Wav2Lip 训练用 [0,1]（output_block 末尾是 Sigmoid），
            结果是整片蓝色噪声，通道均值 [0.431, 0.499, 0.877]，与底图相关性 -0.08；
            改成 [0,1] 后是 [0.954, 0.889, 0.853]（肤色），相关性 +0.69。
          * 通道数：曾只送 3 通道，模型照样能跑，只是嘴永远生成不对。
        """
        import cv2

        face = cv2.resize(face_bgr, (96, 96), interpolation=cv2.INTER_AREA)
        face = face[:, :, ::-1].astype("float32")             # BGR→RGB
        masked = face.copy()
        masked[96 // 2:, :] = 0.0                             # 遮住下半部
        img = np.concatenate([masked, face], axis=2) / 255.0  # (96, 96, 6), [0,1]
        return img.transpose(2, 0, 1)

    def _fallback_fp32(self) -> None:
        """fp16 出 NaN 时永久切回 fp32（只切一次，后续帧不再逐帧探测）。"""
        import logging

        self.fp16 = False
        self.nets = self.nets.float()
        msg = ("Wav2Lip fp16 推理输出含 NaN，已自动回退 fp32（稍慢但结果正确）。"
               "实测 RTX 4070 Laptop + torch 2.6 会触发；如需固定行为请把 "
               "avatar.fp16 设为 false。")
        self.hint = msg
        logging.getLogger("avatar.wav2lip").warning(msg)

    # ------------------------------------------------------------------ mel
    # 与官方 audio.py 保持一致的常量。改任何一个都必须同步重算，否则
    # 特征分布一偏，输出立刻变成噪声（见下面 _mel 的注释）。
    _SR = 16000
    _N_FFT = 800
    _HOP = 200
    _WIN = 800
    _N_MELS = 80
    _FMIN = 55
    _FMAX = 7600
    _PREEMPH = 0.97
    _MIN_LEVEL_DB = -100
    _REF_LEVEL_DB = 20
    # hparams.py: symmetric_mels=True, max_abs_value=4.0, allow_clipping_in_normalization=True
    # 即值域是 [-4, 4]，**不是** [0, 1]。写错会让模型几乎不响应音频（见 _mel 注释）。
    _MEL_MAX_ABS = 4.0

    def _mel(self, audio: np.ndarray, sr: int) -> np.ndarray | None:
        """80 维 mel，**严格照官方 audio.py + hparams.py 的流程**。

        官方（hp.preemphasize=True, hp.signal_normalization=True）：
            preemphasis(0.97)
            → STFT(n_fft=800, hop=200, win=800, hann, center=True)
            → |·| → mel 矩阵(fmin=55, fmax=7600, n_mels=80)
            → 20log10(max(1e-5, S))            # _amp_to_db
            → 减 ref_level_db(20)              # melspectrogram
            → clip(8*((S-min_level_db)/-min_level_db) - 4, -4, 4)   # _normalize，symmetric

        历史和这里两次都栽在"归一化"上，两次都是**不报错、耗时正常、但音频形同虚设**：
          1. 最初只做 log(max(mel,1e-8))，没有 preemphasis、没有 dB 归一化；
          2. 之后补成 clip 到 [0, 1]，但官方是 symmetric 的 [-4, 4]——
             负值全被截成 0、正值压缩 100 倍，于是 mel 几乎不随音频变化，
             实测 audio_embedding 在"静音"与"语音"下的差异仅 1.8%。
        判断依据不是"值域看着合理"，而是：静音输入应得全 0 的 mel，
        正常语音应落在 [-4, 4] 且 mean 明显为负。
        """
        import librosa
        from scipy.signal import lfilter

        audio = np.asarray(audio, dtype="float32").reshape(-1)
        if sr != self._SR:
            audio = librosa.resample(audio, orig_sr=sr, target_sr=self._SR)
        if len(audio) < 400:                     # 短于 25ms 直接跳过
            return None

        audio = lfilter([1.0, -self._PREEMPH], [1.0], audio).astype("float32")
        D = np.abs(librosa.stft(y=audio, n_fft=self._N_FFT,
                                hop_length=self._HOP, win_length=self._WIN))
        basis = librosa.filters.mel(sr=self._SR, n_fft=self._N_FFT,
                                    n_mels=self._N_MELS, fmin=self._FMIN, fmax=self._FMAX)
        S = basis.dot(D)
        S = 20.0 * np.log10(np.maximum(1e-5, S)) - self._REF_LEVEL_DB
        # symmetric 归一化：[(S-min)/-min * 2*max_abs] - max_abs
        S = (2.0 * self._MEL_MAX_ABS) * ((S - self._MIN_LEVEL_DB) / -self._MIN_LEVEL_DB) \
            - self._MEL_MAX_ABS
        S = np.clip(S, -self._MEL_MAX_ABS, self._MEL_MAX_ABS)

        if S.shape[1] < 16:
            # edge-pad 而不是 zero-pad：静音段不会抽动
            S = np.pad(S, ((0, 0), (0, 16 - S.shape[1])), mode="edge")
        # 返回 (1, 80, 16)：只加 channel 维，batch 维由 infer() 的 unsqueeze(0) 补。
        # 以前这里写了 [None, None]，infer 又 unsqueeze 一次 → (1,1,1,80,16)，
        # audio_encoder 的 Conv2d(1,32) 会直接报维度错误（或不报错地算错）。
        return S[:, -16:].astype("float32")[None]
