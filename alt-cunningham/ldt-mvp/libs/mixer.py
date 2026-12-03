"""DUET 混音：把"你唱的"与"分身唱的"两路音频叠加成一路。

场景
----
DUET 模式下同时跑两条音频链：
    MIRROR   麦克风 → RVC 变声 → converted_audio
    SINGING  歌词+旋律 → SVC/SVS → singing_audio
sync 服务需要在出口把两路按同一时间轴叠加成一路，再送扬声器。

三件事
------
1. **对齐**：两路块长可能不等（不同块大小、不同引擎），按"以长者为准、短者零填充"
   对齐。真实的逐块漂移由 sync 的主时钟负责收敛，这里只做块内对齐。
2. **增益**：分轨增益用 dB 表达（``duet_mix_db``），符合音频工程习惯，
   也便于直播时"把分身压低一点别盖过人声"。
3. **削波保护**：叠加很容易过 0dBFS（两路都是接近满幅的人声）。提供两级保护——
   硬削波（``clip``）与峰值限制器（``limiter``，整块等比缩放到 ceiling 以下）。

零依赖
------
只用 numpy。混音是纯数学运算，不需要任何模型。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Mapping

import numpy as np

DEFAULT_CEILING = 0.98          # 留 0.02 余量，避免重采样/后级处理再次过冲


def db_to_gain(db: float) -> float:
    """分贝 → 线性增益。0dB=1.0，-6dB≈0.501，+6dB≈1.995。"""
    return float(10.0 ** (float(db) / 20.0))


def gain_to_db(gain: float) -> float:
    """线性增益 → 分贝（0 或负增益返回 -inf 安全值）。"""
    g = float(gain)
    if g <= 0.0:
        return -math.inf
    return 20.0 * math.log10(g)


@dataclass
class MixResult:
    """一次混音的结果与诊断，便于日志与调音。"""

    samples: np.ndarray
    peak_before: float = 0.0        # 限制器之前
    peak_after: float = 0.0         # 限制器/削波之后
    limited: bool = False           # 是否触发了限制器
    clipped: int = 0                # 硬削波命中的样本数
    sources: int = 0

    @property
    def gain_reduction_db(self) -> float:
        """限制器带来的衰减（dB，>=0）。0 表示没动。"""
        if self.peak_before <= 0 or self.peak_after <= 0:
            return 0.0
        return abs(gain_to_db(self.peak_after / self.peak_before))


class Mixer:
    """把多路 float32 音频按增益叠加，带削波保护。

    ``gains_db``：{轨名: dB}，缺省 0dB。名字对不上就按 0dB 处理（不崩）。
    ``limiter``：峰值超过 ceiling 时整块等比缩小；关掉则只做硬削波。
    """

    def __init__(self, *, gains_db: Mapping[str, float] | None = None,
                 ceiling: float = DEFAULT_CEILING, limiter: bool = True,
                 clip: bool = True) -> None:
        self.gains_db: dict[str, float] = dict(gains_db or {})
        self.ceiling = float(ceiling)
        self.limiter = bool(limiter)
        self.clip = bool(clip)

    # -- 主入口 ----------------------------------------------------------
    def mix(self, sources: Mapping[str, np.ndarray] | Iterable[tuple[str, np.ndarray]]
            ) -> MixResult:
        """叠加多路音频，返回 ``MixResult``。

        接受 dict 或 (name, array) 序列；空输入返回空结果。
        """
        items = list(sources.items()) if isinstance(sources, Mapping) else list(sources)
        items = [(name, np.asarray(arr, dtype="float32")) for name, arr in items
                 if arr is not None]
        items = [(name, arr) for name, arr in items if arr.size > 0]
        if not items:
            return MixResult(samples=np.zeros(0, dtype="float32"), sources=0)

        mixed = self._sum(items)
        peak_before = float(np.max(np.abs(mixed))) if mixed.size else 0.0

        limited = False
        if self.limiter and peak_before > self.ceiling > 0:
            mixed = mixed * (self.ceiling / peak_before)
            limited = True

        clipped = 0
        if self.clip:
            clipped = int(np.count_nonzero(np.abs(mixed) > 1.0))
            mixed = np.clip(mixed, -1.0, 1.0)

        mixed = mixed.astype("float32")
        return MixResult(
            samples=mixed,
            peak_before=round(peak_before, 6),
            peak_after=round(float(np.max(np.abs(mixed))) if mixed.size else 0.0, 6),
            limited=limited, clipped=clipped, sources=len(items),
        )

    def mix_samples(self, sources) -> np.ndarray:
        """只要样本、不要诊断时用这个。"""
        return self.mix(sources).samples

    # -- 便捷：两路 --------------------------------------------------------
    def mix_pair(self, a: np.ndarray, b: np.ndarray, *,
                 name_a: str = "mic", name_b: str = "avatar") -> MixResult:
        """两路混音的便捷入口（DUET 的典型用法：人声 + 分身）。"""
        return self.mix([(name_a, a), (name_b, b)])

    # -- 内部：对齐后求和 ------------------------------------------------
    def _sum(self, items: list[tuple[str, np.ndarray]]) -> np.ndarray:
        # 1) 形状归一：统一到 (n, channels) 或 (n,)
        arrays = [(name, self._as_2d(arr)) for name, arr in items]
        # 2) 对齐：以最长的帧数为准，短的零填充
        n_frames = max(arr.shape[0] for _, arr in arrays)
        channels = max(arr.shape[1] for _, arr in arrays)
        acc = np.zeros((n_frames, channels), dtype="float32")
        for name, arr in arrays:
            g = db_to_gain(self.gains_db.get(name, 0.0))
            # 通道数不一致时：单声道复制到多声道，多声道取均值
            if arr.shape[1] != channels:
                arr = self._fit_channels(arr, channels)
            acc[: arr.shape[0]] += arr * g
        # 单声道就返回 1-D（与 AudioPacket(channels=1) 的样本约定一致）
        return acc.ravel() if channels == 1 else acc

    @staticmethod
    def _as_2d(arr: np.ndarray) -> np.ndarray:
        a = np.asarray(arr, dtype="float32")
        if a.ndim == 1:
            return a.reshape(-1, 1)
        if a.ndim == 2:
            return a
        return a.reshape(a.shape[0], -1)

    @staticmethod
    def _fit_channels(arr: np.ndarray, channels: int) -> np.ndarray:
        if arr.shape[1] == channels:
            return arr
        if arr.shape[1] == 1:                       # 单声道 → 复制
            return np.repeat(arr, channels, axis=1)
        return np.repeat(arr.mean(axis=1, keepdims=True), channels, axis=1)


# ---------------------------------------------------------------- 工厂
def build_duet_mixer(*, avatar_gain_db: float = 0.0, mic_gain_db: float = 0.0,
                     ceiling: float = DEFAULT_CEILING) -> Mixer:
    """按 singing.duet_mix_db 构造 DUET 混音器：mic 满幅、分身按下调 dB。"""
    return Mixer(gains_db={"mic": mic_gain_db, "avatar": avatar_gain_db},
                 ceiling=ceiling, limiter=True, clip=True)
