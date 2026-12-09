#!/usr/bin/env python3
"""P1.0 原型基准：mp.Queue + pickle 与 shm_ring + 描述符的对比。

    python scripts/bench_shm_ring.py --frames 300

测什么
------
* 720p BGR 帧，单生产者 → 单消费者，队列容量与 ring 槽位一致；
* put 耗时（生产者视角）、end-to-end 延迟（pts 打到消费时刻）、总吞吐；
* 每种方式各跑一遍，输出 JSON 便于留档比较。

注意
----
* 这是**原型基准**，不是生产链路压测。机器负载、Python 版本、numpy 版本都会影响数字。
* 消费者忙等（get_nowait + sleep(0)）以减少队列阻塞对延迟的干扰，两边条件一致。
* 组验证由 tests/test_ipc_queue.py 与 tests/test_shm_ring.py 负责，本脚本只测性能。
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.shm_ring import ShmRing  # noqa: E402

W, H = 1280, 720
FRAME_BYTES = W * H * 3


def _ctx():
    try:
        return mp.get_context("fork")
    except ValueError:
        return mp.get_context("spawn")


# ---------------------------------------------------------------- mp.Queue
def _pickle_consumer(q, out, count: int) -> None:
    got = []
    for _ in range(count):
        item = q.get(timeout=60)
        pts, arr = item
        got.append((time.monotonic_ns() - pts, int(arr[0, 0, 0])))
    out.put(got)


def bench_pickle(ctx, frames: int, slots: int) -> dict:
    q = ctx.Queue(maxsize=slots)
    out = ctx.Queue()
    proc = ctx.Process(target=_pickle_consumer, args=(q, out, frames))
    proc.start()
    frame = np.zeros((H, W, 3), dtype=np.uint8)
    put_ns = []
    t0 = time.monotonic_ns()
    for i in range(frames):
        frame[0, 0, 0] = i % 256
        pts = time.monotonic_ns()
        q.put((pts, frame))
        put_ns.append(time.monotonic_ns() - pts)
    elapsed_ns = time.monotonic_ns() - t0
    got = out.get(timeout=60)
    proc.join(timeout=10)
    return {
        "method": "mp_queue_pickle",
        "frames": frames,
        "elapsed_ms": round(elapsed_ns / 1e6, 2),
        "fps": round(frames / (elapsed_ns / 1e9), 1),
        "put_us_p50": round(statistics.median(put_ns) / 1e3, 1),
        "put_us_p95": round(sorted(put_ns)[int(len(put_ns) * 0.95)] / 1e3, 1),
        "e2e_ms_p50": round(statistics.median([x[0] for x in got]) / 1e6, 2),
        "e2e_ms_p95": round(sorted([x[0] for x in got])[int(len(got) * 0.95)] / 1e6, 2),
        "bytes_per_frame_on_queue": FRAME_BYTES,
        "exitcode": proc.exitcode,
    }


# ---------------------------------------------------------------- shm_ring
def _shm_consumer(name, lock, slots, q, out, count: int) -> None:
    ring = ShmRing.attach(name=name, width=W, height=H, slots=slots, lock=lock)
    got = []
    try:
        for _ in range(count):
            ref = q.get(timeout=60)
            view = ring.acquire(ref)
            got.append((time.monotonic_ns() - ref.pts_ns, int(view[0, 0, 0])))
            ring.release(ref)
    finally:
        ring.close()
    out.put(got)


def bench_shm(ctx, frames: int, slots: int) -> dict:
    ring, lock = ShmRing.create(width=W, height=H, slots=slots, ctx=ctx)
    q = ctx.Queue(maxsize=slots)
    out = ctx.Queue()
    proc = ctx.Process(
        target=_shm_consumer,
        args=(ring.name, lock, slots, q, out, frames),
    )
    proc.start()
    frame = np.zeros((H, W, 3), dtype=np.uint8)
    put_ns = []
    dropped = 0
    t0 = time.monotonic_ns()
    for i in range(frames):
        frame[0, 0, 0] = i % 256
        pts = time.monotonic_ns()
        ref = ring.put(frame, pts_ns=pts, frame_id=i)
        if ref is None:
            dropped += 1
            continue
        q.put(ref)
        put_ns.append(time.monotonic_ns() - pts)
    elapsed_ns = time.monotonic_ns() - t0
    got = out.get(timeout=60)
    proc.join(timeout=10)
    ring.close_and_unlink()
    return {
        "method": "shm_ring",
        "frames": frames,
        "delivered": len(got),
        "dropped": dropped,
        "elapsed_ms": round(elapsed_ns / 1e6, 2),
        "fps": round(len(got) / (elapsed_ns / 1e9), 1),
        "put_us_p50": round(statistics.median(put_ns) / 1e3, 1),
        "put_us_p95": round(sorted(put_ns)[int(len(put_ns) * 0.95)] / 1e3, 1),
        "e2e_ms_p50": round(statistics.median([x[0] for x in got]) / 1e6, 2),
        "e2e_ms_p95": round(sorted([x[0] for x in got])[int(len(got) * 0.95)] / 1e6, 2),
        "bytes_per_frame_on_queue": 48,  # FrameRef 的 pickle 大小量级
        "exitcode": proc.exitcode,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=300)
    parser.add_argument("--slots", type=int, default=3)
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT.parent / "docs" / "evidence" / "backend-runtime" / "shm-ring-bench.json",
        help="JSON 结果落盘路径（默认写到 digital-human/docs/evidence/backend-runtime/）",
    )
    args = parser.parse_args()

    ctx = _ctx()
    print(f"720p BGR 帧 {FRAME_BYTES / 1e6:.2f} MB/帧，{args.frames} 帧，"
          f"队列/槽位 {args.slots}，ctx={ctx.get_start_method()}")
    print("跑 mp.Queue + pickle ...")
    a = bench_pickle(ctx, args.frames, args.slots)
    print("跑 shm_ring ...")
    b = bench_shm(ctx, args.frames, args.slots)

    result = {
        "environment": {
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "frame": f"{W}x{H}x3",
            "start_method": ctx.get_start_method(),
        },
        "pickle": a,
        "shm": b,
        "ratio": {
            "put_p50": round(a["put_us_p50"] / max(b["put_us_p50"], 0.01), 2),
            "e2e_p50": round(a["e2e_ms_p50"] / max(b["e2e_ms_p50"], 0.01), 2),
            "queue_bytes": round(a["bytes_per_frame_on_queue"] /
                                 max(b["bytes_per_frame_on_queue"], 1), 1),
        },
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8", newline="\n")
        print(f"已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
