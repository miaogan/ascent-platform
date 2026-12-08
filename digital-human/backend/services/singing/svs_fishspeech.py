"""Fish-Speech / Minimax SVS 引擎——零样本歌声合成。

与 SVC（RVC/so-vits-svc）完全不同的输入：不需要参考干声 + 目标 F0，
只需要"歌词 + MIDI/谱面 + 30s 参考音色音频"。引擎内部自己做 F0 建模。

优点：零训练，音色克隆只需要一段音频。
缺点：开源生态较新（Fish-Speech v1.x 刚成熟），长旋律稳定性不如 SVC。

本引擎是薄封装：调用 Fish-Speech 官方 Python API（``fish_speech.api.FishSpeech``）。
没装就抛 ImportError → engine.build_singing_engine() 降级到 Passthrough。
"""
from __future__ import annotations

from typing import Iterator

import numpy as np

from .engine import BaseSingingEngine, SingingEngineError


class FishSpeechSvsEngine(BaseSingingEngine):
    """Fish-Speech / Minimax SVS 引擎占位实现。

    真正上线时：从 ``fish_speech.api`` 导入 ``FishSpeech``，在 ``load`` 里
    实例化，``stream`` 里调 ``model.infer(lyrics, midi, prompt_wav=...)``。
    显存 ~2.5GB（fp16），可以与 Wav2Lip 共存（Wav2Lip 只要 800MB）。
    """

    engine_name = "svs_fishspeech"

    # 推理未接线：stream() 目前只吐静音。
    IMPLEMENTED = False

    def load(self, cfg) -> None:
        try:
            from fish_speech.api import FishSpeech   # noqa: F401 —— 真正导入，占位而已
        except ImportError as exc:
            raise SingingEngineError(f"Fish-Speech 未安装: {exc}") from exc

        prompt_wav = getattr(cfg, "tts_prompt_wav", "")
        if not prompt_wav:
            raise SingingEngineError("SVS 需要 prompt_wav（30s 参考音色音频）")

        self._prompt_wav = prompt_wav
        self._ready = True
        self._hint = ("Fish-Speech 已导入，但 stream() 的推理路径尚未接线，"
                      "输出将是静音。接线：调 FishSpeech.infer(lyrics, midi, "
                      "prompt_wav=...) 并按 40ms 块 yield。")

    def stream(self, segment, lyrics_text, voice_ctx=None) -> Iterator[np.ndarray]:
        """**当前只吐静音**——推理未接线，见 load() 里的 hint。"""
        ctx = voice_ctx or {}
        sr = ctx.get("sample_rate", 48000)
        dur = max(0.2, segment.end_s - segment.start_s)
        n = int(sr * dur)
        step = int(sr * 0.04)
        for i in range(0, n, step):
            yield np.zeros(min(step, n - i), dtype="float32")

    def close(self) -> None:
        self._ready = False
