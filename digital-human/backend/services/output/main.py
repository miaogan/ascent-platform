"""输出服务：视频 → 虚拟摄像头；音频 → 虚拟声卡。

视频使用 pyvirtualcam 的 NV12 格式（避免额外的 RGB 转换开销）。
音频使用 sounddevice 的 RawOutputStream 直写 VB-Audio Cable。
"""
from __future__ import annotations

import numpy as np

from libs.packets import now_ns
from services.base import BaseService


class OutputService(BaseService):
    name = "output"

    def setup(self) -> None:
        import pyvirtualcam
        import sounddevice as sd

        v, a = self.cfg.video, self.cfg.audio
        self.cam = pyvirtualcam.Camera(
            width=v.width, height=v.height, fps=v.fps,
            fmt=pyvirtualcam.PixelFormat.BGR,  # 内部按需转 NV12
            print_fps=False,
        )
        self.log.info("virtual camera: %s", self.cam.device)

        self.audio_out = sd.RawOutputStream(
            device=a.output_device,
            channels=1,
            samplerate=a.sample_rate,
            dtype="float32",
            latency="low",
        )
        self.audio_out.start()

        self.video_in = self.queues["video_ready"]
        self.audio_in = self.queues["audio_ready"]
        self._cur = None
        self._next_ns = 0

    def step(self) -> None:
        # 视频：一次取最新帧，避免旧帧堆积
        vpkt = self.video_in.get_latest()
        # 追平：在下一帧到期前持续输出当前帧，保证 OBS 端帧率稳定
        now = now_ns()
        if vpkt is not None:
            self._cur = vpkt
            self._next_ns = now
        if self._cur is not None and now >= self._next_ns:
            frame = self._cur.data
            h, w = frame.shape[:2]
            if (w, h) != (self.cam.width, self.cam.height):
                import cv2
                frame = cv2.resize(frame, (self.cam.width, self.cam.height), interpolation=cv2.INTER_LINEAR)
            self.cam.send(frame)
            self.metrics.observe(0.0)
            self._next_ns = now + int(1e9 / self.cfg.video.fps)

        # 音频：阻塞写，天然形成主时钟背压
        apkt = self.audio_in.get(timeout=0.0)
        if apkt is not None and apkt.samples is not None:
            self.audio_out.write(np.ascontiguousarray(apkt.samples.reshape(-1, 1)))

    def teardown(self) -> None:
        try:
            self.audio_out.stop()
            self.audio_out.close()
        finally:
            self.cam.close()
