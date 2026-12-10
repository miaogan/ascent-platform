"""SingingService：仿声纹唱歌引擎进程。

这是 SINGING 模式的主入口，与 AVATAR 的 DialogueService 同层级。

定位
----
SingingService 只做"把歌词 + 旋律变成音频"——**不负责嘴型驱动，也不负责播放**。
这两件事由下游已有的 avatar + sync + output 服务完成。这样唱歌和说话共享
同一套视频渲染管线（口型驱动 / 出画 / 同步 / 虚拟声卡），避免重造轮子。

输入/输出
---------
    输入（队列）：无直接入队——歌词/旋律通过控制面 set_song 命令注入。
    输出（队列）：singing_audio → sync（sync 再分发给 output 和 avatar）
                  注：sync 目前只读 converted_audio，singing_audio 需要 sync 扩展
                  （见 services/sync/main.py 的 TODO: singing 模式切换）。

模式
----
    SINGING 模式：纯合成（歌词→引擎→音频→出画）。不进麦克风链路。
    DUET  模式：同时合成 + 接收麦克风变声。两路音频在 sync 里混音（或简单叠加）。
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Iterator

import numpy as np

from libs.mode import Mode, SingingState, VoiceSource
from libs.packets import AudioPacket, now_ns
from libs.singing_packets import MelodySegment, SongTrack
from services.base import BaseService
from services.singing.engine import BaseSingingEngine, build_singing_engine

# RVC 推理只认这三个 F0 方法（third_party 的 infer/vc/pipeline.py 会
# `raise ValueError(f"Unsupported F0 method: ...")`）。
# 配置示例曾写 `rmvpe_sing | harvest | crepe`——三个候选值全部无效，
# 只是当时 voice_ctx 没传这个键、引擎走默认 rmvpe，所以问题没暴露。
RVC_F0_METHODS = ("pm", "rmvpe", "fcpe")


@dataclass
class SongJob:
    """一次完整的合成任务——可以是整首歌，也可以是一个段落。"""

    job_id: int
    track: SongTrack
    state: str = SingingState.IDLE
    # DUET 场景：用户唱的段落要跳过（audio_in 进来的是用户自己的 RVC）
    skip_segments: set[int] = field(default_factory=set)
    voice_source: str = VoiceSource.SVC_SING.value
    t_submit_ns: int = field(default_factory=now_ns)
    t_done_ns: int | None = None
    error: str = ""

    def duration_ms(self) -> float:
        end = self.t_done_ns or now_ns()
        return (end - self.t_submit_ns) / 1e6


class SingingService(BaseService):
    name = "singing"

    def setup(self) -> None:
        c = self.cfg
        self.enabled = True
        # 输出队列：默认走 converted_audio（与 dialogue / audio 共用），
        # 或 singing_audio（sync 要扩展才能同时读两路）。
        out_q_name = getattr(c.singing, "out_queue", "converted_audio")
        self.out_q = self.queues[out_q_name]
        # A-1 fan-out：auto_lipsync=True 时也送到 converted_audio_mouth（avatar 驱动口型）。
        self.out_q_mouth = self.queues.get("converted_audio_mouth") \
            if getattr(c.singing, "auto_lipsync", True) else None

        # 引擎
        self._engine: BaseSingingEngine = build_singing_engine(c.singing, self.log)

        # 队列
        self._job_in: queue.Queue = queue.Queue(maxsize=2)      # 控制面 → worker
        self._job_out: queue.Queue = queue.Queue(maxsize=16)    # worker → 主线程
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._job_seq = 0
        self._current: SongJob | None = None

        # 可选：DUET 模式下"人唱"段需要把麦克风 RVC 的音频透传到输出
        #       此时 in_q 指向 raw_audio（MIRROR 链路已在跑），
        #       SingingService 只消费"分身段"的合成结果。
        self._duet_in = self.queues.get("raw_audio")

        # 跨进程命令队列：控制面（supervisor）拿不到本进程实例，只能把
        # submit_song / stop_song 投到这条队列，本进程在 step() 里自取执行。
        # 独立运行（无 supervisor）时为 None，_poll_commands 直接空转。
        self.cmd_q = (self.shared.get("cmds") or {}).get("singing")

        self._start_worker()
        self.log.info("singing ready: engine=%s ready=%s", self._engine.engine_name, self._engine.ready)

    # ---------------------------------------------------------------- worker
    def _start_worker(self) -> None:
        self._worker = threading.Thread(target=self._worker_loop, name="singing-worker",
                                        daemon=True)
        self._worker.start()

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job: SongJob = self._job_in.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._run_job(job)
            except Exception as exc:   # noqa: BLE001
                job.state = SingingState.FAILED
                job.error = f"{type(exc).__name__}: {exc}"
                job.t_done_ns = now_ns()
                self.log.exception("singing job %d failed", job.job_id)
                self._safe_out(("job_end", job))

    def _run_job(self, job: SongJob) -> None:
        if not self._engine.ready:
            job.state = SingingState.FAILED
            job.error = f"engine={self._engine.engine_name} 未就绪: {self._engine.hint}"
            job.t_done_ns = now_ns()
            self._safe_out(("job_end", job))
            return

        errs = job.track.validate()
        if errs:
            job.state = SingingState.FAILED
            job.error = "; ".join(errs)
            job.t_done_ns = now_ns()
            self._safe_out(("job_end", job))
            return

        job.state = SingingState.PREPARING
        self._safe_out(("progress", job))

        sr = self.cfg.audio.sample_rate
        singing_cfg = self.cfg.singing
        # f0_method 必须在白名单里：传无效值会让 RVC 推理直接抛 ValueError。
        # 旧配置里的 rmvpe_sing 就属于这种情况，这里兜底成 rmvpe 并告警。
        f0_method = getattr(singing_cfg, "f0_method", "rmvpe")
        if f0_method not in RVC_F0_METHODS:
            self.log.warning(
                "singing.f0_method=%s 不被 RVC 支持（只认 %s）→ 回落 rmvpe",
                f0_method, "/".join(RVC_F0_METHODS),
            )
            f0_method = "rmvpe"
        voice_ctx = {
            "sample_rate": sr,
            "pitch": getattr(singing_cfg, "pitch", 0),
            # 以下四个键 RVC 引擎都会读（svc_rvc_sing.py 的 ctx.get）。
            # 以前只有 pitch 被传进来，其余走引擎默认值——配置项等于没用。
            "f0_method": f0_method,
            "index_rate": float(getattr(singing_cfg, "index_rate", 0.75)),
            "rms_mix_rate": float(getattr(singing_cfg, "rms_mix_rate", 1.0)),
            "protect": float(getattr(singing_cfg, "protect", 0.33)),
            "source_dry_path": job.track.source_dry_path,
            "accompaniment_path": job.track.accompaniment_path,
        }

        # 逐段合成 + 流式写出音频包
        seq = 0
        for i, seg in enumerate(job.track.melody):
            if self._cancel.is_set() or self._stop.is_set():
                job.state = SingingState.STOPPED
                break
            if i in job.skip_segments:
                continue   # DUET：用户段跳过，让 raw_audio(RVC) 那边接管

            # 找对应该段的歌词（按时间最近匹配）
            lyrics_for_seg = self._match_lyrics(job.track, seg)

            job.state = SingingState.SYNTHESIZING
            self._safe_out(("progress", job))

            try:
                for block in self._engine.stream(seg, lyrics_for_seg, voice_ctx):
                    if self._cancel.is_set() or self._stop.is_set():
                        break
                    arr = np.asarray(block, dtype="float32").reshape(-1)
                    if arr.size == 0:
                        continue
                    seq += 1
                    pkt = AudioPacket(
                        pts_ns=now_ns(), seq=seq, sample_rate=sr,
                        channels=1, samples=arr,
                    )
                    if not self.out_q.put(pkt):
                        self.metrics.mark_drop()
                    if self.out_q_mouth is not None:
                        self.out_q_mouth.put(pkt)
            except Exception as exc:   # noqa: BLE001
                self.log.exception("segment %d 合成失败: %s", i, exc)
                job.error = str(exc)
                continue

        job.state = SingingState.DONE if not job.error or self._cancel.is_set() else SingingState.FAILED
        job.t_done_ns = now_ns()
        self._safe_out(("job_end", job))

    @staticmethod
    def _match_lyrics(track: SongTrack, seg: MelodySegment) -> str:
        """按时间最近匹配歌词段——简化版。"""
        for line in track.lyrics:
            if line.start_s <= seg.start_s <= line.end_s or seg.start_s <= line.end_s <= seg.end_s:
                return line.text
        return ""

    def _safe_out(self, item) -> None:
        try:
            self._job_out.put_nowait(item)
        except queue.Full:
            try:
                self._job_out.get_nowait()
                self._job_out.put_nowait(item)
            except (queue.Empty, queue.Full):
                pass

    # ---------------------------------------------------------------- 控制面入口
    def submit_song(self, track: SongTrack, skip_segments: set[int] | None = None) -> int:
        """控制面调用：提交一首歌/一段段落。返回 job_id。"""
        # 清掉上一次 stop_song 留下的取消标记——否则新任务一进 _run_job
        # 就被判 STOPPED，等于"停过一次之后再也唱不了"。
        self._cancel.clear()
        self._job_seq += 1
        job = SongJob(
            job_id=self._job_seq,
            track=track,
            skip_segments=skip_segments or set(),
        )
        self._current = job
        try:
            self._job_in.put_nowait(job)
            self.log.info("singing submit job %d (track=%s melody=%d lyrics=%d)",
                          job.job_id, track.title, len(track.melody), len(track.lyrics))
            return job.job_id
        except queue.Full:
            self.log.warning("singing job 队列已满，丢弃")
            self._current = None
            return 0

    def cancel_current(self) -> None:
        if self._current is not None:
            self._cancel.set()
            self.log.info("cancel singing job %d", self._current.job_id)
            self._current = None

    # ---------------------------------------------------------- 跨进程命令
    def _poll_commands(self) -> None:
        """从命令队列取控制面投递的 submit_song / stop_song 并落到实例方法。

        与 supervisor._delegate_singing 是同一条链的两端：那端 put，
        这端 get。命令形状 ``{"cmd": str, "payload": dict}``。
        """
        q = getattr(self, "cmd_q", None)
        if q is None:
            return
        while True:
            msg = q.get(timeout=0.0)
            if msg is None:
                return
            cmd = (msg or {}).get("cmd", "")
            payload = (msg or {}).get("payload") or {}
            try:
                if cmd == "submit_song":
                    self.submit_song(
                        self._track_from_payload(payload),
                        skip_segments=set(payload.get("skip_segments") or ()),
                    )
                elif cmd == "stop_song":
                    self.cancel_current()
                else:
                    self.log.warning("singing 收到未知命令 %r，忽略", cmd)
            except Exception:   # noqa: BLE001 —— 一条坏命令不能拖垮 step
                self.log.exception("singing 命令 %s 执行失败", cmd)

    @staticmethod
    def _track_from_payload(payload: dict) -> SongTrack:
        """把控制面 payload 还原成 SongTrack：接受 dict 或已是 SongTrack 的对象。"""
        track = payload.get("track", payload)
        if isinstance(track, SongTrack):
            return track
        return SongTrack.from_dict(track)

    # ----------------------------------------------------------------- step
    def step(self) -> None:
        # 命令不因模式而丢：先取命令（submit_song 可能在切到 SINGING 前就投递了）
        self._poll_commands()

        mode = self.state.mode
        if mode not in (Mode.SINGING, Mode.DUET):
            self.cancel_current()
            self._drain_queues()
            return

        self._poll_worker()

        # DUET：需要把麦克风 RVC 的音频也合进来——暂留口
        # 实装时这里会轮询 _duet_in，与 engine 输出叠加后再写 out_q

    def _poll_worker(self) -> None:
        while True:
            try:
                kind, job = self._job_out.get_nowait()
            except queue.Empty:
                return
            if kind == "job_end":
                if self._current is not None and job.job_id == self._current.job_id:
                    self._current = None
                self.metrics.observe(job.duration_ms())
                self.log.info("singing job %d %s (%.0fms)", job.job_id, job.state, job.duration_ms())

    def _drain_queues(self) -> None:
        # 切模式时清掉队列里可能残留的 singing 音频包，避免串台
        pass   # 目前用 converted_audio，sync 那边会切 mode 时清队列

    # ------------------------------------------------------------------ 生命周期
    def teardown(self) -> None:
        self._stop.set()
        self._cancel.set()
        if self._engine is not None:
            try:
                self._engine.close()
            except Exception:   # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 观测
    def stats(self) -> dict:
        return {
            "jobs_submitted": self._job_seq,
            "current": self._current.job_id if self._current else None,
            "current_state": self._current.state if self._current else None,
            "engine": self._engine.engine_name if self._engine else None,
            "engine_ready": self._engine.ready if self._engine else False,
            "latency_p95_ms": round(self.metrics.p95, 1),
        }
