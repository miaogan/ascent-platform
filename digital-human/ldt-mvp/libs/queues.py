"""有界队列 + 丢旧帧策略（跨进程安全）。

设计要点
--------
1. **有界**：视频队列容量 = 2，音频队列 = 8 块（约 80~170ms）。
2. **丢旧不丢新**：满了就弹出最老的一项再放入新的，保证采集端永不阻塞。
3. **队列里放的是数据包**：VideoPacket / AudioPacket 经 ``mp.Queue``
   pickle 传递。零拷贝共享内存（shm）是契约里的**预留项**，当前未实现——
   720p 帧 pickle 开销可接受；真要上 shm 会再加独立模块并改契约。

跨进程实现（A-0）
----------------
`mp.Queue` 有两个反直觉的性质，直接把原语义照搬过去会踩坑（已实测）：

  (a) **后台 feeder 线程是异步的**。同一个进程里 `put` 之后立刻
      `get(timeout=0)` 大概率读不到（实测可见性延迟 P50 0.34ms、P99 75ms）。
      而单进程用例（`test_drops_oldest_keeps_newest` 等）恰恰是"立即读"。
  (b) **`full()` / `qsize()` 不保证精确**（官方文档明说 unreliable）。

因此这里用**双通道**：

  * ``_local``：本进程内的 ``deque``，承担"同进程立即读"的"最新 N 个"语义；
  * ``_pipe``：``mp.Queue(maxsize)``，承担跨进程投递；容量靠 ``put_nowait``
    抛 ``Full`` 兜底（这是 semaphore 判定，跨进程可靠）。

生产者两边都写；消费者先读 ``_local``，空则读 ``_pipe``。
子进程（spawn 反序列化 / fork 快照之后）的 ``_local`` 是空的，于是只走 ``_pipe``——
正好对应真实拓扑：**队列由 supervisor 建，生产者与消费者都在子进程里**，
``_local`` 只在"同一进程既 put 又 get"时起作用（单测场景）。

生命周期注意：``mp.Queue`` 的 feeder 线程在解释器退出时会被 atexit 终结器
``join``；若此刻还有缓冲没写出而消费端已走，join 会一直等（实测会让进程卡在退出阶段）。
所以构造时就调用 ``cancel_join_thread()`` 关掉这个 join（见 ``__init__``）。
"""
from __future__ import annotations

import collections
import multiprocessing as mp
import queue
import threading
from typing import Generic, TypeVar

T = TypeVar("T")


