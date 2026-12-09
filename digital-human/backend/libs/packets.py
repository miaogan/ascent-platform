"""数据包定义：跨进程传输的唯一契约。

约定
----
* 所有 ``pts_ns`` 必须由单调时钟派生（``time.monotonic_ns()``），
  接收端禁止自行取系统时间作为 PTS。
* **当前实现直接 put ndarray**（``data`` 字段），跨进程经 ``mp.Queue``
  pickle 拷贝。720p BGR 帧约 2.7MB，pickle 开销实测可接受，故暂未上
  共享内存。``shm_name`` 是**预留字段**：日后帧率/分辨率上来、pickle
  成为瓶颈时，再引入 shm 模块并切换到"描述符 + 引用"模式（契约里
  ``transport: shm`` 同样是预留，见 contracts/services.json）。

本模块仅依赖 numpy，不依赖 cv2 / torch，方便在任意进程里导入。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

# ---------------------------------------------------------------------------
# 时钟
# ---------------------------------------------------------------------------

def now_ns() -> int:
    """统一时钟入口。全项目只允许通过它取时间戳。"""
    return time.monotonic_ns()


# ---------------------------------------------------------------------------
# 视频
# ---------------------------------------------------------------------------

@dataclass
class VideoPacket:
    """一帧视频的描述符。

    ``data`` 可以是 ndarray（同进程调试用），也可以是共享内存名（跨进程）。
    当前生产路径由 ``libs.queues.LatestQueue`` 经 ``mp.Queue`` 投递，帧内容走 pickle；
    零拷贝共享内存由 ``libs.shm_ring`` 提供（P1.0 原型，尚未接入生产链路），见
    ``docs/research/go-orchestration-decision.md``。
    """

    pts_ns: int
    frame_id: int
    width: int
    height: int
    format: str = "BGR"
    data: Any = None
    shm_name: str | None = None
    # 便于各阶段埋点：{stage_name: enter_pts_ns}
    ts: dict[str, int] = field(default_factory=dict)

    @property
    def shape(self) -> tuple[int, int]:
        return self.height, self.width

    def touch(self, stage: str) -> None:
        """记录某阶段开始时间，用于 P50/P95 延迟统计。"""
        self.ts[stage] = now_ns()

    def stage_latency_ms(self, start: str, end: str) -> float:
        return (self.ts.get(end, 0) - self.ts.get(start, 0)) / 1e6


# ---------------------------------------------------------------------------
# 音频
# ---------------------------------------------------------------------------

@dataclass
class AudioPacket:
    """一小块音频。``samples`` 为交错 float32，shape=(frames, channels)。"""

    pts_ns: int
    seq: int
    sample_rate: int
    channels: int
    samples: np.ndarray | None = None
    shm_name: str | None = None
    # 时钟补偿用的静音填充块，下游可据此跳过推理/混响
    silent: bool = False

    @property
    def frames(self) -> int:
        if self.samples is None:
            return 0
        return int(self.samples.shape[0])

    @property
    def duration_ms(self) -> float:
        if self.sample_rate == 0:
            return 0.0
        return self.frames / self.sample_rate * 1000.0


# ---------------------------------------------------------------------------
# 控制面
# ---------------------------------------------------------------------------

# set_mode 原先漏在这里，但 Supervisor.send 一直在处理它（契约注册表也要它，
# 见 contracts/services.json 的 commands）——补上以消除两处不一致。
# set_profile 同理：Profile 与 Mode 正交，切换面具不改记忆、不改模型。
VALID_CMDS = frozenset(
    {"start", "stop", "set_mode", "set_model", "set_pitch", "set_buffer", "mute",
     "set_profile", "submit_song", "stop_song", "set_singing_engine"}
)


@dataclass
class ControlCommand:
    cmd: str
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.cmd not in VALID_CMDS:
            raise ValueError(f"unknown cmd: {self.cmd!r}, expect one of {sorted(VALID_CMDS)}")


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------

@dataclass
class StageStatus:
    name: str
    running: bool
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    fps: float = 0.0
    queue_depth: int = 0
    dropped: int = 0


@dataclass
class HealthReport:
    healthy: bool
    stages: list[StageStatus] = field(default_factory=list)
    gpu: dict[str, Any] = field(default_factory=dict)
    ts_ns: int = 0
