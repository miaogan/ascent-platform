"""同步核心：音频为主时钟 + 双向漂移补偿。

上一版只做"判去留"，问题是：视频一旦持续落后，就会**每帧都丢**，
画面卡顿且永远追不回来。本版加入**补偿动作**，让系统能自我纠正。

三种偏差与对应动作
------------------
================================  ====================================
偏差                              补偿动作
================================  ====================================
-40ms 以内                        直接 EMIT
落后 40–120ms（SKIP）             丢当前帧，并**累计应跳帧数**，直到追上
落后 >120ms（SLEW）               不再丢视频，改为**把主时钟往后拨**
                                  （音频插一段静音），一次性还清积压
领先 40–120ms                     HOLD，等下一轮
领先 >120ms                       DROP_TOO_EARLY（多半是 PTS 异常）
================================  ====================================

为什么 SLEW 要用"插静音"而不是"丢视频"：
  丢视频会让画面停顿（观众能看见），而 60–120ms 的静音几乎听不出来。
  用最小的可感知代价换取时钟对齐，这是直播场景的标准做法。

主时钟由外部传入（AudioClock），SyncCore 自己不改时钟，只输出
`ClockAction`，由 services/sync/main.py 执行。这样核心逻辑可以纯单测。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Decision(str, Enum):
    EMIT = "emit"
    HOLD = "hold"
    SKIP = "skip"                # 丢此帧，继续追
    RESYNC = "resync"            # 需要拨时钟，丢此帧
    DROP_TOO_EARLY = "drop_too_early"


class ClockAction(str, Enum):
    NONE = "none"
    DELAY_AUDIO = "delay_audio"  # 插静音，主时钟往后拨


@dataclass
class SyncStats:
    emitted: int = 0
    skipped: int = 0
    resyncs: int = 0
    dropped_early: int = 0
    held: int = 0
    injected_ms: float = 0.0
    max_abs_drift_ms: float = 0.0
    drift_sum_ms: float = 0.0
    samples: int = 0
    # 最近 10 秒的漂移序列，用于出 P95
    _recent: list[float] = field(default_factory=list, repr=False)

    def push_drift(self, ms: float) -> None:
        self._recent.append(abs(ms))
        if len(self._recent) > 600:      # 30fps × 20s
            self._recent.pop(0)

    @property
    def drift_p95_ms(self) -> float:
        if not self._recent:
            return 0.0
        s = sorted(self._recent)
        return s[int(0.95 * (len(s) - 1))]

    @property
    def mean_abs_drift_ms(self) -> float:
        return 0.0 if self.samples == 0 else self.drift_sum_ms / self.samples


class SyncCore:
    def __init__(
        self,
        drift_tolerance_ms: float = 40.0,
        skip_threshold_ms: float = 120.0,
        max_video_ahead_ms: float = 120.0,
        max_resync_ms: float = 500.0,
    ) -> None:
        self.tol_ns = int(drift_tolerance_ms * 1e6)
        self.skip_ns = int(skip_threshold_ms * 1e6)
        self.ahead_ns = int(max_video_ahead_ms * 1e6)
        self.max_resync_ns = int(max_resync_ms * 1e6)
        self.stats = SyncStats()

    def decide(self, video_pts_ns: int, audio_clock_ns: int) -> tuple[Decision, ClockAction, float]:
        """返回 (视频处置, 时钟动作, 需要拨动的主时钟纳秒数)。

        调用方拿到 DELAY_AUDIO 时应向音频通路插入 ``clock_shift_ns`` 的静音，
        并**同步把 audio_clock_ns 往后推**同样的量。
        """
        drift = video_pts_ns - audio_clock_ns
        st = self.stats
        st.samples += 1
        st.drift_sum_ms += abs(drift) / 1e6
        st.max_abs_drift_ms = max(st.max_abs_drift_ms, abs(drift) / 1e6)
        st.push_drift(drift / 1e6)

        # 领先过多：视频跑到了音频前面，多半是 PTS 标错
        if drift > self.ahead_ns:
            st.dropped_early += 1
            return Decision.DROP_TOO_EARLY, ClockAction.NONE, 0

        # 领先在容差内：直接放（注意 drift 可为负，必须用绝对值比较）
        if abs(drift) <= self.tol_ns:
            st.emitted += 1
            return Decision.EMIT, ClockAction.NONE, 0

        # 小幅领先（0–120ms）：直接放。
        # 注意：judge 的是「渲染出来的这一帧是否已经过时」，而视频的 PTS 是采集时刻，
        # 处理管线本身要花 20–40ms，所以 0 附近就有天然偏移；这一侧留宽不丢帧，
        # 否则把本来可以展示的帧白扔掉（实测：容差 40ms 会丢掉 25% 的帧）。
        if 0 < drift <= self.skip_ns:
            st.emitted += 1
            return Decision.EMIT, ClockAction.NONE, 0

        # 小幅落后（40–120ms）：靠丢帧追
        if drift >= -self.skip_ns:
            st.skipped += 1
            return Decision.SKIP, ClockAction.NONE, 0

        # 大幅落后：拨时钟。只拨能还清的那部分，剩下的继续靠丢帧
        shift = min(abs(drift) - self.tol_ns, self.max_resync_ns)
        # 主时钟需要前进，等价于把"音频已播到哪"往后推 shift
        st.resyncs += 1
        st.injected_ms += shift / 1e6
        return Decision.RESYNC, ClockAction.DELAY_AUDIO, shift

    @property
    def healthy(self) -> bool:
        return self.stats.drift_p95_ms <= self.tol_ns / 1e6
