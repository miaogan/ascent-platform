"""实时变声服务（RVC）。

默认走"薄封装"模式：调用本地 RVC 实时推理接口（rvc-python / RVC-WebUI 的
gui_v1 推理函数），由它负责 hubert 特征 + f0 提取 + index 检索 + 声码器。

为什么不一上来就自己写 RVC 推理链：
  * 实时 RVC 的关键难点是 chunk 拼接与上下文跨界（见下方 cross_fade）
  * 先用成熟实现跑通延迟，再按需替换内部实现，风险最小

延迟控制
  * block_ms 默认 40ms（约 24 帧 @16k 特征帧率），再大主观延迟明显
  * search_index 开/关会影响音色相似度与耗时，先关，跑通后再开
"""
from __future__ import annotations

import numpy as np

from libs.packets import AudioPacket, now_ns
from services.base import BaseService


class AudioService(BaseService):
    name = "audio"

    def setup(self) -> None:
        a = self.cfg.audio
        self.sr = a.sample_rate
        self.enabled = True
        self.in_q = self.queues["raw_audio"]
        self.out_q = self.queues["converted_audio"]
        # A-1 fan-out：同一份音频也送到 converted_audio_mouth，供 avatar 口型驱动消费。
        self.out_q_mouth = self.queues.get("converted_audio_mouth")

        self.model = self._load_rvc(a.rvc_model, a.rvc_index)
        self._prev_tail = np.zeros(0, dtype="float32")  # 跨块上下文，减少咔哒声
        self.log.info("RVC ready: %s pitch=%d", a.rvc_model, a.pitch)

    # ------------------------------------------------------------------ RVC
    def _load_rvc(self, ckpt: str, index: str):
        """返回一个 callable(audio: np.float32[N], sr: int, pitch: int) -> np.float32[M]。"""
        try:
            # 首选：rvc-python 包（仓库 rvc-python，API 见其 README）
            from rvc_python.infer import RVCInference  # type: ignore

            engine = RVCInference(device="cuda:0")
            engine.load_model(ckpt)
            if index and index.endswith(".index"):
                engine.set_index(index)

            def _infer(audio: np.ndarray, sr: int, pitch: int) -> np.ndarray:
                return engine.infer(audio, sr=sr, f0_up_key=pitch)

            return _infer
        except ImportError:
            self.log.warning("rvc_python 未安装，进入 PASSTHROUGH 模式（仅打通链路，不做变声）")
            return lambda audio, sr, pitch: audio

    # ----------------------------------------------------------------- step
    def step(self) -> None:
        if not self.state.is_mirror():
            # 非替身模式：不消费麦克风，把 CPU/GPU 让给 AVATAR 链路。
            # 清空队列，避免切回 MIRROR 时先播一段"陈旧积压"的声音。
            self.in_q.clear()
            self.stop_event.wait(0.05)
            return
        pkt = self.in_q.get(timeout=0.05)
        if pkt is None:
            return
        pitch = self.state.pitch
        muted = self.state.mute
        if muted:
            audio = np.zeros_like(pkt.samples)
        else:
            mix = np.concatenate([self._prev_tail, pkt.samples])
            t0 = now_ns()
            out = self.model(mix, self.sr, int(pitch))
            self.metrics.observe((now_ns() - t0) / 1e6)
            # 丢弃已处理的上下文，只保留尾部 10ms 作为下一块的前缀
            ctx = int(0.01 * self.sr)
            out = np.asarray(out, dtype="float32").reshape(-1)
            if len(out) > len(pkt.samples):
                out = out[-len(pkt.samples):]
            self._prev_tail = mix[-ctx:].copy()
            audio = out

        new_pkt = AudioPacket(
            pts_ns=pkt.pts_ns,
            seq=pkt.seq,
            sample_rate=self.sr,
            channels=1,
            samples=audio,
        )
        if self.out_q.put(new_pkt):
            self.metrics.mark_drop()
        if self.out_q_mouth is not None:
            self.out_q_mouth.put(new_pkt)

    # -------------------------------------------------------------- helpers
    @staticmethod
    def crossfade(prev: np.ndarray, cur: np.ndarray, n: int = 480) -> np.ndarray:
        """相邻块做线性交叉淡化，消除块边界"咔哒"。n=10ms@48k。"""
        if len(prev) < n or len(cur) < n:
            return cur
        ramp = np.linspace(0.0, 1.0, n, dtype="float32")
        head = prev[-n:] * (1 - ramp) + cur[:n] * ramp
        return np.concatenate([head, cur[n:]])
