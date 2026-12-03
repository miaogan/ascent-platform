"""视频处理服务：Detect/Align → Swap → (Enhance) → Paste。

单脸模式：取面积最大的一张脸；未检测到人脸时透传原帧
（保证推流画面不断流，比"黑屏/冻结"更友好，也更便于调试）。
"""
from __future__ import annotations

from libs.packets import now_ns
from services.base import BaseService


class VideoService(BaseService):
    name = "video"

    # ---------------------------------------------------------------- setup
    def setup(self) -> None:
        import insightface
        from insightface.app import FaceAnalysis

        v = self.cfg.video
        # 单脸场景把 det_size 设小一点可明显降低检测耗时
        self.analyzer = FaceAnalysis(
            name="buffalo_l",
            root=v.face_model.rsplit("/", 1)[0] if "/" in v.face_model else "models/face",
            providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
            allowed_modules=["detection", "recognition", "landmark_2d_106"],
        )
        self.analyzer.prepare(ctx_id=0, det_size=(320, 320))

        # 换脸权重（inswapper_128.onnx）官方声明仅限非商业研究、无公开直链，
        # 所以它经常是"最后才到位"的那一个。缺了就跑直通模式：
        # 画面照常推流，能先把音频链路/RVC 跑通，不用干等这一份权重。
        # 但必须**明确说出来**，否则画面里是别人的脸，日志却显示 "video ready"。
        self.swapper = None
        self._swap_warned = False
        try:
            import os
            if not os.path.isfile(v.swapper):
                self.log.warning(
                    "换脸权重缺失：%s → 走直通模式（画面不做换脸，其余链路照常）。"
                    "需要换脸请把权重放到该路径后重启", v.swapper)
            else:
                self.swapper = insightface.model_zoo.get_model(
                    v.swapper, providers=["CUDAExecutionProvider"])
        except Exception as e:                                     # noqa: BLE001
            self.log.warning("换脸模型加载失败（%s）→ 走直通模式", e)

        self.enhancer = self._build_enhancer(v.enhancer)

        # 源脸特征：M2 阶段由离线脚本预先导出，避免每帧重复提取
        import numpy as np
        self.source_face = np.load("data/consent/source_face.npy")

        self.in_q = self.queues["raw_frames"]
        self.out_q = self.queues["swapped_frames"]
        self._swap_failures = 0
        self.log.info("video pipeline ready (换脸=%s enhancer=%s)",
                      "on" if self.swapper is not None else "直通(未换脸)", v.enhancer)

    def _build_enhancer(self, name: str):
        if name == "none":
            return None
        # 增强会显著拖慢帧率，建议仅在录制场景启用
        if name == "gfpgan":
            from gfpgan import GFPGANer
            return GFPGANer(model_path="models/enhancer/GFPGANv1.4.pth", upscale=1, arch="clean", bg_upsampler=None)
        if name == "codeformer":
            import torch
            from basicsr.utils.registry import ARCH_REGISTRY
            net = ARCH_REGISTRY.get("CodeFormer")(
                dim_embd=512, codebook_size=1024, n_head=8, n_layers=9,
                connect_list=["32", "64", "128", "256"],
            ).to("cuda").eval()
            net.load_state_dict(torch.load("models/enhancer/codeformer.pth")["params_ema"])
            return net
        raise ValueError(name)

    # ----------------------------------------------------------------- step
    def step(self) -> None:
        pkt = self.in_q.get(timeout=0.05)
        if pkt is None:
            return

        frame = pkt.data
        pkt.touch("detect")
        faces = self.analyzer.get(frame)
        pkt.touch("detect_done")
        self.metrics.observe(pkt.stage_latency_ms("detect", "detect_done"))

        if faces and self.swapper is not None:
            face = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
            pkt.touch("swap")
            try:
                frame = self.swapper.get(frame, face, self.source_face, paste_back=True)
            except Exception as e:                                 # noqa: BLE001
                # 只报一次完整堆栈，之后计数。原来这里是每帧 log.exception：
                # 30fps 下若持续失败，每秒刷 30 条堆栈，日志被淹、性能也被拖垮，
                # 真正有用的第一条反而找不到了。
                self._swap_failures += 1
                if not self._swap_warned:
                    self._swap_warned = True
                    self.log.exception("swap failed, passthrough（后续失败只计数）")
                elif self._swap_failures % 100 == 0:
                    self.log.warning("swap 累计失败 %d 次，最近一次: %s",
                                     self._swap_failures, e)
            pkt.touch("swap_done")
            self.metrics.observe(pkt.stage_latency_ms("swap", "swap_done"))

        if self.enhancer is not None:
            pkt.touch("enhance")
            frame = self._enhance(frame)
            pkt.touch("enhance_done")

        pkt.data = frame
        pkt.pts_ns = now_ns()  # 出处理管线时刻
        if self.out_q.put(pkt):
            self.metrics.mark_drop()

    def _enhance(self, frame):
        import numpy as np
        _, _, out = self.enhancer.enhance(frame, has_aligned=False, only_center_face=True, paste_back=True)
        return out if out is not None else frame
