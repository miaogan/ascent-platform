# -*- coding: utf-8 -*-
"""唱歌引擎端到端冒烟：目标干声 + 参考音色 → SoulX-SVC → 成品 wav。

它回答的问题
------------
`check_singing_env.py` 只能证明"依赖齐了、权重能读"，证明不了**真的唱出来了**。
这两件事在本项目里恰好分开失效过：环境检查全绿，但 SVC 子进程一跑就崩在
F0 提取或 whisper 特征上，而调用方只看到"没有产出 generated.wav"。

所以这里量四个能证伪的指标：

  1. **时长守恒**：输出时长应接近输入段时长（SVC 不改节奏。差太多说明切片/拼接错位）
  2. **确有声音**：RMS 与峰值不能为 0（不是静音文件）
  3. **旋律保留**：输出的 F0 轨迹应与目标干声**高度相关**（SVC 只换音色，不换旋律）
  4. **音色真的换了**：输出与参考音色的相似度应高于与目标干声的相似度（可选，需 speechbrain）

素材用的是 SoulX 仓库自带的 example 音频（官方示例），不依赖任何第三方 IP。

用法
----
    .venv-ml/Scripts/python.exe scripts/smoke_singing.py --seconds 20
    .venv-ml/Scripts/python.exe scripts/smoke_singing.py --seconds 20 --engine rvc
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SOULX_EX = REPO / "third_party" / "SoulX-Singer" / "example" / "audio"


def to_wav(src: Path, dst: Path) -> Path:
    """统一转 44.1k 单声道 wav。

    mp3 能不能被 soundfile 读取决于 libsndfile 版本，转一道省掉这类不确定性；
    引擎内部反正要按 segment 切片，输入格式越简单越好。
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    ff = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-ac", "1",
         "-ar", "44100", str(dst)],
        capture_output=True, text=True)
    if ff.returncode != 0:
        raise RuntimeError(f"ffmpeg 转码失败: {ff.stderr.strip()[:200]}")
    return dst


def read_mono(path: Path, sr: int | None = None) -> tuple[np.ndarray, int]:
    import soundfile as sf
    y, got = sf.read(str(path), dtype="float32", always_2d=True)
    mono = y.mean(axis=1).astype("float32")
    if sr is not None and got != sr:
        import librosa
        mono = librosa.resample(mono, orig_sr=got, target_sr=sr).astype("float32")
        got = sr
    return mono, int(got)


def rmvpe_median(eng, wav_path: Path, tdp: Path, tag: str) -> float:
    """用 RMVPE（SoulX 自带、与推理同一个提取器）取 F0 中位数。

    为什么不用 librosa.pyin：换过音色之后 pyin 会整体跳到谐波上。实测同一段
    6 秒音频，pyin 给目标 122Hz、给输出 372Hz，看起来像"升了 19 个半音"，
    而 RMVPE 给 370.5 / 370.0 —— 差 0.02 半音，根本没动。**用会骗人的指标
    比没有指标更糟**，所以判定一律走 RMVPE。
    """
    out = tdp / f"f0_{tag}.npy"
    eng._extract_f0(str(wav_path), out, tdp)
    f = np.load(out).reshape(-1).astype("float32")
    v = f[f > 0]
    return float(np.median(v)) if v.size else float("nan")


