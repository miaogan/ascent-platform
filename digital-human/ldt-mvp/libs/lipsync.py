"""口型驱动层：把音频（或文本）变成"张嘴 / 眨眼 / 表情"这类驱动量。

定位
----
虚拟主播那套（Live2D / VRM）**从不逐帧生成画面**——它们只吃"驱动量"：
一个 0~1 的开口度 + 几个表情权重，形象渲染交给前端。本层负责产生这些驱动量，
这样后端不必跑 Wav2Lip 那样的逐帧模型，显存和带宽都省掉。

三个数据源
----------
1. **真实音频**（``DriveTracker``）：对 TTS / 歌声的 PCM 算 RMS 包络 → 平滑 → 开口度。
   关键是**张嘴快、闭嘴慢**（attack / release 不对称）——这是口型像人说话而非机械抖动的核心。
2. **合成兜底**（``SyntheticDrive``）：没有 TTS 引擎时，按文本长度与音节节奏生成一条包络，
   让前端能看到"在说话"。帧里 ``source="synthetic"`` 明确标注，**不可当作真实口型数据**。
3. **静默**（``source="idle"``）：既没音频、也没合成任务时嘴巴闭上。

viseme 预留（先 RMS，后升级——接口不返工）
----------------------------------------
``DriveTracker.viseme_fn`` 是钩子，默认 ``None``（只出开口度）。
签名 ``viseme_fn(text: str, ts_ms: int) -> Mapping[str, float]``：
第二个参数是帧时间戳，viseme 播放器要靠它知道"播到哪儿了"——
不传时间的话，钩子只能返回当前状态的切片，接口迟早要返工，所以一开始就带上。
接上 ``libs/viseme.VisemeAnimator`` 后，``DriveFrame.visemes``
就会带上五元组——**前端与 WebSocket 协议都不用改**。

与其它模块的关系
----------------
    expression.plan_speech(...)  → 情绪/韵律（说什么、什么语气）
    libs.lipsync                 → 驱动量（嘴张多大、什么时候眨）
    前端 three-vrm               → 用驱动量渲染形象（怎么动）

零依赖
------
只依赖 numpy。
"""
from __future__ import annotations

import math
import random
import zlib
from dataclasses import dataclass, field
from typing import Callable, Mapping

import numpy as np

DEFAULT_RATE_HZ = 50           # 驱动帧率：人眼对这个量级已足够跟手
DEFAULT_SAMPLE_RATE = 48000

VISEME_KEYS = ("aa", "ih", "ou", "ee", "oh")   # VRM 规范的五个口型预设

_PUNCT = "，。！？；：、,.!?;:…— \n\t\r"


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def rms(pcm: np.ndarray) -> float:
    """一段波形的均方根。空数组返回 0（不抛异常）。"""
    x = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x))))


# ---------------------------------------------------------------- 驱动帧
@dataclass(frozen=True)
class DriveFrame:
    """一帧驱动量。前端拿到它就能摆口型、眨眼、切表情。

    ``mouth``   开口度 0~1（0 = 闭嘴）。
    ``blink``   眨眼 0~1（1 = 完全闭合；前端可线性映射）。
    ``energy``  响度 0~1，未经平滑的包络——前端可用它做节奏感强的表情强调。
    ``expr``    情绪标签（沿用 perception.EMOTION_LABELS），前端映射到表情预设。
    ``visemes`` 五元组口型权重；RMS 阶段为空 dict（见模块 docstring 的"viseme 预留"）。
    ``source``  ``audio`` / ``synthetic`` / ``idle`` —— 前端必须显示出来，别以假乱真。
    ``ts_ms``   帧时间戳（毫秒）。
    """

    mouth: float = 0.0
    blink: float = 0.0
    energy: float = 0.0
    expr: str = "neutral"
    visemes: Mapping[str, float] = field(default_factory=dict)
    source: str = "idle"
    ts_ms: int = 0
    # Stable correlation ID for one media request. Empty keeps the legacy
    # wire shape unchanged for microphone and synthetic frames.
    request_id: str = ""
    # 2D 虚拟主播参数（libs/vtuber2d.py 的 Avatar2DFrame.to_dict()）。
    # **附加字段**：3D 前端（vrm.html）不读它，2D 前端（vtuber2d.html）读它。
    # 两条路共用同一条 WS、同一帧率，切换渲染器不用重连。
    a2d: Mapping[str, float] | None = None

    def to_dict(self) -> dict:
        """转成 JSON 友好的 dict（值做 4 位量化，省带宽）。"""
        d = {
            "mouth": round(self.mouth, 4),
            "blink": round(self.blink, 4),
            "energy": round(self.energy, 4),
            "expr": self.expr,
            "source": self.source,
            "ts_ms": int(self.ts_ms),
        }
        if self.visemes:
            d["visemes"] = {k: round(float(v), 4) for k, v in self.visemes.items()}
        if self.a2d:
            d["a2d"] = dict(self.a2d)
        if self.request_id:
            d["request_id"] = self.request_id
        return d


