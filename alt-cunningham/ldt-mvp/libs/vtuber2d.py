"""2D 虚拟主播参数层：驱动帧 → Live2D 风格的动画参数。

定位
----
3D 那条路（VRM）吃 ``mouth/blink/expr/visemes`` 就够了，因为模型本身带骨骼。
2D 这条路不行：一张立绘/一张画好的脸**没有骨骼**，所有生动感都要靠
这一层算出来再交给前端画。所以这里是 2D 方案的"演技"所在。

它做四件事，缺一件就会露出机器味：
  1. **情绪 → 表情预设**：``expression.py`` 的 8 类情绪映射到一组面部参数
     （眉眼角度、嘴角、腮红、瞳孔大小）。不是简单查表——见下面的过渡规则。
  2. **平滑过渡**：情绪切换不能硬切。用一阶低通追目标值，
     时间常数按参数类型分开（眼角/嘴角快，腮红/头歪慢）。
  3. **情绪滞留与衰减**：说了开心的事，脸上应该挂一会儿，
     而不是下一帧立刻板回去。``hold_ms`` 就是干这个的。
  4. **惯性动作**：呼吸（身体起伏）、视线漂移（眼球缓慢游走）、
     头部微晃。这些**与说话无关**，但"没有它们"正是纸片人的主要破绽。

与 lipsync / expression 的关系
-----------------------------
    perception.TextEmotionResult  → 情绪标签（听懂了什么）
    expression.prosody_for        → 声音的韵律（怎么说）
    libs.vtuber2d（本模块）       → 脸上的表情（看起来怎样）
    libs.viseme                   → 嘴形（嘴怎么动）

四个模块各管一段，互不重叠。本模块零依赖（只 numpy）。
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Mapping

import numpy as np

# 与 libs/expression.py 的 EMOTION_LABELS 对齐
EMOTION_LABELS = frozenset({
    "positive", "negative", "curious", "excited",
    "neutral", "tired", "hesitant", "angry",
})


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


# ---------------------------------------------------------------- 表情预设
# 每个情绪一组"满强度"参数。全部 0~1（情绪强度不足时按比例缩）。
# 参数命名对应 2D 绘制的可控量，前端照着摆即可：
#   brow_raise   眉毛抬升（惊讶/好奇）
#   brow_furrow  眉毛下压内收（生气/犹豫）
#   eye_open     眼睛张开度（累了就半闭）
#   eye_wide     瞪眼（惊讶）——与 eye_open 叠加使用
#   pupil        瞳孔放大（兴奋/好奇）
#   mouth_curve  嘴角上扬（笑）——负值=下垂
#   mouth_open   静态开口度（说话时被 viseme 覆盖）
#   blush        腮红
#   sweat        冷汗（尴尬/紧张）
#   head_tilt    头歪（可爱/困惑）
#   head_nod     点头（认同）
#   breath       呼吸幅度（兴奋时快、累了时慢由 rate 表达）
_NEUTRAL = dict(brow_raise=0.0, brow_furrow=0.0, eye_open=1.0, eye_wide=0.0,
                pupil=0.5, mouth_curve=0.15, mouth_open=0.0, blush=0.0,
                sweat=0.0, head_tilt=0.0, head_nod=0.0, breath=0.35)

_EXPRESSION_TABLE: dict[str, dict[str, float]] = {
    "neutral": _NEUTRAL,
    # 微笑、眼神亮、轻微腮红
    "positive": dict(_NEUTRAL, mouth_curve=0.75, eye_open=0.95, pupil=0.62,
                     blush=0.28, breath=0.4),
    # 眼睛睁大、眉毛高挑、嘴圆（"哇"）
    "excited": dict(_NEUTRAL, brow_raise=0.85, eye_wide=0.75, eye_open=1.05,
                    pupil=0.8, mouth_curve=0.55, mouth_open=0.55, blush=0.5,
                    breath=0.55),
    # 挑眉、头歪、嘴微张（在听）
    "curious": dict(_NEUTRAL, brow_raise=0.6, head_tilt=0.45, eye_wide=0.2,
                    mouth_open=0.15, pupil=0.6),
    # 眉眼下垂、嘴角下垂、半闭眼
    "negative": dict(_NEUTRAL, brow_raise=0.1, brow_furrow=0.35,
                     mouth_curve=0.0, eye_open=0.8, pupil=0.42, blush=0.0),
    # 眼半闭、眉毛平、嘴几乎不动
    "tired": dict(_NEUTRAL, brow_raise=0.05, eye_open=0.55, pupil=0.4,
                  mouth_curve=0.1, breath=0.22, head_tilt=0.2),
    # 眉毛拧起、嘴抿、视线躲闪
    "hesitant": dict(_NEUTRAL, brow_furrow=0.55, mouth_curve=0.05,
                     eye_open=0.85, sweat=0.35, head_tilt=0.3),
    # 眉毛狠狠下压、瞪眼、嘴张大
    "angry": dict(_NEUTRAL, brow_furrow=0.95, eye_wide=0.5, eye_open=1.05,
                  mouth_curve=0.0, mouth_open=0.45, pupil=0.35, blush=0.15),
}

# 各参数的平滑时间常数（毫秒）。分档的理由：眼角嘴角要跟得上语气，
# 腮红/头歪/汗这种"状态类"慢一点才不像抽搐。
_TAU_MS: dict[str, float] = {
    "brow_raise": 90.0, "brow_furrow": 90.0,
    "eye_open": 70.0, "eye_wide": 70.0, "pupil": 260.0,
    "mouth_curve": 80.0, "mouth_open": 40.0,
    "blush": 900.0, "sweat": 700.0,
    "head_tilt": 420.0, "head_nod": 200.0, "breath": 600.0,
}

# 情绪滞留：切走之后原表情还要挂多久（毫秒）。
# 没有它，"我很开心"→"嗯" 会瞬间变脸，观感非常机器。
_HOLD_MS: dict[str, float] = {
    "excited": 2600.0, "positive": 2200.0, "angry": 3000.0,
    "curious": 1800.0, "negative": 2400.0, "tired": 3500.0,
    "hesitant": 1600.0, "neutral": 300.0,
}


def expression_params(emotion: str, *, intensity: float = 1.0) -> dict[str, float]:
    """情绪 → 表情参数（未平滑的目标值）。

    ``intensity`` 0 → 完全中性，1 → 表里的满强度。
    未知情绪按 neutral 处理（不编造、不崩）。
    """
    emo = emotion if emotion in _EXPRESSION_TABLE else "neutral"
    k = _clamp(float(intensity), 0.0, 1.0)
    full = _EXPRESSION_TABLE[emo]
    out: dict[str, float] = {}
    for key, base in _NEUTRAL.items():
        v = base + (full.get(key, base) - base) * k
        out[key] = round(_clamp(v, 0.0, 1.3), 4)   # eye_open 允许略超 1（瞪眼）
    return out


# ---------------------------------------------------------------- 惯性动作
@dataclass(frozen=True)
class IdleMotion:
    """与说话无关的"活着"的动作。"""

    breath: float = 0.0          # 呼吸 0~1（正弦相位，前端自行乘幅度）
    gaze_x: float = 0.0          # 视线水平 -1~1
    gaze_y: float = 0.0          # 视线垂直 -1~1
    sway: float = 0.0            # 身体左右轻摇 0~1
    blink: float = 0.0           # 眨眼 0~1（1=闭合）


class IdleMotionGen:
    """呼吸 / 视线漂移 / 身体轻摇 / 眨眼。

    全部是确定性函数（给定种子可复现）——测试要能断言，
    而且每次启动长相一致也便于对比回归。
    """

    def __init__(self, *, breath_period_s: float = 4.0, sway_period_s: float = 7.0,
                 gaze_interval_s: float = 2.6, seed: int = 20260101) -> None:
        self.breath_period_s = float(breath_period_s)
        self.sway_period_s = float(sway_period_s)
        self.gaze_interval_s = float(gaze_interval_s)
        self._seed = int(seed)                 # 记住种子，reset 要能精确回到起点
        self._rng = random.Random(self._seed)
        self._gaze_target = (0.0, 0.0)
        self._gaze_now = (0.0, 0.0)
        self._last_gaze_ms = -10 ** 9

    def reset(self) -> None:
        self._rng = random.Random(self._seed)   # 用构造时的种子，别写成死的常量
        self._gaze_target = (0.0, 0.0)
        self._gaze_now = (0.0, 0.0)
        self._last_gaze_ms = -10 ** 9

    def frame(self, ts_ms: int) -> IdleMotion:
        t = int(ts_ms) / 1000.0
        # 呼吸：正弦，0~1
        breath = 0.5 + 0.5 * math.sin(2 * math.pi * t / self.breath_period_s)
        # 身体轻摇：另一个周期 + 一点高次谐波，避免纯正弦的机械感
        sway = 0.5 + 0.5 * math.sin(2 * math.pi * t / self.sway_period_s)
        sway += 0.12 * math.sin(2 * math.pi * t * 1.7 / self.sway_period_s)
        # 视线：每隔 interval 换一个目标，用低通追过去（不能瞬移）
        if int(ts_ms) - self._last_gaze_ms >= self.gaze_interval_s * 1000:
            self._last_gaze_ms = int(ts_ms)
            self._gaze_target = (self._rng.uniform(-0.6, 0.6),
                                 self._rng.uniform(-0.35, 0.35))
        k = 0.02
        gx = self._gaze_now[0] + (self._gaze_target[0] - self._gaze_now[0]) * k
        gy = self._gaze_now[1] + (self._gaze_target[1] - self._gaze_now[1]) * k
        self._gaze_now = (gx, gy)
        return IdleMotion(breath=round(breath, 4), gaze_x=round(gx, 4),
                          gaze_y=round(gy, 4), sway=round(_clamp(sway), 4), blink=0.0)


# ---------------------------------------------------------------- 2D 参数帧
@dataclass(frozen=True)
class Avatar2DFrame:
    """一帧 2D 虚拟主播参数。

    前端拿它直接画：眉眼嘴按参数摆，眼珠按 gaze 偏移，
    整体叠上 sway/breath 的位移。**不需要任何模型推理**。
    """

    ts_ms: int = 0
    # 表情（已平滑）
    brow_raise: float = 0.0
    brow_furrow: float = 0.0
    eye_open: float = 1.0
    eye_wide: float = 0.0
    pupil: float = 0.5
    mouth_curve: float = 0.15
    blush: float = 0.0
    sweat: float = 0.0
    head_tilt: float = 0.0
    head_nod: float = 0.0
    # 嘴形：viseme 直接给的五元组（说话时）或静态 mouth_open
    visemes: Mapping[str, float] = field(default_factory=dict)
    mouth_open: float = 0.0
    # 由 viseme 推出的三轴嘴形，2D 绘制比五元组更顺手
    mouth_width: float = 0.5        # 嘴宽 0~1（咧嘴 vs 圆唇）
    mouth_round: float = 0.0        # 圆唇度 0~1
    # 惯性动作
    breath: float = 0.0
    gaze_x: float = 0.0
    gaze_y: float = 0.0
    sway: float = 0.0
    blink: float = 0.0
    # 元信息
    emotion: str = "neutral"
    emotion_intensity: float = 1.0
    speaking: bool = False
    source: str = "idle"

    def to_dict(self) -> dict:
        d = {k: (round(float(v), 4) if isinstance(v, float) else v)
             for k, v in self.__dict__.items() if not k.startswith("_")}
        if self.visemes:
            d["visemes"] = {k: round(float(v), 4) for k, v in self.visemes.items()}
        return d


# ---------------------------------------------------------------- 参数器
class Avatar2DController:
    """把驱动帧变成平滑的 2D 参数帧。**有状态**（追目标值 + 情绪滞留）。"""

    def __init__(self, *, hold_scale: float = 1.0, seed: int = 20260101) -> None:
        if hold_scale <= 0:
            raise ValueError("hold_scale 必须为正")
        self.hold_scale = float(hold_scale)
        self._cur = dict(_NEUTRAL)
        self._target = dict(_NEUTRAL)
        self._emotion = "neutral"
        self._intensity = 1.0
        self._hold_until_ms = 0
        self.idle = IdleMotionGen(seed=seed)

    # ---- 情绪
    def set_emotion(self, emotion: str, ts_ms: int, *, intensity: float = 1.0,
                    hold_ms: float | None = None) -> None:
        """设定目标表情。``hold_ms`` 覆盖默认滞留时长（None=用表里的）。"""
        emo = emotion if emotion in _EXPRESSION_TABLE else "neutral"
        self._emotion = emo
        self._intensity = _clamp(float(intensity), 0.0, 1.0)
        self._target = expression_params(emo, intensity=self._intensity)
        hold = hold_ms if hold_ms is not None else _HOLD_MS.get(emo, 300.0)
        self._hold_until_ms = int(ts_ms) + int(hold * self.hold_scale)

    @property
    def emotion(self) -> str:
        return self._emotion

    # ---- 帧
    def frame(self, ts_ms: int, *, mouth: float = 0.0, blink: float = 0.0,
              visemes: Mapping[str, float] | None = None,
              speaking: bool = False, source: str = "idle") -> Avatar2DFrame:
        """取当前帧。dt 由 ts_ms 差分得到（不假设固定步长）。"""
        now = int(ts_ms)
        # 滞留到期 → 目标回中性。注意"到期"才回，不是每帧都回——
        # 否则说了句开心话，脸会在话音刚落瞬间板回去。
        if now >= self._hold_until_ms and self._emotion != "neutral":
            self._emotion = "neutral"
            self._intensity = 1.0
            self._target = expression_params("neutral")

        dt_ms = getattr(self, "_last_ts_ms", None)
        dt = 0.016 if dt_ms is None else max(0.001, min(0.2, (now - dt_ms) / 1000.0))
        self._last_ts_ms = now

        # 一阶低通追目标，时间常数按参数分档
        for key, target in self._target.items():
            tau_s = _TAU_MS.get(key, 100.0) / 1000.0
            alpha = 1.0 - math.exp(-dt / tau_s)
            self._cur[key] += (target - self._cur[key]) * alpha

        # 嘴：说话时 viseme 优先（它同时决定形状和开度）；
        # 没 viseme 才退到 RMS 包络，再不行用表情预设里的静态口型。
        v = dict(visemes) if visemes else {}
        mw, mr = _mouth_shape_from_visemes(v)
        if v and max(v.values()) > 0.01:
            mo = max(v.values())
        elif speaking:
            mo = max(float(mouth), self._cur["mouth_open"])
        else:
            mo = float(mouth)

        idle = self.idle.frame(now)
        blink = _clamp(float(blink), 0.0, 1.0)

        return Avatar2DFrame(
            ts_ms=now,
            brow_raise=round(self._cur["brow_raise"], 4),
            brow_furrow=round(self._cur["brow_furrow"], 4),
            eye_open=round(self._cur["eye_open"], 4),
            eye_wide=round(self._cur["eye_wide"], 4),
            pupil=round(self._cur["pupil"], 4),
            mouth_curve=round(self._cur["mouth_curve"], 4),
            blush=round(self._cur["blush"], 4),
            sweat=round(self._cur["sweat"], 4),
            head_tilt=round(self._cur["head_tilt"], 4),
            head_nod=round(self._cur["head_nod"], 4),
            visemes=v,
            mouth_open=round(_clamp(mo), 4),
            mouth_width=round(mw, 4),
            mouth_round=round(mr, 4),
            breath=idle.breath, gaze_x=idle.gaze_x, gaze_y=idle.gaze_y,
            sway=idle.sway, blink=blink,
            emotion=self._emotion,
            emotion_intensity=round(self._intensity, 4),
            speaking=bool(speaking), source=source,
        )

    def reset(self) -> None:
        self._cur = dict(_NEUTRAL)
        self._target = dict(_NEUTRAL)
        self._emotion = "neutral"
        self._intensity = 1.0
        self._hold_until_ms = 0
        self._last_ts_ms = None
        self.idle.reset()


# ---------------------------------------------------------------- 嘴形三轴
def _mouth_shape_from_visemes(v: Mapping[str, float]) -> tuple[float, float]:
    """五元组 viseme → (嘴宽, 圆唇度)。

    VRM 五预设和 2D 绘制的对应关系：
        aa  张最大、偏圆     → 宽 0.45、圆 0.55
        ih  横向咧开露齿     → 宽 1.00、圆 0.00
        ou  圆唇嘟嘴开口小   → 宽 0.20、圆 0.95
        ee  咧嘴中等         → 宽 0.85、圆 0.10
        oh  圆唇中等         → 宽 0.45、圆 0.70
    空/全 0 → 闭嘴（宽 0.5、圆 0）。
    """
    if not v or max(v.values()) <= 1e-6:
        return 0.5, 0.0
    total = sum(max(0.0, x) for x in v.values())
    if total <= 1e-6:
        return 0.5, 0.0
    def g(k: str) -> float:
        return max(0.0, float(v.get(k, 0.0))) / total
    aa, ih, ou, ee, oh = (g(k) for k in ("aa", "ih", "ou", "ee", "oh"))
    width = 0.45 * aa + 1.00 * ih + 0.20 * ou + 0.85 * ee + 0.45 * oh
    rnd = 0.55 * aa + 0.00 * ih + 0.95 * ou + 0.10 * ee + 0.70 * oh
    return round(_clamp(width), 4), round(_clamp(rnd), 4)


# ---------------------------------------------------------------- 眨眼
class Blinker2D:
    """2D 用的眨眼：支持**双连眨**和随机间隔。

    ``Blinker``（libs/lipsync.py）是固定周期方波——对 3D 够用，
    但 2D 纸片人上方波眨眼一眼就是假的。这里改成：
      · 间隔随机（指数分布近似）
      · 有一定概率连眨两下
      · 开合过程是非对称的（闭得快、张得慢）
    """

    def __init__(self, *, mean_interval_s: float = 4.2, close_ms: int = 60,
                 open_ms: int = 140, double_prob: float = 0.22,
                 seed: int | None = None) -> None:
        if mean_interval_s <= 0:
            raise ValueError("mean_interval_s 必须为正")
        self.mean_interval_s = float(mean_interval_s)
        self.close_ms = max(1, int(close_ms))
        self.open_ms = max(1, int(open_ms))
        self.double_prob = _clamp(float(double_prob), 0.0, 1.0)
        self._rng = (random.Random(seed) if seed is not None else random.Random())
        self._seed = seed
        self._next_ms: float | None = None
        self._phase = "idle"        # idle | closing | opening
        self._phase_start = 0
        self._pending_double = False

    def reset(self) -> None:
        self._rng = random.Random(self._seed)
        self._next_ms = None
        self._phase = "idle"
        self._phase_start = 0
        self._pending_double = False

    def _schedule_next(self, now: int) -> None:
        # 指数分布近似：-ln(U) * mean
        u = max(1e-6, self._rng.random())
        self._next_ms = now + (-math.log(u)) * self.mean_interval_s * 1000.0
        self._pending_double = self._rng.random() < self.double_prob

    def value(self, ts_ms: int) -> float:
        now = int(ts_ms)
        if self._next_ms is None:
            self._schedule_next(now)
            return 0.0
        if self._phase == "idle" and now >= self._next_ms:
            self._phase = "closing"
            self._phase_start = now
        if self._phase == "closing":
            k = (now - self._phase_start) / self.close_ms
            if k >= 1.0:
                self._phase = "opening"
                self._phase_start = now
                return 1.0
            return round(k, 4)                      # 闭得快
        if self._phase == "opening":
            k = (now - self._phase_start) / self.open_ms
            if k >= 1.0:
                self._phase = "idle"
                if self._pending_double:
                    self._pending_double = False
                    self._phase = "closing"          # 连眨第二下
                    self._phase_start = now
                    return 1.0
                self._schedule_next(now)
                return 0.0
            return round(1.0 - k, 4)                # 张得慢
        return 0.0