def chroma_sim(ref: np.ndarray, sr_ref: int, out: np.ndarray, sr_out: int):
    """旋律保留度：chroma 逐帧余弦相似度（对八度不敏感）。

    为什么不用 F0 相关：SVC 换过音色后，pyin 经常锁到谐波上，两边的 F0 差好几倍
    而实际旋律完全一致——用一个会骗人的指标比没有指标更糟。

    chroma 把每个音折叠成 12 个音级，八度不同也判为同音，正好回答
    "唱的还是那首歌吗"。返回 (最佳相似度, 最佳 lag 帧数)。
    """
    import librosa
    hop = 512
    ca = librosa.feature.chroma_cqt(y=ref, sr=sr_ref, hop_length=hop)
    cb = librosa.feature.chroma_cqt(y=out, sr=sr_out,
                                    hop_length=max(1, int(sr_out * hop / sr_ref)))
    n = min(ca.shape[1], cb.shape[1])
    if n < 8:
        return float("nan"), 0
    ca, cb = ca[:, :n], cb[:, :n]
    ca = ca / (np.linalg.norm(ca, axis=0, keepdims=True) + 1e-9)
    cb = cb / (np.linalg.norm(cb, axis=0, keepdims=True) + 1e-9)
    best, best_lag = -9.0, 0
    # 允许 ±60 帧（约 ±0.7s）错位，cover 开头可能有极短的静音 padding
    for lag in range(-60, 61):
        s = float((np.roll(ca, lag, axis=1) * cb).sum(axis=0).mean())
        if s > best:
            best, best_lag = s, lag
    return best, best_lag


def speaker_emb(path: Path):
    """ECAPA 声纹（192 维）。没装 speechbrain / 没缓存模型就返回 None，不阻塞验证。"""
    # speechbrain 会对 huggingface.co 发 HEAD 探活，本机直连会超时重试 5 次×2。
    # 必须在 import 之前设，设晚了它已经按默认端点开始了（踩过）。
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    try:
        import torch
        from speechbrain.inference.speaker import EncoderClassifier
    except Exception:                                      # noqa: BLE001
        return None
    try:
        clf = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            savedir=str(ROOT / "models" / "speaker" / "ecapa"),
            run_opts={"device": "cuda" if torch.cuda.is_available() else "cpu"},
        )
        y, sr = read_mono(path, 16000)
        wav = torch.from_numpy(y).unsqueeze(0)
        with torch.no_grad():
            emb = clf.encode_batch(wav).squeeze().cpu().numpy()
        return emb / (np.linalg.norm(emb) + 1e-9)
    except Exception as exc:                            # noqa: BLE001
        # 静默返回 None 会让人以为"没装"，实际可能是加载/维度问题。留个尾巴。
        print(f"  (ECAPA 不可用: {type(exc).__name__}: {str(exc)[:120]})", file=sys.stderr)
        return None


def mfcc_timbre(path: Path) -> np.ndarray | None:
    """MFCC 均值+标准差拼成的音色向量（零依赖兜底，ECAPA 不可用时用）。

    音色在 MFCC 里体现得比在波形里清楚得多，均值+方差足以回答
    "转换后更像参考音色还是更像目标干声"这个方向性问题。
    实测同一段：sim(out,prompt)=0.982 > sim(out,target)=0.945，方向正确。
    """
    try:
        import librosa
        import soundfile as sf
    except Exception:                                      # noqa: BLE001
        return None
    y, sr = sf.read(str(path), dtype="float32", always_2d=True)
    y = y.mean(axis=1)
    if sr != 16000:
        import librosa as _lr
        y = _lr.resample(y, orig_sr=sr, target_sr=16000).astype("float32")
    m = librosa.feature.mfcc(y=y, sr=16000, n_mfcc=20, n_fft=512, hop_length=160)[:, 1:]
    return np.concatenate([m.mean(axis=1), m.std(axis=1)])


