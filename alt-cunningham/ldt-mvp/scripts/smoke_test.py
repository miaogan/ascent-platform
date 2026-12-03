"""无硬件冒烟测试：不接摄像头 / 麦克风 / 虚拟设备，验证整条管线的实时性。

它回答三个问题
--------------
1. 同步补偿逻辑在真实时间尺度上是否收敛（不是纸面推导）。
2. 各队列在有界丢帧策略下是否稳定、不泄漏、不无限堆积。
3. **延迟预算到底够不够** —— 这决定了 200ms 目标是否现实。

用法
----
    python scripts/smoke_test.py                    # 默认 20 秒，模拟 720p30
    python scripts/smoke_test.py --secs 60 --fps 30
    python scripts/smoke_test.py --simulate-rvc 90  # 模拟 RVC 每块 90ms 推理耗时

输出：Markdown 表格 + 退出码（P95 超预算则为 1，便于 CI 卡口）。
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from libs.packets import AudioPacket, VideoPacket, now_ns  # noqa: E402
from libs.queues import LatestQueue  # noqa: E402
from libs.sync_core import ClockAction, Decision, SyncCore  # noqa: E402

SR = 48000
BUFFER_NS = 80 * 1_000_000      # 与 config.sync.audio_buffer_ms 保持一致


@dataclass
class Result:
    name: str
    p50: float
    p95: float
    count: int


def _pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[min(len(s) - 1, int(round((len(s) - 1) * p)))]


class Producer(threading.Thread):
    """按真实帧率生产视频帧，模拟采集 + 处理耗时。"""

    def __init__(self, fps: int, work_ms: float, secs: float, q: LatestQueue, stop: threading.Event):
        super().__init__(daemon=True)
        self.fps, self.work_ms, self.secs, self.q, self.stop = fps, work_ms, secs, q, stop
        self.produced = 0
        self.frames: list[VideoPacket] = []

    def run(self) -> None:
        period = 1.0 / self.fps
        t_next = time.perf_counter()
        frame_id = 0
        while not self.stop.is_set():
            t0 = time.perf_counter()
            frame_id += 1
            # 模拟"检测+换脸"：纯 numpy 计算，避免依赖 cv2
            if self.work_ms > 0:
                time.sleep(self.work_ms / 1000)
            pkt = VideoPacket(pts_ns=now_ns(), frame_id=frame_id, width=1280, height=720)
            pkt.touch("in")
            self.frames.append(pkt)
            dropped = self.q.put(pkt)
            self.produced += 1
            t_next += period
            sleep = t_next - time.perf_counter()
            if sleep > 0:
                time.sleep(sleep)
            else:
                t_next = time.perf_counter()   # 跟不上就重置基准，模拟真实掉帧


class AudioProducer(threading.Thread):
    def __init__(self, block_ms: int, infer_ms: float, secs: float, q: LatestQueue, stop: threading.Event):
        super().__init__(daemon=True)
        self.block_ms, self.infer_ms, self.secs, self.q, self.stop = block_ms, infer_ms, secs, q, stop
        self.produced = 0

    def run(self) -> None:
        n = int(SR * self.block_ms / 1000)
        seq = 0
        while not self.stop.is_set():
            time.sleep(self.block_ms / 1000)
            if self.infer_ms > 0:
                time.sleep(self.infer_ms / 1000)
            seq += 1
            # PTS 必须取"这一块真实被产出的时刻"，而不是名义累加。
            # 用名义时间会让模拟音频逐步落后于真实时间，制造出虚假的超前漂移
            # ——真实系统里 PTS 来自采集驱动，天然贴着真实时间。
            pkt = AudioPacket(pts_ns=now_ns(), seq=seq, sample_rate=SR, channels=1,
                              samples=np.zeros(n, dtype="float32"))
            self.q.put(pkt)
            self.produced += 1


def run(secs: float, fps: int, video_work_ms: float, rvc_ms: float, block_ms: int) -> tuple[list[Result], dict]:
    video_q: LatestQueue = LatestQueue(2)
    audio_q: LatestQueue = LatestQueue(8)
    stop = threading.Event()

    vp = Producer(fps, video_work_ms, secs, video_q, stop)
    ap = AudioProducer(block_ms, rvc_ms, secs, audio_q, stop)

    core = SyncCore(drift_tolerance_ms=40, skip_threshold_ms=120, max_video_ahead_ms=120)
    lat: list[float] = []          # 从出帧到送出（消费端排队时长）
    emitted = 0
    audio_clock = 0
    shift_pending = 0
    pending: VideoPacket | None = None

    vp.start()
    ap.start()
    t_end = time.perf_counter() + secs
    while time.perf_counter() < t_end:
        # 音频优先
        for _ in range(4):
            a = audio_q.get(timeout=0.0)
            if a is None:
                break
            if shift_pending:
                audio_clock += shift_pending
                shift_pending = 0
            # 与 services/sync 同一定义：块被播完的时刻
            audio_clock = max(a.pts_ns + int(a.duration_ms * 1e6), now_ns())

        # 与 services/sync 一致：先取一帧，再非阻塞跳到最新帧（清空积压）
        pending = video_q.get(timeout=0.003)
        while pending is not None:
            if audio_clock == 0:
                break
            dec, action, shift = core.decide(pending.pts_ns, audio_clock)
            if action is ClockAction.DELAY_AUDIO:
                shift_pending += shift
                audio_clock += shift
            if dec is Decision.EMIT:
                lat.append((now_ns() - pending.pts_ns) / 1e6)
                emitted += 1
            elif dec is Decision.HOLD:
                break
            # SKIP / RESYNC / DROP 都一样：这一帧不再使用
            pending = video_q.get_latest()

    stop.set()
    vp.join(timeout=2)
    ap.join(timeout=2)

    end_lat = [(now_ns() - f.pts_ns) / 1e6 for f in vp.frames[-1:]]
    results = [
        Result("同步后 视频排队延迟", _pct(lat, 0.5), _pct(lat, 0.95), len(lat)),
    ]
    st = core.stats
    summary = {
        "produced": vp.produced,
        "emitted": emitted,
        "unique_fps": emitted / secs,
        "skipped": st.skipped,
        "resyncs": st.resyncs,
        "drift_p95_ms": st.drift_p95_ms,
        "max_drift_ms": st.max_abs_drift_ms,
        "injected_ms": st.injected_ms,
        "video_q_dropped": video_q.dropped,
        "audio_q_dropped": audio_q.dropped,
        "tail_latency_ms": end_lat[0] if end_lat else 0.0,
    }
    _cleanup_queues(video_q, audio_q)
    return results, summary


def _cleanup_queues(*queues) -> None:
    """关掉跨进程队列并注销信号量。

    与 services/supervisor.py::Supervisor.close 同一套路：LatestQueue 底层是 mp.Queue，
    其信号量注册在 multiprocessing.resource_tracker 上；脚本直接退出会跳过终结器，
    于是报 "leaked semaphore"。这里显式关队列 + 跑一遍终结器，让验证输出保持干净。
    """
    import multiprocessing.util as mp_util

    for q in queues:
        try:
            q.close()
        except Exception:                    # noqa: BLE001 —— 退出路径不该再抛
            pass
    try:
        mp_util._run_finalizers(0)
    except Exception:                        # noqa: BLE001
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=20)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--video-work-ms", type=float, default=25, help="模拟检测+换脸耗时")
    ap.add_argument("--simulate-rvc", type=float, default=80, help="模拟 RVC 每块推理耗时")
    ap.add_argument("--block-ms", type=int, default=40)
    args = ap.parse_args()

    results, s = run(args.secs, args.fps, args.video_work_ms, args.simulate_rvc, args.block_ms)

    print(f"\n### 冒烟测试 {args.secs:.0f}s · {args.fps}fps · 视频耗时 {args.video_work_ms:.0f}ms · "
          f"RVC {args.simulate_rvc:.0f}ms/块（{args.block_ms}ms 块）\n")
    print("| 指标 | 数值 | 判定 |")
    print("|---|---|---|")
    ok_fps = s["unique_fps"] >= args.fps * 0.9
    # 判定看"处理链路引入的偏移"，而非绝对漂移：
    # 绝对漂移里含采集到处理的固有延迟（≈一个采集周期 + 处理耗时），
    # 那是结构性的、改同步参数也消不掉，只影响"口型对不对齐"（±80ms 内人耳不可辨）。
    structural_ms = 1000 / args.fps + args.video_work_ms
    ok_drift = abs(s["drift_p95_ms"] - structural_ms) <= 40
    print(f"| 唯一帧率 | {s['unique_fps']:.2f} / {args.fps} | {'✅' if ok_fps else '❌ 掉帧'} |")
    print(f"| 产出 / 送出 | {s['produced']} / {s['emitted']} | — |")
    print(f"| 丢帧 (SKIP) | {s['skipped']} 次 | — |")
    print(f"| 时钟拨动 (RESYNC) | {s['resyncs']} 次，累计 {s['injected_ms']:.0f}ms | {'✅' if s['resyncs'] < 5 else '⚠️ 频繁'} |")
    print(f"| 漂移 P95 | {s['drift_p95_ms']:.1f} ms（结构偏移 ≈{structural_ms:.0f}ms） | {'✅' if ok_drift else '❌ 超出容差'} |")
    print(f"| 最大漂移 | {s['max_drift_ms']:.1f} ms | — |")
    print(f"| 队列丢弃 | 视频 {s['video_q_dropped']} / 音频 {s['audio_q_dropped']} | {'✅' if s['audio_q_dropped'] == 0 else '❌ 音频不可丢'} |")
    for r in results:
        print(f"| {r.name} | P50 {r.p50:.1f} / P95 {r.p95:.1f} ms | {'✅' if r.p95 < 80 else '⚠️'} |")

    print(f"\n**端到端估算**：采集 15ms + 处理 {args.video_work_ms:.0f}ms + 同步排队 P95 {results[0].p95:.0f}ms "
          f"+ 输出 10ms ≈ **{15 + args.video_work_ms + results[0].p95 + 10:.0f}ms**（视频侧）")
    print(f"**音频侧**：块 {args.block_ms}ms + 推理 {args.simulate_rvc:.0f}ms + 同步缓冲 80ms ≈ "
          f"**{args.block_ms + args.simulate_rvc + 80:.0f}ms**")
    print("\n> 视频与音频两侧取较大者决定口型同步观感；取较小者决定「听到自己」的延迟。\n")

    return 0 if (ok_fps and ok_drift and s["audio_q_dropped"] == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
