"""摄像头采集服务。

职责：读帧 → 打 PTS → 投递到 raw_frames（有界 2 帧，满则丢旧）。
不做任何处理，保证采集节奏不被下游拖慢。
"""
from __future__ import annotations

from libs.packets import VideoPacket, now_ns
from services.base import BaseService


class CaptureService(BaseService):
    name = "capture"

    def setup(self) -> None:
        import cv2

        v = self.cfg.video
        # Windows 下优先 DSHOW，延迟明显低于默认 MSMF
        backend = getattr(cv2, "CAP_DSHOW", 0)
        self.cap = cv2.VideoCapture(v.source, backend) if hasattr(cv2, "CAP_DSHOW") else cv2.VideoCapture(v.source)
        if not self.cap.isOpened():
            raise RuntimeError(f"无法打开摄像头 source={v.source}")
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, v.width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, v.height)
        self.cap.set(cv2.CAP_PROP_FPS, v.fps)
        # 缓冲置 1，减少驱动侧排队延迟
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.out = self.queues["raw_frames"]
        self.frame_id = 0
        self.log.info("camera %s opened -> %dx%d@%d",
                      v.source, int(self.cap.get(3)), int(self.cap.get(4)), v.fps)

    def step(self) -> None:
        ok, frame = self.cap.read()
        if not ok:
            self.log.warning("read failed, retrying")
            return
        self.frame_id += 1
        pkt = VideoPacket(
            pts_ns=now_ns(),
            frame_id=self.frame_id,
            width=frame.shape[1],
            height=frame.shape[0],
            format="BGR",
            data=frame,
        )
        dropped = self.out.put(pkt)
        if dropped:
            self.metrics.mark_drop(dropped)
        self.metrics.observe(0.0)

    def teardown(self) -> None:
        self.cap.release()
