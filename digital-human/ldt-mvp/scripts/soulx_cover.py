"""SoulX-Singer-SVC 翻唱：一首歌 + 参考音色 → 成品 wav（可再转 mp3）。

流程：
    歌曲 → SoulX karaoke 人声分离（子进程，soulxsinger 环境）
         → 分段切干声 → 每段 RMVPE 提 F0 → SoulX-SVC 转换（子进程）
         → 拼接（overlap-add 交叉淡化）→ 低通/噪声门 → 响度对齐
         → 净化伴奏 + 混音 → 成品

与 `rvc_cover.py` 的区别：这里**不做 RVC 训练/推理**，换声由 SoulX-SVC
（零样本，参考音即可）完成；RVC 那套参数（index/protect/rms）不适用。

用法（在 ldt-mvp 下用 cosyvoice 环境跑；SoulX 推理走 soulxsinger 子进程）：
    python scripts/soulx_cover.py --song ../source/numb.mp3 \
        --prompt data/voices/example/prompt.wav \
        --out outputs/soulx-cover/cover.wav --mp3

先跑 20 秒验证链路：
    python scripts/soulx_cover.py --song ../source/numb_cut20.wav --max-seconds 20 ...
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]          # ldt-mvp/
REPO = ROOT.parent                                   # 仓库根
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.singing.soulx_singer import SoulXSingerEngine  # noqa: E402
from services.singing import rvc_pipeline  # noqa: E402

log = logging.getLogger("soulx-cover")

SR = 44100                 # 分离产出的成品采样率
SOULX_SR = 24000           # SoulX-SVC 输出采样率
DEF_SOULX_REPO = REPO / "third_party" / "SoulX-Singer"


def _default_soulx_py() -> str:
    """SoulX 推理解释器：委托 ``libs.pyenv``，**别再写死 conda 路径**。

    以前这里写死过某个本机 conda 解释器路径。
    conda 卸载后该路径不存在，脚本直接报"python.exe 未找到"——看不出该装什么。
    返回空串时交给引擎自己兜底（``SoulXSingerEngine.load`` 会走 ``find_ml_python``）。
    """
    try:
        from libs.pyenv import find_ml_python
        return find_ml_python()
    except Exception:                                      # noqa: BLE001
        return ""


DEF_SOULX_PY = _default_soulx_py()
DEF_MODEL = DEF_SOULX_REPO / "pretrained_models" / "SoulX-Singer" / "model-svc.pt"
DEF_RMVPE = (DEF_SOULX_REPO / "pretrained_models" / "SoulX-Singer-Preprocess"
             / "rmvpe" / "rmvpe.pt")
DEF_PROMPT = ROOT / "data" / "voices" / "example" / "prompt.wav"


def _cfg(args) -> SimpleNamespace:
    """SoulXSingerEngine.load 只认这几个属性。"""
    return SimpleNamespace(
        soulx_repo=str(args.soulx_repo),
        soulx_python=str(args.soulx_python),
        soulx_model=str(args.model),
        soulx_rmvpe=str(args.rmvpe),
        soulx_device=args.device,
        soulx_fp16=not args.no_fp16,
        soulx_prompt_wav=str(args.prompt),
        soulx_hf_endpoint="",
    )


def _read_mono(path: Path, sr: int | None = None):
    import soundfile as sf
    data, got_sr = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if sr is not None and got_sr != sr:
        import librosa
        mono = librosa.resample(mono, orig_sr=got_sr, target_sr=sr)
        got_sr = sr
    return mono.astype(np.float32), int(got_sr)


def _read_stereo(path: Path):
    import soundfile as sf
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    return data.T.astype(np.float32), int(sr)      # (2, N)


def _segments(total: int, sr: int, chunk_s: float, overlap_s: float):
    """返回 [(idx, s0, e0, core_start, core_end)]，带前后 overlap。"""
    L = max(int(chunk_s * sr), sr)
    ov = min(int(overlap_s * sr), L // 4)
    out = []
    idx = 0
    start = 0
    while start < total:
        end = min(start + L, total)
        s0 = max(0, start - ov)
        e0 = min(total, end + ov)
        out.append((idx, s0, e0, start, end))
        idx += 1
        start = end
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="SoulX-Singer-SVC 翻唱流水线")
    ap.add_argument("--song", required=True, help="源歌曲（任意格式，ffmpeg/sndfile 能读）")
    ap.add_argument("--prompt", default=str(DEF_PROMPT), help="参考音色 wav")
    ap.add_argument("--out", default="outputs/soulx-cover/cover.wav")
    ap.add_argument("--workdir", default="outputs/soulx-cover/work")
    ap.add_argument("--max-seconds", type=float, default=0.0,
                    help="只处理前 N 秒（0=整首，用于先验证链路）")
    ap.add_argument("--chunk-s", type=float, default=40.0, help="SVC 分段长度（秒）")
    ap.add_argument("--overlap-s", type=float, default=0.3, help="分段交叉淡化（秒）")
    ap.add_argument("--pitch", type=int, default=0, help="整体升降调（半音），0=原调")
    ap.add_argument("--auto-shift", action="store_true",
                    help="开启官方 auto_shift（不推荐：分段会让每段变调不同）")
    ap.add_argument("--start-seconds", type=float, default=0.0,
                    help="从第 N 秒开始处理（配合 --max-seconds 做片段试听）")
    ap.add_argument("--lowpass", type=float, default=0.0, help="人声低通截止 Hz（0=不滤）")
    ap.add_argument("--gate-thresh", type=float, default=0.006)
    ap.add_argument("--mid-gain", type=float, default=0.18, help="净化伴奏 mid 衰减")
    ap.add_argument("--loud-ratio", type=float, default=1.05)
    ap.add_argument("--accomp-gain", type=float, default=0.95)
    ap.add_argument("--mp3", action="store_true", help="额外用 ffmpeg 转一份 mp3")
    ap.add_argument("--save-vocal", action="store_true", help="额外保存纯人声")
    ap.add_argument("--reuse", action="store_true", help="复用 workdir 里已分离的干声/伴奏")
    ap.add_argument("--soulx-repo", default=str(DEF_SOULX_REPO))
    ap.add_argument("--soulx-python", default=DEF_SOULX_PY)
    ap.add_argument("--model", default=str(DEF_MODEL))
    ap.add_argument("--rmvpe", default=str(DEF_RMVPE))
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--no-fp16", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    # 全部转绝对路径：SoulX 子进程会 chdir 到 third_party/SoulX-Singer，
    # 相对路径在那里解析会找不到文件（踩过）。
    song = Path(args.song).resolve()
    prompt = Path(args.prompt).resolve()
    work = Path(args.workdir).resolve()
    out_path = Path(args.out).resolve()
    args.soulx_repo = str(Path(args.soulx_repo).resolve())
    args.soulx_python = str(Path(args.soulx_python).resolve())
    args.model = str(Path(args.model).resolve())
    args.rmvpe = str(Path(args.rmvpe).resolve())
    if not song.is_file():
        print("源歌曲不存在：%s" % song)
        return 2
    if not prompt.is_file():
        print("参考音不存在：%s" % prompt)
        return 2
    work.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    t_all = time.time()

    # ---- 1) 人声分离 ----
    dry = work / "vocal.wav"
    acc = work / "accomp.wav"
    if args.reuse and dry.is_file() and acc.is_file():
        log.info("[1/5] 复用已分离干声: %s", dry)
    else:
        log.info("[1/5] 人声分离（SoulX karaoke，子进程）…")
        t = time.time()
        rvc_pipeline.separate_vocals(str(song), str(dry), str(acc),
                                     str(args.soulx_repo), str(args.soulx_python),
                                     log=log)
        log.info("        分离完成 %.1fs", time.time() - t)

    # ---- 2) 引擎就绪 ----
    log.info("[2/5] 加载 SoulX-SVC …")
    eng = SoulXSingerEngine()
    eng.load(_cfg(args))
    pt_f0 = work / "prompt_f0.npy"
    if not (args.reuse and pt_f0.is_file()):
        t = time.time()
        eng._extract_f0(str(prompt), pt_f0, work)      # noqa: SLF001
        log.info("        参考音 F0 完成 %.1fs", time.time() - t)

    # ---- 3) 分段转换 ----
    dry_full, dry_sr = _read_mono(dry)
    if dry_sr != SR:
        import librosa
        dry_full = librosa.resample(dry_full, orig_sr=dry_sr, target_sr=SR)
        dry_sr = SR
    start = max(0, int(args.start_seconds * SR))
    dry_mono = dry_full[start:]
    total = len(dry_mono)
    if args.max_seconds and args.max_seconds > 0:
        total = min(total, int(args.max_seconds * SR))
    dry_mono = dry_mono[:total]
    segs = _segments(total, SR, args.chunk_s, args.overlap_s)
    log.info("[3/5] 共 %d 段（每段 %.0fs，区间 %.1f~%.1fs，总 %.1fs）",
             len(segs), args.chunk_s, start / SR, (start + total) / SR, total / SR)

    out = np.zeros(total, dtype=np.float32)
    wsum = np.zeros(total, dtype=np.float32)
    import librosa
    for idx, s0, e0, core_s, core_e in segs:
        t = time.time()
        seg_wav = work / ("seg_%03d.wav" % idx)
        import soundfile as sf
        sf.write(str(seg_wav), dry_mono[s0:e0], SR)
        gt_f0 = work / ("f0_%03d.npy" % idx)
        eng._extract_f0(str(seg_wav), gt_f0, work)     # noqa: SLF001
        outdir = work / ("svc_%03d" % idx)
        eng._run_svc(str(prompt), str(seg_wav), pt_f0, gt_f0, outdir, args.pitch,
                     auto_shift=args.auto_shift)  # noqa: SLF001
        gen = outdir / "generated.wav"
        if not gen.is_file():
            log.error("段 %d 没有产出 generated.wav", idx)
            return 3
        wav = eng._read_wav_mono(gen)                 # noqa: SLF001
        wav = librosa.resample(wav, orig_sr=SOULX_SR, target_sr=SR)
        n = min(len(wav), e0 - s0)
        wav = wav[:n]
        ramp = min(int(args.overlap_s * SR), n // 2)
        win = np.ones(n, dtype=np.float32)
        if ramp > 0:
            win[:ramp] = np.linspace(0, 1, ramp, endpoint=False, dtype=np.float32)
            win[-ramp:] = np.linspace(1, 0, ramp, endpoint=False, dtype=np.float32)
        a = s0
        b = min(a + n, total)
        out[a:b] += wav[:b - a] * win[:b - a]
        wsum[a:b] += win[:b - a]
        voice = wsum > 1e-6
        out[voice] /= wsum[voice]
        log.info("        段 %d/%d [%.1f-%.1f]s  %.1fs",
                 idx + 1, len(segs), s0 / SR, e0 / SR, time.time() - t)

    # ---- 4) 后处理 ----
    log.info("[4/5] 后处理：低通/噪声门/响度对齐 …")
    vocal = out
    ref = dry_mono[:total]
    if args.lowpass and args.lowpass > 0:
        vocal = rvc_pipeline.lowpass(vocal, SR, cutoff=args.lowpass)
    n = min(len(vocal), len(ref))
    vocal, ref = vocal[:n], ref[:n]
    vocal, gate = rvc_pipeline.noise_gate(vocal, ref, SR,
                                          thresh=args.gate_thresh)
    accomp, acc_sr = _read_stereo(acc)
    if acc_sr != SR:
        accomp = np.stack([librosa.resample(ch, orig_sr=acc_sr, target_sr=SR)
                          for ch in accomp])
    accomp = accomp[:, start:start + total]
    m = min(n, accomp.shape[1])
    vocal, ref, gate = vocal[:m], ref[:m], gate[:m]
    acc_clean = rvc_pipeline.clean_accompaniment(accomp[:, :m],
                                                 mid_gain=args.mid_gain)

    # ---- 5) 混音落盘 ----
    log.info("[5/5] 响度对齐 + 混音 …")
    vocal = rvc_pipeline.align_loudness(vocal, ref, gate,
                                        target_ratio=args.loud_ratio)
    mixed = rvc_pipeline.mix(vocal, acc_clean, accomp_gain=args.accomp_gain)
    import soundfile as sf
    sf.write(str(out_path), mixed.T, SR)
    if args.save_vocal:
        voc_path = out_path.with_name(out_path.stem + "_vocal.wav")
        sf.write(str(voc_path), vocal, SR)
        log.info("        纯人声 -> %s", voc_path)

    if args.mp3:
        import subprocess
        mp3_path = out_path.with_suffix(".mp3")
        try:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                            "-i", str(out_path), "-b:a", "192k", str(mp3_path)],
                           check=True)
            log.info("        mp3 -> %s", mp3_path)
        except Exception as exc:                       # noqa: BLE001
            log.warning("mp3 转换失败（wav 已生成）：%s", exc)

    log.info("完成：%s（%.1fs 总耗时 %.1f min，rms=%.3f）",
             out_path, mixed.shape[1] / SR, (time.time() - t_all) / 60,
             float(np.sqrt(np.mean(mixed ** 2))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
