"""麦克风采集服务：48kHz mono → 有界块队列。

与视频分离成独立进程，避免 GIL 与 CUDA 抢占；PortAudio 回调里只做拷贝，
真正的变声在 audio_service 里做。

双模式分叉
----------
MIRROR：raw_audio → audio(RVC)
AVATAR：raw_audio → dialogue(ASR) —— 此时麦克风只用于"采集提问"，
        不进 TTS 输出链路。这是防止"分身听到自己说话"的关键：
        TTS 的输出走 converted_audio，与 raw_audio 物理隔离。
"""
from __future__ import annotations

import queue

import numpy as np

from libs.packets import AudioPacket, now_ns
from services.base import BaseService


class AudioCaptureService(BaseService):
    name = "audio_in"

    def setup(self) -> None:
        import sounddevice as sd

        a = self.cfg.audio
        self.sr = a.sample_rate
        # AVATAR 下 ASR 只需要 16k，直接在驱动层降采样可省掉下游一次重采样
        self._out_sr = self.sr
        self.block = int(self.sr * a.block_ms / 1000)
        self.out = self.queues["raw_audio"]
        self._seq = 0

        # 回调线程里不能做重活，直接塞进普通阻塞队列，由 step() 搬运到有界队列
        self._staging: queue.Queue = queue.Queue(maxsize=32)

        def cb(indata, frames, time_info, status):  # noqa: ANN001
            if status:
                self.log.debug("audio status: %s", status)
            try:
                self._staging.put_nowait((now_ns(), indata.copy()))
            except queue.Full:
                self.metrics.mark_drop()

        self.stream = sd.InputStream(
            device=a.input_device,
            channels=1,
            samplerate=self.sr,
            blocksize=self.block,
            dtype="float32",
            latency="low",
            callback=cb,
        )
        self.stream.start()
        self.log.info("mic open: %s @ %dHz block=%d", a.input_device, self.sr, self.block)

    def step(self) -> None:
        try:
            pts, data = self._staging.get(timeout=0.05)
        except queue.Empty:
            return
        self._seq += 1
        pkt = AudioPacket(
            pts_ns=pts,
            seq=self._seq,
            sample_rate=self.sr,
            channels=1,
            samples=np.ascontiguousarray(data.reshape(-1)),
        )
        if self.out.put(pkt):
            self.metrics.mark_drop()

    def teardown(self) -> None:
        self.stream.stop()
        self.stream.close()
