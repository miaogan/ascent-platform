"""P1.0 原型：共享内存环的跨进程契约测试。

验证三件事：
1. 描述符经 ``mp.Queue`` 传的是小对象，像素不 pickle；
2. 子进程 attach 后读到的是父进程写入的同一块内存（零拷贝路径真通）；
3. 读者保护、丢旧不丢新、spawn 兼容、生命周期清理都不退化。

    pytest tests/test_shm_ring.py -q
"""
from __future__ import annotations

import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.shm_ring import ShmRing  # noqa: E402

W, H = 16, 12


def _ctx():
    try:
        return mp.get_context("fork")
    except ValueError:
        return mp.get_context("spawn")


def _frame(value: int) -> np.ndarray:
    return np.full((H, W, 3), value, dtype=np.uint8)


def _child_reader(name, lock, slots, q, out, count: int) -> None:
    """子进程：attach 共享段，从队列取描述符，校验像素值。"""
    ring = ShmRing.attach(
        name=name, width=W, height=H, slots=slots, lock=lock
    )
    try:
        got = []
        for _ in range(count):
            ref = q.get(timeout=10)
            view = ring.acquire(ref)
            got.append((ref.pts_ns, int(view[0, 0, 0]), not view.flags.writeable))
            ring.release(ref)
        out.put(got)
    finally:
        ring.close()


# ---------------------------------------------------------------- 单进程语义
def test_write_read_roundtrip():
    ring, lock = ShmRing.create(width=W, height=H, slots=2)
    try:
        frame = _frame(77)
        ref = ring.put(frame, pts_ns=1234, frame_id=1)
        assert ref.slot in (0, 1)
        assert ref.pts_ns == 1234
        view = ring.acquire(ref)
        assert np.array_equal(view, frame)
        assert not view.flags.writeable  # 消费者不能误改共享帧
        ring.release(ref)
        assert all(int(x) == 0 for x in ring._readers)
    finally:
        ring.close_and_unlink()


def test_drop_oldest_when_full():
    ring, lock = ShmRing.create(width=W, height=H, slots=2)
    try:
        r1 = ring.put(_frame(1), pts_ns=1)
        r2 = ring.put(_frame(2), pts_ns=2)
        r3 = ring.put(_frame(3), pts_ns=3)
        assert {r1.slot, r2.slot, r3.slot} == {0, 1}
        assert r3.seq > r2.seq > r1.seq
        # 槽位被循环复用，最新帧一定可读
        v3 = ring.acquire(r3)
        assert int(v3[0, 0, 0]) == 3
        ring.release(r3)
    finally:
        ring.close_and_unlink()


def test_reader_prevents_overwrite():
    ring, lock = ShmRing.create(width=W, height=H, slots=2)
    try:
        r1 = ring.put(_frame(1), pts_ns=1)
        r2 = ring.put(_frame(2), pts_ns=2)
        v1 = ring.acquire(r1)
        v2 = ring.acquire(r2)
        assert ring.put(_frame(3), pts_ns=3) is None  # 两个槽都有读者
        ring.release(r1)
        r4 = ring.put(_frame(4), pts_ns=4)
        assert r4 is not None and r4.slot == r1.slot
        assert int(v2[0, 0, 0]) == 2  # 未被覆盖
        ring.release(r2)
        del v1, v2
    finally:
        ring.close_and_unlink()


def test_size_mismatch_rejected():
    ring, lock = ShmRing.create(width=W, height=H, slots=2)
    try:
        with pytest.raises(ValueError, match="形状"):
            ring.put(np.zeros((H, W), dtype=np.uint8), pts_ns=1)
    finally:
        ring.close_and_unlink()


# ---------------------------------------------------------------- 跨进程
def test_descriptor_via_queue_zero_copy():
    """父写共享内存、队列只传 FrameRef，子进程 attach 后读到相同像素。"""
    ctx = _ctx()
    # 3 帧对应 3 槽位：验证的是跨进程零拷贝路径，不是覆盖语义（后者另有测试）。
    # 槽位少于帧数时按"丢旧"覆盖，描述符指向的像素会变——这是设计约束，不是缺陷。
    ring, lock = ShmRing.create(width=W, height=H, slots=3, ctx=ctx)
    q = ctx.Queue()
    out = ctx.Queue()
    proc = ctx.Process(
        target=_child_reader, args=(ring.name, lock, ring.slots, q, out, 3)
    )
    try:
        proc.start()
        for i in range(1, 4):
            ref = ring.put(_frame(i * 10), pts_ns=1000 + i, frame_id=i)
            assert ref is not None
            q.put(ref)
        got = out.get(timeout=15)
        proc.join(timeout=10)
        assert proc.exitcode == 0
        assert got == [
            (1001, 10, True),
            (1002, 20, True),
            (1003, 30, True),
        ]
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)
        ring.close_and_unlink()


def test_descriptor_is_small():
    """FrameRef 必须远小于帧本身，否则"零拷贝"没有意义。"""
    import pickle

    ring, lock = ShmRing.create(width=1280, height=720, slots=2)
    try:
        ref = ring.put(np.zeros((720, 1280, 3), dtype=np.uint8), pts_ns=1)
        ref_bytes = len(pickle.dumps(ref))
        frame_bytes = 720 * 1280 * 3
        assert ref_bytes < 500, f"描述符 {ref_bytes} 字节，过大"
        assert frame_bytes // ref_bytes > 1000
    finally:
        ring.close_and_unlink()