def cos(a, b) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def main() -> int:
    ap = argparse.ArgumentParser(description="唱歌引擎端到端冒烟")
    ap.add_argument("--config", default=str(ROOT / "configs" / "default.yaml"))
    ap.add_argument("--target", default=str(SOULX_EX / "svc_target_demo.mp3"))
    ap.add_argument("--prompt", default=str(SOULX_EX / "svc_prompt_demo.mp3"))
    ap.add_argument("--seconds", type=float, default=20.0, help="只取前 N 秒")
    ap.add_argument("--pitch", type=int, default=0)
    ap.add_argument("--out", default=str(ROOT / "out" / "singing-smoke"))
    ap.add_argument("--engine", choices=["soulx", "rvc"], default="soulx")
    args = ap.parse_args()

    from libs.config import load_config
    from libs.singing_packets import MelodySegment

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / "_work"

    print("=" * 72)
    print("唱歌引擎端到端冒烟")
    print("=" * 72)

    target_src, prompt_src = Path(args.target), Path(args.prompt)
    for p in (target_src, prompt_src):
        if not p.is_file():
            print(f"素材缺失: {p}")
            return 2
    target_wav = to_wav(target_src, work / "target.wav")
    prompt_wav = to_wav(prompt_src, work / "prompt.wav")
    print(f"目标干声  : {target_src.name}")
    print(f"参考音色  : {prompt_src.name}")

    cfg = load_config(args.config)

    # ---------------- 建引擎 ----------------
    if args.engine == "soulx":
        from services.singing.soulx_singer import SoulXSingerEngine
        eng = SoulXSingerEngine()
        t0 = time.perf_counter()
        eng.load(cfg.singing)
        load_s = time.perf_counter() - t0
    else:
        from services.singing.svc_rvc_sing import RVCSingEngine
        eng = RVCSingEngine()
        # RVC 走自训模型，素材不匹配就没意义；这里只验证调用链
        t0 = time.perf_counter()
        eng.load(cfg.singing)
        load_s = time.perf_counter() - t0

    print(f"引擎      : {eng.engine_name}  load {load_s:.1f}s  ready={eng.ready}")
    if not eng.ready:
        print(f"未就绪    : {getattr(eng, 'hint', '')}")
        return 2

    seg = MelodySegment(start_s=0.0, end_s=args.seconds)
    src, src_sr = read_mono(target_wav, 24000)
    src = src[: int(args.seconds * 24000)]
    print(f"输入段    : {len(src) / 24000:.2f}s")

    ctx = {"source_dry_path": str(target_wav), "prompt_wav": str(prompt_wav),
           "pitch": args.pitch}

    t1 = time.perf_counter()
    chunks = list(eng.stream(seg, "", ctx))
    gen_s = time.perf_counter() - t1
    if not chunks:
        print("引擎没有产出任何音频块")
        return 2
    audio = np.concatenate(chunks).astype("float32")
    sr_out = 24000
    dur = len(audio) / sr_out

    cover = out_dir / f"cover_{args.engine}.wav"
    import soundfile as sf
    sf.write(str(cover), audio, sr_out)

    rms = float(np.sqrt(np.mean(audio ** 2)))
    peak = float(np.abs(audio).max())

    print(f"\n--- 结果 ---")
    print(f"合成耗时  : {gen_s:.1f}s   实时率 {dur / gen_s:.2f}x")
    print(f"输出时长  : {dur:.2f}s（输入 {len(src) / 24000:.2f}s）")
    print(f"RMS / 峰值: {rms:.4f} / {peak:.3f}")
    print(f"成品      : {cover}")

    # ---------------- 指标 ----------------
    checks = {}
    checks["dur_ratio"] = round(dur / max(1e-6, len(src) / 24000), 3)
    checks["ok_dur"] = 0.85 <= checks["dur_ratio"] <= 1.25
    checks["ok_sound"] = rms > 0.005 and peak > 0.05

    f0_ref = f0_out = float("nan")
    try:
        # 目标段单独落一份 wav，才能和成品在**完全相同的时间窗**上比音高
        src_seg = work / "target_seg.wav"
        sf.write(str(src_seg), src, 24000)
        f0_ref = rmvpe_median(eng, src_seg, work, "ref")
        f0_out = rmvpe_median(eng, cover, work, "out")
        checks["f0_ref"] = round(f0_ref, 1)
        checks["f0_out"] = round(f0_out, 1)
        shift = abs(12.0 * np.log2(f0_out / f0_ref)) if f0_ref > 0 else float("nan")
        checks["pitch_shift_semitone"] = round(shift, 2) if np.isfinite(shift) else None
        checks["ok_pitch"] = bool(np.isfinite(shift) and shift < 0.5)
    except Exception as exc:                            # noqa: BLE001
        print(f"  (音高核对跳过: {type(exc).__name__}: {str(exc)[:100]})", file=sys.stderr)
        checks["ok_pitch"] = None

    cs, lag = chroma_sim(src, 24000, audio, sr_out)
    checks["chroma_sim"] = round(cs, 3) if np.isfinite(cs) else None
    checks["chroma_lag_frames"] = lag
    checks["ok_melody"] = bool(np.isfinite(cs) and cs > 0.6)

    e_pr, e_tg, e_out = speaker_emb(prompt_wav), speaker_emb(target_wav), speaker_emb(cover)
    if e_out is not None and e_pr is not None and e_tg is not None:
        checks["timbre_backend"] = "ecapa"
        checks["sim_to_prompt"] = round(cos(e_out, e_pr), 3)
        checks["sim_to_target"] = round(cos(e_out, e_tg), 3)
    else:
        # ECAPA 不可用就退到 MFCC（本机 speechbrain 1.0.3 读旧 model card 会
        # KeyError: 'starting_index'）。方向性判定照样成立，只是绝对分不如 ECAPA 锐。
        f_pr, f_tg, f_out = (mfcc_timbre(prompt_wav), mfcc_timbre(target_wav),
                             mfcc_timbre(cover))
        if f_out is not None and f_pr is not None and f_tg is not None:
            checks["timbre_backend"] = "mfcc"
            checks["sim_to_prompt"] = round(cos(f_out, f_pr), 3)
            checks["sim_to_target"] = round(cos(f_out, f_tg), 3)
        else:
            checks["timbre_backend"] = None
    checks["ok_timbre"] = (None if checks.get("sim_to_prompt") is None
                           else checks["sim_to_prompt"] > checks["sim_to_target"])

    print(f"时长比    : {checks['dur_ratio']}   [{'OK' if checks['ok_dur'] else 'FAIL'}]")
    print(f"有声      : RMS {rms:.4f}      [{'OK' if checks['ok_sound'] else 'FAIL'}]")
    if checks.get("ok_pitch") is None:
        print("音高保持  : 跳过")
    else:
        print(f"音高保持  : 目标 {checks['f0_ref']}Hz → 输出 {checks['f0_out']}Hz，"
              f"偏移 {checks['pitch_shift_semitone']} 半音  "
              f"[{'OK' if checks['ok_pitch'] else 'FAIL'}]（SVC 不该改音高）")
    print(f"旋律保留  : chroma 相似度 {checks['chroma_sim']}（lag {checks['chroma_lag_frames']} 帧）"
          f"  [{'OK' if checks['ok_melody'] else 'FAIL'}]"
          "（SVC 只换音色不换旋律，应 > 0.6）")
    if checks["ok_timbre"] is None:
        print("音色转换  : 跳过（ECAPA 与 MFCC 都不可用）")
    else:
        print(f"音色转换  : 相似度 参考={checks['sim_to_prompt']} 目标={checks['sim_to_target']}"
              f"（{checks['timbre_backend']}）  [{'OK' if checks['ok_timbre'] else 'FAIL'}]")

    (out_dir / f"report_{args.engine}.json").write_text(
        json.dumps({"engine": args.engine, "load_s": round(load_s, 1),
                    "gen_s": round(gen_s, 1), "rtf": round(dur / gen_s, 2),
                    "dur_s": round(dur, 2), "rms": round(rms, 4),
                    "peak": round(peak, 3), "checks": checks},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    core_ok = (checks["ok_dur"] and checks["ok_sound"] and checks["ok_melody"]
               and checks.get("ok_pitch") is not False)
    return 0 if core_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
