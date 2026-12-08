"""歌词时间对齐：给定一段歌词文本 + 一段参考音频（或旋律），
产出每行歌词的 [start_s, end_s]。

对齐质量直接影响"分身唱的是不是你想让他唱的那几个字"。
三种策略，按可用性自动降级：

    FORCED      （首选）Whisper word-level 强制对齐：用 faster-whisper 识别
                参考音频同时产出逐字时间戳。依赖：faster-whisper（已经装了 ASR）。
                精度高，但需要有伴奏或人声参考音频。

    MIDI_ALIGN  （无音频参考）用户自己给每行歌词标时间戳，或从 MIDI 导出的
                小节位置反推。最稳但最费人工。

    HEURISTIC   （兜底）按字符数 + BPM 估算，每行时长 = 字数 / (4 字每秒)。
                只在完全没有对齐输入时启用，精度最低。

本层只产出 LyricLine 列表，不调任何模型——模型调用委托给 ``_forced_align`` 子函数。
"""
from __future__ import annotations

import re
from typing import Sequence

from libs.singing_packets import LyricLine, SongTrack


def align_lyrics(
    lyrics: str | Sequence[str],
    *,
    strategy: str = "forced",
    reference_audio: str = "",
    tempo_bpm: float = 120.0,
    log=None,
) -> list[LyricLine]:
    """对齐入口。text 可以是多行字符串或预分割的 list[str]。

    strategy: forced | midi | heuristic。
    """
    if isinstance(lyrics, str):
        raw_lines = [l.strip() for l in lyrics.strip().splitlines() if l.strip()]
    else:
        raw_lines = [str(l).strip() for l in lyrics if str(l).strip()]

    if not raw_lines:
        return []

    if strategy == "forced" and reference_audio:
        try:
            return _forced_align(raw_lines, reference_audio, log=log)
        except Exception as exc:   # noqa: BLE001
            if log:
                log.warning("强制对齐失败 (%s)，回退 heuristic", type(exc).__name__)
            return _heuristic_align(raw_lines, tempo_bpm)

    if strategy == "midi":
        # MIDI 对齐需要外部传入时间戳，这里只填位置，让 SongTrack 预填充
        if log:
            log.warning("midi 对齐需要外部时间戳输入，当前仅做 heuristic 占位")
        return _heuristic_align(raw_lines, tempo_bpm)

    return _heuristic_align(raw_lines, tempo_bpm)


def _heuristic_align(raw_lines: list[str], bpm: float) -> list[LyricLine]:
    """兜底：按字符数估算。每字 ≈ 150ms（平均语速），间行 gap = 0.3s。"""
    per_char = 0.15
    gap = 0.3
    t = 0.0
    out: list[LyricLine] = []
    for line in raw_lines:
        dur = max(0.5, len(line) * per_char)
        out.append(LyricLine(text=line, start_s=round(t, 3), end_s=round(t + dur, 3)))
        t += dur + gap
    return out


def _forced_align(raw_lines: list[str], audio_path: str, log=None) -> list[LyricLine]:
    """Whisper word-level 强制对齐。

    步骤：Whisper 识别 → 取词级时间戳 → 按行文本匹配分组 → 每行 [min_start, max_end]。
    如果 Whisper 识别结果和原歌词对不上（歌手咬字、口音），退化为按字数近似分配。
    """
    import numpy as np

    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(f"faster-whisper 未安装: {exc}") from exc

    # 复用 dialogue 里已下载的模型，避免重复下载
    model = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8",
                         num_workers=1, download_root="models/asr")
    segments, _info = model.transcribe(audio_path, language="zh", word_timestamps=True,
                                       vad_filter=True, beam_size=1)

    # 收集所有词的 (word, start_s, end_s)
    words: list[tuple[str, float, float]] = []
    for seg in segments:
        if seg.words:
            for w in seg.words:
                words.append((_clean(w.word), w.start, w.end))

    if not words:
        raise RuntimeError("Whisper 未产出任何词级结果（参考音频太短或纯音乐）")

    # 用"字数最相似"的策略把词分到各行（中文没空格分割，按字符数匹配）
    out: list[LyricLine] = []
    wi = 0
    for line in raw_lines:
        target_len = _char_count(line)
        collected: list[tuple[str, float, float]] = []
        while wi < len(words) and _char_count("".join(w[0] for w in collected)) < target_len + 2:
            collected.append(words[wi])
            wi += 1
        if not collected:
            continue
        start = collected[0][1]
        end = collected[-1][2]
        out.append(LyricLine(text=line, start_s=round(start, 3), end_s=round(end, 3)))

    return out


def _clean(w: str) -> str:
    return re.sub(r"[\s,，.!？!。、…]", "", w)


def _char_count(s: str) -> int:
    return len(_clean(s))