class LatestQueue(Generic[T]):
    """容量受限的"只保留最新 N 个"队列，跨进程可用。

    与 ``queue.Queue(maxsize=N)`` 的区别：put 永不阻塞，溢出时丢弃最旧元素。
    这正好满足实时音视频"宁可丢帧也不延迟累积"的要求。
    """

    def __init__(self, maxsize: int = 2, *, ctx=None) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._maxsize = int(maxsize)
        self._ctx = ctx if ctx is not None else mp.get_context()
        self._pipe = self._ctx.Queue(self._maxsize)
        # 关键：不让 feeder 线程在解释器退出时被 join。
        # mp.Queue 的 atexit 终结器会 join 后台 feeder；若此刻还有缓冲没写出、
        # 而消费端已经走了，join 会一直等（实测会让 pytest 进程卡在退出阶段）。
        # 我们本来就不保证"退出时把队列清空"，所以直接关掉这个 join。
        self._pipe.cancel_join_thread()
        self._dropped = self._ctx.Value("i", 0)
        self._local: collections.deque[T] = collections.deque()
        self._tlock = threading.Lock()
        # 本进程是否在该队列上做过本地写。是 → ``_local`` 权威；否 → 只读 ``_pipe``。
        self._written = False

    # -- spawn 反序列化：线程锁不可 pickle，子进程本地缓冲应为空 --------
    def __getstate__(self) -> dict:
        state = self.__dict__.copy()
        for key in ("_tlock", "_local", "_ctx", "_written"):   # 这些不进子进程
            state.pop(key, None)
        return state

    def __setstate__(self, state: dict) -> None:
        self.__dict__.update(state)
        self._tlock = threading.Lock()
        self._local = collections.deque()
        self._ctx = mp.get_context()
        self._written = False

    # -- 生产者 ----------------------------------------------------------
    def put(self, item: T) -> int:
        """返回本次因溢出被丢弃的元素个数（0 或 1）。永不阻塞。"""
        dropped = 0
        # 1) 同进程通道：按容量丢最旧
        with self._tlock:
            self._written = True
            if len(self._local) >= self._maxsize:
                self._local.popleft()
                dropped = 1
            self._local.append(item)
        # 2) 跨进程通道：无阻塞投递；满了丢最旧再投
        try:
            self._pipe.put_nowait(item)
        except queue.Full:
            try:
                self._pipe.get_nowait()
            except queue.Empty:
                pass                    # feeder 未刷新，本次不投；绝不阻塞等待
            else:
                if not dropped:
                    dropped = 1
                try:
                    self._pipe.put_nowait(item)
                except queue.Full:
                    pass                # 仍满：放弃本次投递，保 put 不阻塞
        if dropped:
            with self._dropped.get_lock():
                self._dropped.value += 1
        return dropped

    # -- 消费者 ----------------------------------------------------------
    def get(self, timeout: float | None = 0.1) -> T | None:
        with self._tlock:
            if self._local:
                return self._local.popleft()
        try:
            return self._pipe.get(timeout=timeout)
        except queue.Empty:
            return None

    def get_latest(self) -> T | None:
        """取出当前最新一项，并清空其余（用于视频合成端追赶）。"""
        if self._written:
            # 本地写者：``_local`` 权威，管道里的是投递给别的进程的副本，忽略
            latest: T | None = None
            with self._tlock:
                while self._local:
                    latest = self._local.popleft()
            return latest
        latest = None
        while True:
            try:
                latest = self._pipe.get_nowait()
            except queue.Empty:
                return latest

    # -- 观测 ------------------------------------------------------------
    def __len__(self) -> int:
        if self._written:
            with self._tlock:
                return len(self._local)
        try:
            return self._pipe.qsize()       # 跨进程近似值
        except (NotImplementedError, OSError, ValueError):
            return 0

    @property
    def dropped(self) -> int:
        return int(self._dropped.value)

    @property
    def maxsize(self) -> int:
        return self._maxsize

    def clear(self) -> None:
        with self._tlock:
            self._local.clear()
        while True:
            try:
                self._pipe.get_nowait()
            except queue.Empty:
                break

    def close(self) -> None:
        """退出前调用：停止 feeder 线程的 join 等待，避免进程退出卡住。"""
        try:
            self._pipe.cancel_join_thread()
            self._pipe.close()
        except (AttributeError, OSError, ValueError):
            pass


class RingBuffer:
    """音频环形缓冲，按帧（sample frames）管理，供同步层做抖动吸收。

    只负责"存与取"，不做重采样；所有数据须同采样率、同声道数。
    """

    def __init__(self, capacity_frames: int, channels: int = 1) -> None:
        self.capacity_frames = capacity_frames
        self.channels = channels
        self._buf = __import__("numpy").zeros((capacity_frames, channels), dtype="float32")
        self._write = 0
        self._read = 0
        self._size = 0
        self._lock = threading.Lock()

    def write(self, block) -> int:
        """写入，返回因溢出被覆盖的帧数（数据丢失量）。"""
        import numpy as np
        block = np.asarray(block, dtype="float32").reshape(-1, self.channels)
        n = block.shape[0]
        lost = 0
        with self._lock:
            if n >= self.capacity_frames:
                block = block[-self.capacity_frames:]
                n = self.capacity_frames
            if self._size + n > self.capacity_frames:
                lost = self._size + n - self.capacity_frames
                self._read = (self._read + lost) % self.capacity_frames
                self._size -= lost
            end = self._write + n
            if end <= self.capacity_frames:
                self._buf[self._write:end] = block
            else:
                head = self.capacity_frames - self._write
                self._buf[self._write:] = block[:head]
                self._buf[: end - self.capacity_frames] = block[head:]
            self._write = end % self.capacity_frames
            self._size += n
        return lost

    def read(self, n: int):
        import numpy as np
        with self._lock:
            n = min(n, self._size)
            if n == 0:
                return np.zeros((0, self.channels), dtype="float32")
            end = self._read + n
            if end <= self.capacity_frames:
                out = self._buf[self._read:end].copy()
            else:
                head = self.capacity_frames - self._read
                out = np.concatenate([self._buf[self._read:], self._buf[: n - head]], axis=0)
            self._read = end % self.capacity_frames
            self._size -= n
        return out

    def __len__(self) -> int:
        return self._size
