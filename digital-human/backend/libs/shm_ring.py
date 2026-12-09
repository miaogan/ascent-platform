"""P1.0 原型：固定槽位的零拷贝共享内存环。

目标
----
把 720p 帧（BGR，约 2.7 MB）从 ``mp.Queue`` 的 pickle 拷贝改成共享内存传递：
队列里只放 ``FrameRef`` 小描述符（槽位号 + pts + 序号），像素留在共享内存里，
消费者拿到的是只读 ndarray 视图，没有第二次拷贝。

现状与边界
----------
* 这是**原型**，不接入生产链路；生产仍走 ``libs.queues.LatestQueue``。
* 单生产者假设。多生产者需要额外的写锁，原型刻意不做。
* 槽位数与帧尺寸固定。变分辨率要新建 ring（模式切换时发生）。
* 覆盖策略与 ``LatestQueue`` 一致：满了丢最旧，put 永不阻塞。

跨进程布局
----------
单段 ``SharedMemory``，前部是元数据区，后部是固定槽位：:

    [ readers: int32 × slots ][ cursor: int32 ][ seq: uint64 ]
    [ frame 0 ][ frame 1 ] ... [ frame N-1 ]

元数据放在**同一段共享内存**里，而不是 ``mp.Value``——后者在子进程 ``attach()``
时会变成全新对象，父进程看不到写入。共享段则天然跨进程一致。
锁是唯一需要显式传递的 Python 对象：``create()`` 返回时一并提供，子进程
``attach(lock=...)`` 通过 ``Process(args=...)`` 接收（spawn 下由 ForkingPickler
处理，这是 Windows 的真实传递路径）。

覆盖竞态
--------
每个槽位有读者计数。生产者只覆盖计数为 0 的槽位；若所有槽都有读者则本次
写入返回 ``None``（丢帧），保证不会改掉正在被读的帧。与 ``LatestQueue`` 的
"put 永不阻塞"一致：最坏丢一帧，不阻塞。
"""
from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass
from multiprocessing import shared_memory
from typing import Any

import numpy as np

_HEADER_READERS = 0  # int32 × slots
_HEADER_CURSOR_OFFSET_FIELDS = 0  # 由 build_header 计算


@dataclass(frozen=True)
class FrameRef:
    """放进队列的小描述符。不带像素，pickle 成本固定为几十字节。"""

    pts_ns: int
    frame_id: int
    slot: int
    seq: int
    width: int
    height: int
    channels: int = 3

    @property
    def nbytes(self) -> int:
        return self.width * self.height * self.channels