# ---------------------------------------------------------------- 音频 → 开口度
class DriveTracker:
    """把 PCM 块喂进来，得到平滑过的开口度。

    ``gain``   放大倍数：TTS 输出通常峰值远低于 1，不放大嘴张不开。
    ``attack`` / ``release``：包络上升 / 下降的时间常数（秒）。不对称是关键。
    ``floor``  低于此值直接归零，避免底噪让嘴巴一直微张。
    """

    def __init__(
        self,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        rate_hz: int = DEFAULT_RATE_HZ,
        attack_ms: float = 25.0,
        release_ms: float = 180.0,
        gain: float = 3.0,
        floor: float = 0.02,
        viseme_fn: Callable[[str, int], Mapping[str, float]] | None = None,
    ) -> None:
        if sample_rate <= 0 or rate_hz <= 0:
            raise ValueError("sample_rate / rate_hz 必须为正")
        self.sample_rate = int(sample_rate)
        self.rate_hz = int(rate_hz)
        self.attack = max(1e-4, attack_ms / 1000.0)
        self.release = max(1e-4, release_ms / 1000.0)
        self.gain = float(gain)
        self.floor = float(floor)
        self.viseme_fn = viseme_fn
        self._env = 0.0
        self._energy = 0.0
        self._last_ts_ms: int | None = None

    # ---- 写入
    def push(self, pcm: np.ndarray, ts_ms: int | None = None) -> float:
        """喂一段 PCM（float32，单声道），返回更新后的开口度。"""
        x = np.asarray(pcm, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return self._env
        raw = _clamp(rms(x) * self.gain, 0.0, 1.0)
        dt = self._dt(x.size, ts_ms)
        # 一阶低通：上升用 attack、下降用 release —— 张嘴快、闭嘴慢
        tau = self.attack if raw > self._env else self.release
        alpha = 1.0 - math.exp(-dt / tau)
        self._env += (raw - self._env) * alpha
        if self._env < self.floor:
            self._env = 0.0
        self._energy = raw
        if ts_ms is not None:
            self._last_ts_ms = int(ts_ms)
        return self._env

    def _dt(self, n_samples: int, ts_ms: int | None) -> float:
        if ts_ms is not None and self._last_ts_ms is not None:
            d = (int(ts_ms) - self._last_ts_ms) / 1000.0
            if d > 0:
                return min(d, 1.0)          # 时间戳跳变时夹一下，别让包络一步到位
        return max(n_samples / self.sample_rate, 1e-4)

    # ---- 读出
    def reset(self) -> None:
        self._env = 0.0
        self._energy = 0.0
        self._last_ts_ms = None

    def frame(self, ts_ms: int, *, expr: str = "neutral", blink: float = 0.0,
              text: str = "") -> DriveFrame:
        """取当前帧。**不修改内部状态**——没有新音频时按 release 曲线自然回落。"""
        env, energy, source = self._env, self._energy, "audio"
        if self._last_ts_ms is None:
            env, energy, source = 0.0, 0.0, "idle"
        else:
            gap_s = max(0.0, (int(ts_ms) - self._last_ts_ms) / 1000.0)
            if gap_s > 1.0 / self.rate_hz:      # 超过一帧没新音频 → 开始闭嘴
                decay = math.exp(-gap_s / self.release)
                env *= decay
                energy *= decay
            if gap_s > 4.0 * self.release:      # 太久没音频 → 判为静默
                env, energy, source = 0.0, 0.0, "idle"
        visemes: Mapping[str, float] = {}
        if self.viseme_fn is not None and env > 0.0:
            try:
                visemes = dict(self.viseme_fn(text, int(ts_ms)) or {})
            except TypeError:
                # 兼容老签名 viseme_fn(text)——旧调用方只吃文本。
                # 新代码一律用双参数版，否则拿不到帧时间戳，viseme 无法对轴。
                try:
                    visemes = dict(self.viseme_fn(text) or {})      # type: ignore[call-arg]
                except Exception:                               # noqa: BLE001
                    visemes = {}
            except Exception:                                   # noqa: BLE001 —— 钩子出错不能拖垮口型
                visemes = {}
        return DriveFrame(mouth=round(env, 4), blink=round(blink, 4),
                          energy=round(energy, 4), expr=expr, visemes=visemes,
                          source=source, ts_ms=int(ts_ms))


# ---------------------------------------------------------------- 文本 → 合成包络
class SyntheticDrive:
    """无 TTS 引擎时的**可见兜底**：按文本长度与音节节奏生成一条包络。

    为什么要有它：本项目的原则是"没有模型也要能跑通闭环"。没有它，前端连
    "在说话"都看不到。但它**不是真实口型数据**——每帧 ``source="synthetic"``，
    前端会显示"合成（无 TTS 引擎）"，别拿它当教程或评测依据。

    包络形状：每个音节一个 `sin` 脉冲（张嘴→闭嘴），幅度按文本 hash 取伪随机，
    遇到标点留一个短停顿。这样看起来像说话，而不是正弦波抖动。
    """

    def __init__(self, *, rate_hz: int = DEFAULT_RATE_HZ, chars_per_sec: float = 4.5,
                 min_gap_ms: int = 40) -> None:
        if rate_hz <= 0 or chars_per_sec <= 0:
            raise ValueError("rate_hz / chars_per_sec 必须为正")
        self.rate_hz = int(rate_hz)
        self.chars_per_sec = float(chars_per_sec)
        self.min_gap_ms = int(min_gap_ms)
        self._env = np.zeros(0, dtype=np.float32)
        self._start_ms: int | None = None
        self._expr = "neutral"
        self._text = ""
        self.step_ms = 1000.0 / self.rate_hz

    # ---- 任务
    def start(self, text: str, ts_ms: int, *, expr: str = "neutral") -> int:
        """开始"说"这段文本，返回预计时长（毫秒）。空文本等价于立即结束。"""
        self._text = text or ""
        self._expr = expr
        self._start_ms = int(ts_ms)
        self._env = self._build(self._text)
        return int(len(self._env) * self.step_ms)

    def stop(self) -> None:
        self._env = np.zeros(0, dtype=np.float32)
        self._start_ms = None

    @property
    def active(self) -> bool:
        return self._start_ms is not None and self._env.size > 0

    def duration_ms(self) -> int:
        return int(len(self._env) * self.step_ms)

    # ---- 读出
    def frame(self, ts_ms: int, *, blink: float = 0.0) -> DriveFrame:
        if not self.active:
            return DriveFrame(blink=blink, expr="neutral", source="idle", ts_ms=int(ts_ms))
        elapsed = int(ts_ms) - int(self._start_ms or 0)
        idx = int(elapsed / self.step_ms)
        if elapsed < 0 or idx >= self._env.size:
            self.stop()
            return DriveFrame(blink=blink, expr="neutral", source="idle", ts_ms=int(ts_ms))
        mouth = float(self._env[idx])
        return DriveFrame(mouth=round(mouth, 4), blink=round(blink, 4),
                          energy=round(mouth, 4), expr=self._expr,
                          source="synthetic", ts_ms=int(ts_ms))

    # ---- 包络生成
    def _build(self, text: str) -> np.ndarray:
        if not text:
            return np.zeros(0, dtype=np.float32)
        step = self.step_ms
        total_ms = len(text) / self.chars_per_sec * 1000.0
        n = max(1, int(total_ms / step))
        # 用 crc32 而不是 hash()：hash() 受 PYTHONHASHSEED 影响，跨进程不可复现
        rng = random.Random(zlib.crc32(text.encode("utf-8")))
        env = np.zeros(n, dtype=np.float32)
        for i in range(n):
            t = i * step / 1000.0
            pos = t * self.chars_per_sec
            syl = int(pos)
            if syl >= len(text):
                break
            ch = text[syl]
            if ch in _PUNCT:                          # 标点 → 停顿
                continue
            phase = pos - syl                         # 该音节内部相位 0~1
            if phase > 0.85:                          # 音节之间留缝
                continue
            amp = 0.32 + 0.55 * rng.random()
            env[i] = amp * math.sin(math.pi * phase / 0.85) ** 0.7
        # 首尾做 40ms 淡入淡出，避免"啪"地张嘴
        ramp = max(1, int(self.min_gap_ms / step))
        if env.size > 2 * ramp:
            env[:ramp] *= np.linspace(0.0, 1.0, ramp, dtype=np.float32)
            env[-ramp:] *= np.linspace(1.0, 0.0, ramp, dtype=np.float32)
        return env


# ---------------------------------------------------------------- 眨眼
class Blinker:
    """周期性眨眼。无状态计算 → 可测、可复现。

    单周期看起来会有点机械，但对"数字人不是死物"这个目标已经够用；
    真要自然就得上随机间隔 + 双周期叠加，那是后话。
    """

    def __init__(self, *, period_s: float = 4.2, duration_ms: int = 110,
                 seed: int | None = None) -> None:
        if period_s <= 0:
            raise ValueError("period_s 必须为正")
        self.period_ms = int(period_s * 1000)
        self.duration_ms = max(1, int(duration_ms))
        self.offset_ms = int(random.Random(seed).random() * self.period_ms)

    def value(self, ts_ms: int) -> float:
        """返回 0 或 1；眨眼窗口内为 1。"""
        phase = (int(ts_ms) + self.offset_ms) % self.period_ms
        return 1.0 if phase < self.duration_ms else 0.0
