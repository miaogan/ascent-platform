# -*- coding: utf-8 -*-
"""批量音频质检 + 自动切分：把手机录的原始素材筛成能喂 RVC 的干净干声。

为什么必须先做这一步
--------------------
SOP 里写得很直白：10 分钟素材里只有 5–7 分钟能用。问题在于**这 5–7 分钟
不是靠听出来的，是靠量出来的**——你不可能把 45 分钟录音从头听到尾，
更不可能凭耳朵判断"底噪是不是被学成音色的一部分"。

RVC 会把录音里**所有**稳定出现的成分学进模型：空调声、混响、削顶的爆音、
关门声。所以这些必须在训练前暴露出来，而不是训完发现"声音永远在桶里"
再回头重录——重录一次就是一个下午。

它做五件事
----------
1. **信噪比**：用静音段估底噪、用人声段估电平，给出可比的 SNR 估计
2. **爆音**：逐采样找削顶（波形顶到满幅），给出时间位置——不可修复，只能删
3. **静音段**：量化停顿占比与最长停顿，既是时长统计也是自动切分的依据
4. **音量一致性**：2 秒块内人声电平中位数的离散度，抓"人走动导致增益忽大忽小"
   （不用 1 秒 RMS 平滑：单段正常语音也能到 5 dB 以上，会误报）
5. **自动切分**：按 SOP 要求的 0.5–1 秒句间停顿切成句子片段，剔除
   含削顶的片段，只把干净片段计入可用时长

另外顺手抓两个 SOP 点名的坑：**8kHz 窄带**（微信语音）和**突然的响动**
（关门、狗叫）——后者会和拍手切点混在一起，所以只报时间位置不替你判断。

用法
----
    # 只质检不改文件（默认递归扫描目录）
    python scripts/audit_audio.py data/raw/voice

    # 单个文件
    python scripts/audit_audio.py data/raw/voice/take1.m4a

    # 质检 + 切分落盘（此时才会写文件）
    python scripts/audit_audio.py data/raw/voice --split-out data/voices/me/segments

    # 机器可读报告
    python scripts/audit_audio.py data/raw/voice --json /tmp/audit.json

信噪比估计的前提
----------------
底噪取自**最安静的 5% 帧**，人声电平取自**最响的 5% 帧**。所以这段录音
必须真的留了静音——SOP 让每段开头拍手、句间停 0.5–1 秒，正好满足。
全程连着说话、没有任何停顿的录音会被**低估** SNR，报告里会标注。

依赖：numpy + soundfile（m4a/aac 走系统 ffmpeg 解码，见 ``_read_audio``）
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

ROOT = Path(__file__).resolve().parents[1]

AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac", ".aiff", ".wma"}
NATIVE_EXTS = {".wav", ".flac", ".ogg", ".mp3", ".aiff"}   # libsndfile 直接能读

# ---- 判定阈值（都能用命令行覆盖；改这里等于改验收标准） -------------------
MIN_SR = 44100            # SOP：源文件别低于 44.1kHz
CLIP_LEVEL = 0.999        # 归一化后接近满幅即视为削顶
CLIP_FAIL_RATIO = 5e-4    # 削顶采样占比超过此值直接判不可用
SNR_FAIL_DB = 15.0        # 低于此值底噪必然被学进音色
SNR_WARN_DB = 25.0
LEVEL_STD_WARN_DB = 6.0   # 1 秒平滑电平的离散度，抓"人走动"
SILENCE_WARN_RATIO = 0.6  # 静音占比过高说明大半是停顿
TRANSIENT_DELTA_DB = 15.0  # 短时能量高出邻域这么多算"突然响动"
TRANSIENT_MAX_S = 0.4     # 只抓短促的；长的是正常说话
TRANSIENT_OVER_SPEECH_DB = 6.0   # 还要比本文件的人声电平高这么多才算
BAND_EDGE_FLOOR_DB = -60.0       # 频谱高于峰值这么多才算"还有能量"
NARROWBAND_FAIL_HZ = 4000.0      # 带宽上限低于此 = 电话/微信窄带，RVC 学不出音色
NARROWBAND_WARN_HZ = 7000.0      # 低于此 = 宽带受限（如 AMR-WB），可用但打折
DIGITAL_SILENCE_DB = -100.0      # 底噪低于此说明是数字静音，不是真实录音环境
VOICE_FLOOR_DB = -55.0           # 低于此的帧一律不算人声，不论底噪多低

FRAME_S = 0.02            # 帧长 20ms
HOP_S = 0.01              # 帧移 10ms

OK, WARN, FAIL = "ok", "warn", "fail"
MARK = {OK: "✅", WARN: "⚠️", FAIL: "❌"}


def db(x: float) -> float:
    """幅度 → dBFS，地板 -120dB 避免 log(0)。"""
    return 20.0 * math.log10(max(float(x), 1e-6))


def from_db(v: float) -> float:
    return 10.0 ** (v / 20.0)


# ------------------------------------------------------------------ 数据结构
@dataclass
class Segment:
    """一个切出来的句子片段。"""

    index: int
    start_s: float
    end_s: float
    clipped_samples: int = 0
    peak_dbfs: float = 0.0
    rms_dbfs: float = 0.0
    written: str = ""          # 落盘后的相对路径，未切分时为空

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


@dataclass
class FileReport:
    path: str
    name: str = ""
    error: str = ""
    sr: int = 0
    channels: int = 0
    subtype: str = ""
    duration_s: float = 0.0
    peak_dbfs: float = 0.0
    noise_floor_db: float = 0.0
    speech_db: float = 0.0
    snr_db: float = 0.0
    snr_reliable: bool = True
    clipped_samples: int = 0
    clipped_ratio: float = 0.0
    clipped_spans: list[tuple[float, float]] = field(default_factory=list)
    silence_ratio: float = 0.0
    longest_silence_s: float = 0.0
    level_std_db: float = 0.0
    band_edge_hz: float = 0.0
    hf8_db: float = -120.0
    transients: list[tuple[float, float]] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    usable_s: float = 0.0
    issues: list[tuple[str, str]] = field(default_factory=list)

    def add(self, level: str, msg: str) -> None:
        self.issues.append((level, msg))

    @property
    def verdict(self) -> str:
        levels = {lv for lv, _ in self.issues}
        if FAIL in levels:
            return FAIL
        return WARN if WARN in levels else OK


# ------------------------------------------------------------------ 读音频
def _read_audio(path: Path) -> tuple[np.ndarray, int, str]:
    """返回 (float32 [n, ch], sr, subtype)。

    libsndfile 读不了的容器（m4a/aac/wma）走 ffmpeg 解成临时 wav 再读，
    读完即删——原始文件永不改动（SOP 第 12 条：原始文件永久保留）。
    """
    import soundfile as sf

    if path.suffix.lower() in NATIVE_EXTS:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        info = sf.info(str(path))
        return data, sr, str(info.subtype)

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            f"{path.suffix} 需要 ffmpeg 解码，但系统里找不到 ffmpeg。"
            "请先装 ffmpeg，或把文件转成 wav 再审计。"
        )
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "decoded.wav"
        proc = subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(path), "-c:a", "pcm_s16le", str(wav)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0 or not wav.is_file():
            # ffmpeg 的 stderr 有多行，只留最后一条真正的原因
            lines = [ln.strip() for ln in proc.stderr.splitlines() if ln.strip()]
            reason = next((ln for ln in reversed(lines) if "Error" in ln or "error" in ln),
                          lines[-1] if lines else "未知错误")
            raise RuntimeError(f"ffmpeg 解码失败：{reason[:160]}")
        data, sr = sf.read(str(wav), dtype="float32", always_2d=True)
    return data, sr, "PCM_16(ffmpeg)"


# ------------------------------------------------------------------ 指标
def frame_dbfs(mono: np.ndarray, sr: int) -> np.ndarray:
    """逐帧 RMS（dBFS）。帧长 20ms、帧移 10ms。

    用平方的累加和做滑窗，内存 O(n)——45 分钟 48kHz 素材约 27 万帧，
    直接铺索引矩阵会吃掉 2GB。
    """
    frame = max(1, int(sr * FRAME_S))
    hop = max(1, int(sr * HOP_S))
    if mono.size < frame:
        mono = np.pad(mono, (0, frame - mono.size))
    csum = np.concatenate(([0.0], np.cumsum(mono.astype(np.float64) ** 2)))
    starts = np.arange(0, mono.size - frame + 1, hop)
    energy = (csum[starts + frame] - csum[starts]) / frame
    return 10.0 * np.log10(np.maximum(energy, 1e-12))


def clipped_spans(raw: np.ndarray, sr: int, min_run: int = 2, merge_gap_s: float = 0.25) -> tuple[int, list[tuple[float, float]]]:
    """找削顶采样（任一声道顶到满幅）。返回 (总削顶采样数, 时间区间列表)。

    必须在**下混之前**按原始声道判断——多声道平均会把削顶摊平，
    峰值反而看起来正常，这是最容易漏掉爆音的地方。

    相邻区间会合并：削顶的正弦波在过零点处断开，不合并的话同一段爆音
    会被报成几十个"位置"，全是同一个时间点。
    """
    hit = np.any(np.abs(raw) >= CLIP_LEVEL, axis=1)
    total = int(hit.sum())
    if total == 0:
        return 0, []
    edges = np.flatnonzero(np.diff(np.concatenate(([0], hit.view(np.int8), [0]))))
    raw_spans: list[tuple[float, float]] = []
    for start, end in zip(edges[0::2], edges[1::2]):
        if end - start >= min_run:
            raw_spans.append((start / sr, end / sr))
    if not raw_spans:
        return total, []
    merged: list[tuple[float, float]] = [raw_spans[0]]
    for a, b in raw_spans[1:]:
        last_a, last_b = merged[-1]
        if a - last_b <= merge_gap_s:
            merged[-1] = (last_a, b)
        else:
            merged.append((a, b))
    return total, merged


def voiced_threshold(fdb: np.ndarray) -> float:
    """判定"这一帧有人声"的门限：底噪 + 6dB，但不高于 VOICE_FLOOR_DB。

    绝对下限是必需的。TTS 素材和做了降噪门限的手机录音，底噪是数字静音
    （-120dB），只按"底噪 + 6dB"算的话 -88dB 的极弱信号也成了人声——
    结果是停顿识别不出来（15 秒素材只切出 3 段）、音量统计被假人声拉爆。
    """
    floor = float(np.percentile(fdb, 5)) if fdb.size else -120.0
    return max(floor + 6.0, VOICE_FLOOR_DB)


def silence_stats(fdb: np.ndarray, threshold_db: float) -> tuple[float, float]:
    """静音占比与最长静音时长。"""
    quiet = fdb < threshold_db
    ratio = float(quiet.mean()) if fdb.size else 0.0
    longest = 0
    run = 0
    for q in quiet:
        run = run + 1 if q else 0
        longest = max(longest, run)
    return ratio, longest * HOP_S


def level_std(fdb: np.ndarray, threshold_db: float) -> float:
    """块间电平离散度（dB），抓"人走动导致增益忽大忽小"。

    每 2 秒一块，取块内**有声帧的中位数**，再看各块中位数的离散度。

    为什么不用 1 秒 RMS 平滑：实测单段真实语音的平滑电平离散度能到 5.4dB
    （音节起伏 + 句间停顿本来就会拉大它），贴着 6dB 阈值容易误报；换成
    2 秒块中位数后单段语音只有 0–2.1dB，而把几段不同来源的录音拼在一起
    仍能测出明显差异——那种情况确实该报，训练会抖。

    有声帧不足半块的块丢弃；不足两块时不给结论（返回 0）。
    """
    if fdb.size < int(2.0 / HOP_S):
        return 0.0
    voiced = fdb > threshold_db
    block = int(2.0 / HOP_S)
    medians: list[float] = []
    for i in range(0, fdb.size, block):
        window = voiced[i:i + block]
        # 只统计有声占一半以上的块：只有零星几个弱音节的块，中位数会被
        # 拉到接近底噪，那是停顿不是"音量变了"
        if window.size >= block // 2 and window.sum() >= window.size // 2:
            medians.append(float(np.median(fdb[i:i + block][window])))
    if len(medians) < 2:
        return 0.0
    return float(np.std(medians))


def spectrum_stats(mono: np.ndarray, sr: int, voiced_mask: np.ndarray) -> tuple[float, float]:
    """返回 (有效带宽上限 Hz, 8kHz 以上能量占比 dB)。

    带宽上限 = 频谱能量仍高于峰值 -60dB 的最高频率，用来抓"高频被砍掉"。

    为什么不用 85% 能量滚降点：实测真实语音的 85% 能量都集中在 500–800Hz
    （语音能量本来就堆在低频），拿它当阈值会把**所有正常录音**判成窄带。
    带宽上限看的是"频谱在哪里断崖式消失"，对自然衰减不敏感、对硬截止敏感：

        真实 TTS 语音（24k/48k）    8.2k – 16.5kHz
        人为低通 3.0k / 3.4k        3.1k / 3.5kHz   ← 微信语音/电话窄带
        人为低通 7.0k（AMR-WB）      7.1kHz
    """
    if sr < 8000 or mono.size < 2048:
        return 0.0, -120.0
    nfft = 2048
    hop = max(1, int(sr * HOP_S))
    # 只取有声帧，最多均匀抽 2000 帧，够稳定且不会在 45 分钟素材上炸内存
    starts = np.flatnonzero(voiced_mask)
    if starts.size == 0:
        starts = np.arange(0, max(1, mono.size - nfft), hop)
    if starts.size > 2000:
        starts = starts[np.linspace(0, starts.size - 1, 2000).astype(int)]
    starts = np.minimum(starts * hop, max(0, mono.size - nfft))
    window = np.hanning(nfft).astype(np.float32)
    acc = np.zeros(nfft // 2 + 1, dtype=np.float64)
    for s in starts:
        chunk = mono[s:s + nfft]
        if chunk.size < nfft:
            chunk = np.pad(chunk, (0, nfft - chunk.size))
        acc += np.abs(np.fft.rfft(chunk * window)) ** 2
    total = acc.sum()
    if total <= 0:
        return 0.0, -120.0
    freqs = np.fft.rfftfreq(nfft, 1.0 / sr)
    # 平滑后再找上限，避免单个频点的噪声决定结果
    smoothed = np.convolve(acc, np.ones(9) / 9, mode="same")
    above = np.flatnonzero(smoothed >= smoothed.max() * 10 ** (BAND_EDGE_FLOOR_DB / 10))
    edge = float(freqs[above.max()]) if above.size else 0.0
    hf = acc[freqs >= 8000.0].sum() / total if (freqs >= 8000.0).any() else 0.0
    return edge, 10.0 * math.log10(max(hf, 1e-12))


def find_transients(fdb: np.ndarray, speech_db: float) -> list[tuple[float, float]]:
    """短促的突然响动：比邻域高 15dB 以上、持续不超过 0.4 秒、且比本文件人声电平高 6dB 以上。

    最后一条是必需的：正常开口说话的起始帧也满足前两条（静音之后突然有声），
    不加这一条会把每句话的开头都报成"突然响动"。关门声和拍手声比人声响，
    正常语音不会。

    只报时间位置不替用户判断——SOP 让每段开头拍手当切点，拍手和关门声
    在能量上很像，机器分不开，得人去听。
    """
    if fdb.size < int(1.0 / HOP_S):
        return []
    win = int(1.0 / HOP_S)
    step = max(1, win // 10)
    pad = np.pad(fdb, (win // 2, win // 2), mode="edge")
    # 邻域中位数在步进网格上算再插值回逐帧：45 分钟素材 27 万帧，
    # 逐帧取中位数要几秒，网格化后是毫秒级
    grid = np.median(sliding_window_view(pad, win)[::step], axis=1)
    local = np.interp(np.arange(fdb.size), np.arange(grid.size) * step, grid)
    hot = (fdb - local) > TRANSIENT_DELTA_DB
    out: list[tuple[float, float]] = []
    edges = np.flatnonzero(np.diff(np.concatenate(([0], hot.view(np.int8), [0]))))
    for start, end in zip(edges[0::2], edges[1::2]):
        dur = (end - start) * HOP_S
        peak = float(fdb[start:end].max())
        if 0 < dur <= TRANSIENT_MAX_S and peak > speech_db + TRANSIENT_OVER_SPEECH_DB:
            out.append((start * HOP_S, peak - float(local[start])))
    return out


# ------------------------------------------------------------------ 切分
def split_segments(
    mono: np.ndarray,
    raw: np.ndarray,
    sr: int,
    fdb: np.ndarray,
    threshold_db: float,
    min_silence_s: float,
    min_len_s: float,
    max_len_s: float,
    pad_s: float,
) -> list[Segment]:
    """按句间停顿切片段。短于 min_len 的丢弃，长于 max_len 的在最安静处再切。"""
    hop = max(1, int(sr * HOP_S))
    voiced = fdb > threshold_db
    if not voiced.any():
        return []

    # 1) 把短于 min_silence 的静音缝补上——句内换气不该切开
    gap_frames = max(1, int(min_silence_s / HOP_S))
    bridged = voiced.copy()
    edges = np.flatnonzero(np.diff(np.concatenate(([0], voiced.view(np.int8), [0]))))
    for gap_start, gap_end in zip(edges[1::2], edges[2::2]):
        if gap_end - gap_start < gap_frames:
            bridged[gap_start:gap_end] = True

    # 2) 取连续有声区间
    runs: list[tuple[int, int]] = []
    edges = np.flatnonzero(np.diff(np.concatenate(([0], bridged.view(np.int8), [0]))))
    for start, end in zip(edges[0::2], edges[1::2]):
        runs.append((int(start), int(end)))

    # 3) 超长片段在边界附近的安静处切开（硬切会把字劈成两半）
    max_frames = max(1, int(max_len_s / HOP_S))
    split_runs: list[tuple[int, int]] = []
    for start, end in runs:
        cur = start
        while end - cur > max_frames:
            lo = cur + int(max_frames * 0.7)
            hi = cur + max_frames
            cut = lo + int(np.argmin(fdb[lo:hi]))
            split_runs.append((cur, cut))
            cur = cut
        split_runs.append((cur, end))

    pad = int(pad_s * sr)
    total = mono.size
    out: list[Segment] = []
    for start_f, end_f in split_runs:
        s = max(0, start_f * hop - pad)
        e = min(total, end_f * hop + int(sr * FRAME_S) + pad)
        dur = (e - s) / sr
        if dur < min_len_s:
            continue
        chunk = raw[s:e]
        clipped = int(np.any(np.abs(chunk) >= CLIP_LEVEL, axis=1).sum())
        seg_mono = mono[s:e]
        out.append(Segment(
            index=len(out),
            start_s=round(s / sr, 3),
            end_s=round(e / sr, 3),
            clipped_samples=clipped,
            peak_dbfs=round(db(np.abs(seg_mono).max()) if seg_mono.size else -120.0, 1),
            rms_dbfs=round(db(np.sqrt(np.mean(seg_mono ** 2))) if seg_mono.size else -120.0, 1),
        ))
    return out


# ------------------------------------------------------------------ 单文件审计
def audit_file(path: Path, args: argparse.Namespace) -> FileReport:
    rep = FileReport(path=str(path), name=path.name)
    try:
        raw, sr, subtype = _read_audio(path)
    except Exception as exc:  # 单个坏文件不该中断整批
        rep.error = str(exc)
        rep.add(FAIL, f"读不了：{exc}")
        return rep

    if raw.size == 0:
        rep.error = "空文件"
        rep.add(FAIL, "文件里没有音频数据")
        return rep

    rep.sr, rep.channels, rep.subtype = sr, raw.shape[1], subtype
    rep.duration_s = raw.shape[0] / sr
    mono = raw.mean(axis=1)
    rep.peak_dbfs = round(db(np.abs(raw).max()), 1)

    # --- 削顶：下混前按原始声道判 ---
    rep.clipped_samples, rep.clipped_spans = clipped_spans(raw, sr)
    rep.clipped_ratio = rep.clipped_samples / raw.shape[0]

    # --- 电平与信噪比 ---
    fdb = frame_dbfs(mono, sr)
    rep.noise_floor_db = round(float(np.percentile(fdb, 5)), 1)
    rep.speech_db = round(float(np.percentile(fdb, 95)), 1)
    rep.snr_db = round(rep.speech_db - rep.noise_floor_db, 1)
    voiced_db = voiced_threshold(fdb)
    rep.snr_reliable = float((fdb < voiced_db).mean()) > 0.05

    rep.silence_ratio, rep.longest_silence_s = silence_stats(fdb, voiced_db)
    rep.level_std_db = round(level_std(fdb, voiced_db), 1)
    rep.band_edge_hz, rep.hf8_db = spectrum_stats(mono, sr, fdb > voiced_db)
    rep.band_edge_hz = round(rep.band_edge_hz, 0)
    rep.hf8_db = round(rep.hf8_db, 1)
    rep.transients = find_transients(fdb, rep.speech_db)

    # --- 切分（只在内存里算；写盘由 --split-out 控制） ---
    rep.segments = split_segments(
        mono, raw, sr, fdb, voiced_db,
        min_silence_s=args.min_silence,
        min_len_s=args.min_len,
        max_len_s=args.max_len,
        pad_s=args.pad,
    )
    clean = [s for s in rep.segments if s.clipped_samples == 0]
    rep.usable_s = sum(s.duration_s for s in clean)

    # --- 判定 ---
    if sr < args.min_sr:
        rep.add(FAIL, f"采样率 {sr}Hz 低于 {args.min_sr}Hz——RVC 学不出音色（SOP 第 8 坑：微信语音是 8kHz 窄带）")
    elif rep.band_edge_hz and rep.band_edge_hz < NARROWBAND_FAIL_HZ:
        rep.add(FAIL, f"有效带宽只有 {rep.band_edge_hz:.0f}Hz——高频被砍掉了，典型是电话或微信语音转码")
    elif rep.band_edge_hz and rep.band_edge_hz < NARROWBAND_WARN_HZ:
        rep.add(WARN, f"有效带宽 {rep.band_edge_hz:.0f}Hz 偏窄（正常录音在 8kHz 以上）——可用但音色细节会打折")
    if rep.clipped_ratio > args.clip_fail_ratio:
        where = "、".join(f"{a:.1f}s" for a, _ in rep.clipped_spans[:5]) or "多处"
        more = f" 等 {len(rep.clipped_spans)} 处" if len(rep.clipped_spans) > 5 else ""
        rep.add(FAIL, f"爆音 {rep.clipped_samples} 个采样（{rep.clipped_ratio:.3%}，位置 {where}{more}）——削顶不可修复，只能删")
    elif rep.clipped_samples:
        rep.add(WARN, f"有 {rep.clipped_samples} 个削顶采样，比例很低，但切出来的片段已剔除含削顶的部分")
    if rep.noise_floor_db < DIGITAL_SILENCE_DB:
        rep.add(WARN, f"底噪 {rep.noise_floor_db:.0f}dB 是数字静音——这不是真实录音环境，SNR 不代表实际信噪比")
    elif not rep.snr_reliable:
        rep.add(WARN, "几乎没有静音段，SNR 是低估的——全程连着说话时底噪估不准")
    elif rep.snr_db < args.snr_fail:
        rep.add(FAIL, f"信噪比只有 {rep.snr_db:.1f}dB（< {args.snr_fail:.0f}dB）——底噪必然被学成音色的一部分")
    elif rep.snr_db < args.snr_warn:
        rep.add(WARN, f"信噪比 {rep.snr_db:.1f}dB 偏低，建议关空调/风扇重录（SOP 第 10 坑）")
    if rep.level_std_db > args.level_std_warn:
        rep.add(WARN, f"音量忽大忽小（2 秒块电平离散 {rep.level_std_db:.1f}dB）——训练会抖，录的时候别走动；拼接不同来源的录音也会这样")
    if rep.silence_ratio > args.silence_warn:
        rep.add(WARN, f"静音占 {rep.silence_ratio:.0%}——大半是停顿，实际人声比时长少得多")
    if rep.transients:
        where = "、".join(f"{t:.1f}s" for t, _ in rep.transients[:6])
        rep.add(WARN, f"{len(rep.transients)} 处突然响动（{where}）——拍手是切点，关门/狗叫要删，得人工听一下")
    if not rep.segments:
        rep.add(FAIL, "切不出任何有效片段——整段都是静音或低于最小长度")
    return rep


# ------------------------------------------------------------------ 输出
def fmt_mmss(sec: float) -> str:
    m, s = divmod(sec, 60)
    return f"{int(m)}:{s:04.1f}"


def print_report(rep: FileReport) -> None:
    head = f"{MARK[rep.verdict]} {rep.name}"
    if rep.error:
        print(f"\n{head}\n    {rep.error}")
        return
    print(f"\n{head}")
    print(f"    {rep.sr}Hz / {rep.channels}ch / {rep.subtype} / {fmt_mmss(rep.duration_s)}"
          f" | 峰值 {rep.peak_dbfs:.1f}dBFS")
    print(f"    底噪 {rep.noise_floor_db:.1f}dB · 人声 {rep.speech_db:.1f}dB · "
          f"SNR {rep.snr_db:.1f}dB{'（低估）' if not rep.snr_reliable else ''}")
    print(f"    静音 {rep.silence_ratio:.0%}（最长 {rep.longest_silence_s:.1f}s）· "
          f"电平离散 {rep.level_std_db:.1f}dB · 带宽上限 {rep.band_edge_hz:.0f}Hz")
    print(f"    片段 {len(rep.segments)} 个 · 可用 {fmt_mmss(rep.usable_s)}"
          f" / 总 {fmt_mmss(rep.duration_s)}")
    for level, msg in rep.issues:
        print(f"    {MARK[level]} {msg}")


def write_segments(rep: FileReport, out_dir: Path, raw_cache: dict[str, tuple[np.ndarray, int]]) -> int:
    """把干净片段写成 wav。只在 --split-out 时调用。"""
    import soundfile as sf

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(rep.name).stem
    raw, sr = raw_cache[rep.path]
    mono = raw.mean(axis=1)
    written = 0
    for seg in rep.segments:
        if seg.clipped_samples:
            continue
        a, b = int(seg.start_s * sr), int(seg.end_s * sr)
        target = out_dir / f"{stem}_{seg.index:03d}.wav"
        sf.write(str(target), mono[a:b], sr, subtype="PCM_16")
        seg.written = target.name
        written += 1
    return written


def collect(paths: list[str]) -> list[Path]:
    found: list[Path] = []
    for p in paths:
        path = Path(p)
        if path.is_file():
            found.append(path)
        elif path.is_dir():
            found.extend(sorted(
                f for f in path.rglob("*")
                if f.is_file() and f.suffix.lower() in AUDIO_EXTS
            ))
        else:
            print(f"{MARK[FAIL]} 路径不存在：{p}", file=sys.stderr)
    return found


# ------------------------------------------------------------------ 入口
def main() -> int:
    ap = argparse.ArgumentParser(
        description="批量音频质检 + 自动切分（默认只看不改）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("paths", nargs="+", help="音频文件或目录（目录递归扫描）")
    ap.add_argument("--split-out", default="", help="把干净片段写到该目录（不给则不写任何文件）")
    ap.add_argument("--json", default="", help="把完整报告写成 JSON")
    ap.add_argument("--target-minutes", type=float, default=10.0,
                    help="RVC 需要的可用时长，默认 10 分钟")
    # 阈值
    ap.add_argument("--min-sr", type=int, default=MIN_SR)
    ap.add_argument("--clip-fail-ratio", type=float, default=CLIP_FAIL_RATIO)
    ap.add_argument("--snr-fail", type=float, default=SNR_FAIL_DB)
    ap.add_argument("--snr-warn", type=float, default=SNR_WARN_DB)
    ap.add_argument("--level-std-warn", type=float, default=LEVEL_STD_WARN_DB)
    ap.add_argument("--silence-warn", type=float, default=SILENCE_WARN_RATIO)
    # 切分参数（SOP：句间停顿 0.5–1 秒）
    ap.add_argument("--min-silence", type=float, default=0.5, help="短于此的静音不算停顿")
    ap.add_argument("--min-len", type=float, default=0.6, help="短于此的片段丢弃")
    ap.add_argument("--max-len", type=float, default=12.0, help="长于此的片段在最安静处再切")
    ap.add_argument("--pad", type=float, default=0.05, help="片段首尾各留的余量（秒）")
    ap.add_argument("--quiet", action="store_true", help="只打印汇总")
    args = ap.parse_args()

    files = collect(args.paths)
    if not files:
        print("没有找到音频文件。", file=sys.stderr)
        return 1

    reports = [audit_file(f, args) for f in files]
    if not args.quiet:
        for rep in reports:
            print_report(rep)

    if args.split_out:
        out_dir = Path(args.split_out)
        cache = {r.path: _read_audio(Path(r.path))[:2] for r in reports if not r.error}
        total_written = 0
        for rep in reports:
            if rep.error:
                continue
            total_written += write_segments(rep, out_dir, cache)
        manifest = out_dir / "manifest.json"
        manifest.write_text(json.dumps({
            "generated_by": "scripts/audit_audio.py",
            "params": {
                "min_silence": args.min_silence, "min_len": args.min_len,
                "max_len": args.max_len, "pad": args.pad,
            },
            "segments": [
                {"source": r.name, **asdict(s)}
                for r in reports if not r.error for s in r.segments if s.written
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        print(f"\n已写出 {total_written} 个干净片段 → {out_dir}")
        print(f"清单（源文件 + 起止时间，可追溯）→ {manifest}")

    # ---- 汇总 ----
    total = sum(r.duration_s for r in reports)
    usable = sum(r.usable_s for r in reports)
    counts = {lv: sum(1 for r in reports if r.verdict == lv) for lv in (OK, WARN, FAIL)}
    target = args.target_minutes * 60
    print(f"\n{'=' * 60}")
    print(f"文件 {len(reports)} 个 | {MARK[OK]} {counts[OK]}  {MARK[WARN]} {counts[WARN]}  "
          f"{MARK[FAIL]} {counts[FAIL]}")
    print(f"总时长 {fmt_mmss(total)} | 切分后可用 {fmt_mmss(usable)} "
          f"（{usable / total:.0%}）" if total else "总时长 0")
    if usable >= target:
        print(f"{MARK[OK]} 可用时长达到 {args.target_minutes:g} 分钟目标，够喂 RVC")
    else:
        gap = target - usable
        print(f"{MARK[WARN]} 距 {args.target_minutes:g} 分钟目标还差 {fmt_mmss(gap)}"
              f"——SOP 说 45 分钟素材能出 5–7 分钟可用，按这个比例还得再录")
    bad = [r.name for r in reports if r.verdict == FAIL]
    if bad:
        print(f"{MARK[FAIL]} 建议重录或整段放弃：{'、'.join(bad[:8])}"
              f"{' 等' if len(bad) > 8 else ''}")

    if args.json:
        Path(args.json).write_text(
            json.dumps({
                "params": {k: v for k, v in vars(args).items() if k not in ("paths",)},
                "total_s": total, "usable_s": usable,
                "files": [asdict(r) | {"verdict": r.verdict} for r in reports],
            }, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8", newline="\n",
        )
        print(f"完整报告 → {args.json}")

    return 1 if counts[FAIL] == len(reports) else 0


if __name__ == "__main__":
    sys.exit(main())
