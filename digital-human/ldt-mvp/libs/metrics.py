"""指标采集：分位数延迟、FPS、丢帧、显存。

用法
----
    m = StageMetrics("video", window=300)
    with m.timeit():           # 或 m.observe(ms)
        do_work()

    m.p50, m.p95, m.fps, m.dropped
"""
from __future__ import annotations

import collections
import contextlib
import subprocess
import time
from typing import Iterator

from libs.packets import StageStatus, now_ns


class StageMetrics:
    """滑动窗口统计，无外部依赖。"""

    def __init__(self, name: str, window: int = 300) -> None:
        self.name = name
        self._lat = collections.deque(maxlen=window)
        self._stamps: collections.deque[int] = collections.deque(maxlen=window)
        self.dropped = 0
        self.queue_depth = 0

    # -- 记录 ------------------------------------------------------------
    def observe(self, latency_ms: float) -> None:
        self._lat.append(latency_ms)
        self._stamps.append(now_ns())

    @contextlib.contextmanager
    def timeit(self) -> Iterator[None]:
        t0 = now_ns()
        try:
            yield
        finally:
            self.observe((now_ns() - t0) / 1e6)

    def mark_drop(self, n: int = 1) -> None:
        self.dropped += n

    # -- 统计 ------------------------------------------------------------
    @staticmethod
    def _pct(data: list[float], p: float) -> float:
        if not data:
            return 0.0
        s = sorted(data)
        k = max(0, min(len(s) - 1, int(round((len(s) - 1) * p))))
        return s[k]

    @property
    def p50(self) -> float:
        return self._pct(list(self._lat), 0.50)

    @property
    def p95(self) -> float:
        return self._pct(list(self._lat), 0.95)

    @property
    def fps(self) -> float:
        if len(self._stamps) < 2:
            return 0.0
        span = (self._stamps[-1] - self._stamps[0]) / 1e9
        return 0.0 if span <= 0 else (len(self._stamps) - 1) / span

    def snapshot(self) -> StageStatus:
        return StageStatus(
            name=self.name,
            running=True,
            p50_ms=round(self.p50, 2),
            p95_ms=round(self.p95, 2),
            fps=round(self.fps, 2),
            queue_depth=self.queue_depth,
            dropped=self.dropped,
        )


class GpuMonitor:
    """通过 nvidia-smi 读取显存/利用率；无 GPU 时返回 available=False。"""

    _QUERY = "memory.used,memory.total,utilization.gpu"

    def read(self) -> dict:
        try:
            out = subprocess.run(
                ["nvidia-smi", f"--query-gpu={self._QUERY}", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=1.5, check=True,
            ).stdout.strip().splitlines()[0]
            used, total, util = (x.strip() for x in out.split(","))
            return {
                "available": True,
                "vram_used_mb": int(used),
                "vram_total_mb": int(total),
                "util_pct": int(util),
            }
        except Exception:
            return {"available": False}


def rate_limited(interval_s: float):
    """简单节流器，避免日志刷屏。"""
    last = [0.0]

    def ok() -> bool:
        t = time.monotonic()
        if t - last[0] >= interval_s:
            last[0] = t
            return True
        return False

    return ok