class ShmRing:
    """固定槽位的共享内存环。

    父进程用 ``create()``，子进程用 ``attach()`` 并传入同一个 ``lock``。
    只有创建者能 ``close_and_unlink()``。
    """

    def __init__(
        self,
        *,
        name: str,
        width: int,
        height: int,
        slots: int,
        channels: int,
        dtype: np.dtype,
        lock: Any,
        creator: bool,
    ) -> None:
        self.name = name
        self.width = int(width)
        self.height = int(height)
        self.slots = int(slots)
        self.channels = int(channels)
        self.dtype = dtype
        self.frame_nbytes = (
            self.width * self.height * self.channels * self.dtype.itemsize
        )
        # 头部：readers(int32 × slots) + cursor(int32) + seq(uint64)
        self.header_nbytes = self.slots * 4 + 4 + 8
        self.total_nbytes = self.header_nbytes + self.frame_nbytes * self.slots
        self._creator = creator
        self._lock = lock

        self._shm = shared_memory.SharedMemory(
            name=name, create=creator, size=self.total_nbytes
        )
        if creator:
            # 新段内容不保证为零（Windows 上尤其），显式清零头部。
            self._shm.buf[: self.header_nbytes] = b"\x00" * self.header_nbytes

        readers_bytes = self.slots * 4
        self._readers = np.ndarray(
            (self.slots,), dtype=np.int32, buffer=self._shm.buf, offset=0
        )
        self._cursor = np.ndarray(
            (1,), dtype=np.int32, buffer=self._shm.buf, offset=readers_bytes
        )
        self._seq = np.ndarray(
            (1,), dtype=np.uint64, buffer=self._shm.buf, offset=readers_bytes + 4
        )
        self._slots = [
            np.ndarray(
                (self.height, self.width, self.channels),
                dtype=self.dtype,
                buffer=self._shm.buf,
                offset=self.header_nbytes + i * self.frame_nbytes,
            )
            for i in range(self.slots)
        ]

    @classmethod
    def create(
        cls,
        *,
        width: int,
        height: int,
        slots: int = 3,
        channels: int = 3,
        dtype: Any = np.uint8,
        ctx: Any = None,
    ) -> tuple["ShmRing", Any]:
        """创建共享段。返回 ``(ring, lock)``，lock 需传给所有 attach 的子进程。"""
        if width <= 0 or height <= 0 or slots < 1 or channels < 1:
            raise ValueError("width/height/channels 必须为正，slots 至少为 1")
        context = ctx if ctx is not None else mp.get_context()
        dt = np.dtype(dtype)
        frame_nbytes = width * height * channels * dt.itemsize
        total = slots * 4 + 4 + 8 + frame_nbytes * slots
        # 让系统分配唯一名字；紧接着用同名创建正式段。
        probe = shared_memory.SharedMemory(create=True, size=total)
        name = probe.name
        probe.close()
        probe.unlink()
        lock = context.Lock()
        ring = cls(
            name=name,
            width=width,
            height=height,
            slots=slots,
            channels=channels,
            dtype=dt,
            lock=lock,
            creator=True,
        )
        return ring, lock

    @classmethod
    def attach(
        cls,
        *,
        name: str,
        width: int,
        height: int,
        slots: int = 3,
        channels: int = 3,
        dtype: Any = np.uint8,
        lock: Any,
    ) -> "ShmRing":
        """按名字挂接已有共享段，``lock`` 必须与 create() 返回的同一个。"""
        return cls(
            name=name,
            width=width,
            height=height,
            slots=slots,
            channels=channels,
            dtype=np.dtype(dtype),
            lock=lock,
            creator=False,
        )

    # -- 生产者 ----------------------------------------------------------
    def put(self, frame: Any, *, pts_ns: int, frame_id: int = 0) -> FrameRef | None:
        """写帧并返回小描述符；所有槽都有读者时返回 ``None``（丢帧）。"""
        arr = np.asarray(frame, dtype=self.dtype)
        expected = (self.height, self.width, self.channels)
        if arr.shape != expected:
            raise ValueError(f"帧形状 {arr.shape} 与 ring 期望 {expected} 不符")
        with self._lock:
            slot = self._pick_slot()
            if slot is None:
                return None
            self._slots[slot][:] = arr
            self._seq[0] += 1
            seq = int(self._seq[0])
            self._cursor[0] = (slot + 1) % self.slots
        return FrameRef(
            pts_ns=int(pts_ns),
            frame_id=int(frame_id),
            slot=slot,
            seq=seq,
            width=self.width,
            height=self.height,
            channels=self.channels,
        )

    def _pick_slot(self) -> int | None:
        """从游标起找无读者槽位。调用方持有 ``_lock``。"""
        start = int(self._cursor[0])
        for step in range(self.slots):
            slot = (start + step) % self.slots
            if self._readers[slot] == 0:
                return slot
        return None

    # -- 消费者 ----------------------------------------------------------
    def acquire(self, ref: FrameRef) -> np.ndarray:
        """按描述符取只读视图，并登记读者。用完后必须 ``release()``。"""
        if not (0 <= ref.slot < self.slots):
            raise ValueError(f"槽位越界: {ref.slot}")
        with self._lock:
            self._readers[ref.slot] += 1
        view = self._slots[ref.slot].view()
        view.flags.writeable = False
        return view

    def release(self, ref: FrameRef) -> None:
        """归还读者计数，与 ``acquire()`` 成对调用。"""
        with self._lock:
            self._readers[ref.slot] = max(0, int(self._readers[ref.slot]) - 1)

    # -- 生命周期 --------------------------------------------------------
    def close(self) -> None:
        """关闭本进程的共享段视图。子进程只调用这个，不 unlink。"""
        try:
            self._shm.close()
        except (OSError, ValueError, BufferError):
            pass

    def close_and_unlink(self) -> None:
        """创建者专用：关闭并从系统移除共享段。"""
        try:
            self._shm.close()
        except (OSError, ValueError, BufferError):
            pass
        if self._creator:
            try:
                self._shm.unlink()
            except FileNotFoundError:
                pass

    def __enter__(self) -> "ShmRing":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close_and_unlink()
