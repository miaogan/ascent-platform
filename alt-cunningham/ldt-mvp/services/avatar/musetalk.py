"""MuseTalk 驱动引擎（可选，质量更高于 Wav2Lip）。

**当前状态：未实现。** 见下面的"为什么 ready 永远是 False"。

为什么 ready 永远是 False
--------------------------
在此之前，这个类的 ``infer()`` **无条件返回 None**：

    if not self.ready or mouth_roi is None:
        return None
    # 注释说"由调用方通过 features 注入"
    return None          ← 就算模型加载成功，也永远不推理

也就是说：把 ``avatar.engine`` 配成 ``musetalk`` 之后，数字人会**静默变成一张
不动的照片**——`ready=True`，日志里没有任何异常，只有画面不动。
这是个比"报错"糟糕得多的失败模式。

MuseTalk 不是"接个权重就能跑"，它和 Wav2Lip 有三处结构性差异：
  1. 需要 **whisper 音频特征**，不是 mel；
  2. 不是把嘴部 ROI 贴回，而是 **latent blending**（VAE latent + UNet 去噪）；
  3. 内部固定 **25fps**，与本项目 30fps 的 PTS 体系要做帧率对齐。

在把这三点做完之前，``ready`` 一律 False —— 宁可让人看到"没实现"，
也不能让画面假装在工作。这正是项目"诚实优先"原则的同一条：
驱动层不能自称做了它没做的事（对照 `libs/lipsync.py` 的 source 三态）。

显存提示（即使将来实现了也要注意）
----------------------------------
MuseTalk 峰值约 4.0GB。本机实测显存 **8GB**，加上 CosyVoice(2.4) + Whisper int8(1.0)
就已经 7.4GB，留不下 4GB。**8GB 卡上不要走 MuseTalk，用 Wav2Lip。**
"""
from __future__ import annotations

import numpy as np


class MuseTalkEngine:
    """MuseTalk 引擎占位。``ready`` 恒为 False，``infer`` 恒返回 None。

    与 Wav2LipEngine 同签名，便于 supervisor 无感替换——区别是它**会说实话**：
    ``hint`` 里写明为什么不可用，调用方（services/avatar/main.py）据此打警告。
    """

    # 显式常量：让"是否实现"可以被断言，而不是靠读代码猜
    IMPLEMENTED = False

    def __init__(self, model_dir: str, device: str = "cuda") -> None:
        self.ready = False
        self.device = device
        self.hint = (
            "MuseTalk 尚未实现：infer() 需要 whisper 音频特征 + VAE latent blending + "
            "25fps→30fps 帧率对齐，三处都还没接。画面会保持静态底图。"
            "8GB 显存也不建议走这条路线（峰值约 4.0GB）。请改用 avatar.engine: wav2lip。"
        )
        # 仍然尝试探测依赖，方便将来真正实现时直接接续
        self.deps_installed = False
        try:
            import musetalk.utils.utils  # type: ignore # noqa: F401
            self.deps_installed = True
        except Exception:                                # noqa: BLE001
            self.hint += "（另：musetalk 依赖包未安装）"

    def infer(self, audio_block: np.ndarray, sample_rate: int,
              mouth_roi: np.ndarray | None = None,
              face_img: np.ndarray | None = None) -> np.ndarray | None:
        """返回 None = 本帧不更新，调用方保持底图。

        签名必须与 ``Wav2LipEngine.infer`` 完全一致（``--``含 ``face_img``）：上层
        按名字无感替换引擎，多一个参数就换不动（``test_ipc_queue`` 有断言）。
        ``face_img`` 将来实现 MuseTalk 时正好要用——它吃的是整脸 latent。

        这里宁可返回 None 也不伪造：返回一张和输入一样的图，会让上层以为
        "模型跑通了"，比不动更危险。
        """
        return None
