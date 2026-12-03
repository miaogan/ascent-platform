"""CosyVoice2 vs CosyVoice3 离线 A/B：不接服务、不改配置。

目的：在换默认 TTS 引擎之前，用**同一段参考音 + 同一批句子**量出四件事，
而不是靠"听起来差不多"：

    1. 加载耗时 / 峰值显存（同一张 8GB 卡上能不能共存）
    2. 每句合成耗时 + RTF（RTF < 1 才可能实时）
    3. 首块延迟（``--measure-stream``，首字要等多久；speed 固定 1.0，
       因为 CosyVoice 的 speed 与 stream 互斥）
    4. 产物 wav（人耳 A/B 用；可再喂 ``scripts/check_tts_output.py`` 算 CER）

用法（在 ``ldt-mvp`` 下，用 cosyvoice 环境）：

    python scripts/cosyvoice_ab.py \
        --model-a models/tts/CosyVoice2-0.5B \
        --model-b models/tts/Fun-CosyVoice3-0.5B-2512 \
        --prompt-wav data/voices/example/prompt.wav

    # 只跑候选 / 换句子 / 给参考音逐字稿（有转录走零样本，没有走跨语种）
    python scripts/cosyvoice_ab.py --engines b --text "你好。" --prompt-text "……"

判据（建议写进结论，别事后改口）：
    * 直播链路：RTF < 1 **且**首块 < 300ms —— 否则只能离线用；
    * 音色：同一句、同一参考音，盲听 + 可选 CER；
    * 8GB 卡：峰值显存 + Wav2Lip（~0.8G）+ 桌面（~1.4G）别超过 7.5G。

注意：本脚本会真的加载模型、跑 GPU。不要在有人打游戏/推流时跑。
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]      # ldt-mvp/
REPO = ROOT.parent                               # 仓库根

DEFAULT_TEXTS = [
    "你好，我是吃白饭的大肥鱼，今天也要好好干饭。",
    "所有测试都顺利通过了，我们终于可以把这个好消息告诉大家！",
    "The release candidate passed the final test.",
]


def _abs(p: str) -> str:
    return p if os.path.isabs(p) else str(ROOT / p)


def _has_yaml(model_dir: str, name: str) -> bool:
    try:
        return os.path.isfile(os.path.join(model_dir, name))
    except (TypeError, OSError):
        return False


def _read_prompt(prompt_wav: str):
    """读参考音，返回 (mono float32 波形, 采样率)；读不了返回 (None, None)。"""
    try:
        import soundfile as sf
        data, sr = sf.read(prompt_wav, dtype="float32", always_2d=False)
    except Exception:                                       # noqa: BLE001
        return None, None
    if getattr(data, "ndim", 1) > 1:
        data = data.mean(axis=1)
    return data, int(sr)


def _prepare_prompt(prompt_wav: str, out_dir: Path, max_s: float = 20.0) -> str:
    """CosyVoice 的 speech tokenizer 硬上限 30s，超了直接 AssertionError。

    与其让引擎在第一个句子上炸，不如在这里裁到前 ``max_s`` 秒并明确告知——
    A/B 两个引擎用**同一段**裁剪后的参考音，公平且不会中途失败。
    """
    data, sr = _read_prompt(prompt_wav)
    if data is None:
        return prompt_wav                     # 让引擎自己报"读不了"
    dur = len(data) / float(sr)
    if dur <= 30.0:
        return prompt_wav
    cut = min(len(data), int(max_s * sr))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / ("prompt_%ds.wav" % int(max_s))
    import soundfile as sf
    sf.write(str(out), data[:cut], sr)
    print("参考音 %.1fs 超过 CosyVoice 30s 硬上限 → 已裁到前 %.0fs：%s"
          % (dur, max_s, out))
    return str(out)


def _load(model_dir: str, cosyvoice_root: str):
    """挂源码路径 → 按目录里的 yaml 自动选 CosyVoice2/3 → 加载。"""
    # 直接 `python scripts/xxx.py` 时 sys.path[0] 是 scripts/，ldt-mvp 根不在里面，
    # `import services...` 会 ModuleNotFoundError（踩过）。显式补上，和 conftest 同口径。
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from services.audio.tts import _prime_cosyvoice_path

    root = _prime_cosyvoice_path(cosyvoice_root)
    if not root:
        raise SystemExit(
            "找不到 CosyVoice 源码目录：%s\n"
            "设置 COSYVOICE_ROOT 或 --cosyvoice-root 指向 third_party/CosyVoice"
            % (cosyvoice_root or "(未指定)"))

    import torch
    from cosyvoice.cli.cosyvoice import AutoModel

    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()

    t0 = time.perf_counter()
    model = AutoModel(model_dir=model_dir, fp16=True)
    if torch.cuda.is_available():
        torch.cuda.synchronize()
    return model, torch, time.perf_counter() - t0


def _synth(model, text: str, prompt_wav: str, prompt_text: str,
           stream: bool = False, is_cv3: bool = False):
    """合成一句，返回 (float32 wav, 总耗时s, 首块耗时s)。

    注意：CV3 的系统前缀必须和 ``services/audio/tts.py`` 用**同一套规则**，
    否则 CosyVoice3LM 会在后台线程 assert、主线程等结果卡死（实测踩过）。
    """
    import numpy as np
    from services.audio.tts import _CV3_SYS_PREFIX

    pt = (prompt_text or "").strip()
    if is_cv3 and pt:
        pt = _CV3_SYS_PREFIX + pt
    t0 = time.perf_counter()
    first = None
    chunks = []
    if pt:
        gen = model.inference_zero_shot(text, pt, prompt_wav,
                                        stream=stream, speed=1.0)
    else:
        tts_text = (_CV3_SYS_PREFIX + text) if is_cv3 else text
        gen = model.inference_cross_lingual(tts_text, prompt_wav,
                                            stream=stream, speed=1.0)
    for out in gen:
        if first is None:
            first = time.perf_counter() - t0
        chunks.append(out["tts_speech"].squeeze(0).cpu().numpy().astype("float32"))
    total = time.perf_counter() - t0
    if not chunks:
        raise RuntimeError("引擎没有产出音频：%r" % text)
    return np.concatenate(chunks), total, first


def _write(path: Path, wav, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import soundfile as sf
        sf.write(str(path), wav, int(sr))
        return
    except Exception:                                       # noqa: BLE001
        pass
    try:
        import torch
        import torchaudio
        torchaudio.save(str(path), torch.from_numpy(wav).unsqueeze(0), int(sr))
    except Exception as exc:                                # noqa: BLE001
        raise SystemExit("写 wav 失败（soundfile / torchaudio 都不可用）：%s" % exc)


def _run_engine(name: str, model_dir: str, args, texts, out_root: Path):
    model_dir = _abs(model_dir)
    if not os.path.isdir(model_dir):
        print("[skip] %s：目录不存在 %s" % (name, model_dir))
        print("       下载 CV3 权重（约 5GB，ModelScope 可达）：")
        print("       python -m modelscope download --model "
              "FunAudioLLM/Fun-CosyVoice3-0.5B-2512 --local_dir "
              "models/tts/Fun-CosyVoice3-0.5B-2512")
        return None

    print("\n[%s] 加载 %s …" % (name, model_dir))
    model, torch, load_s = _load(model_dir, args.cosyvoice_root)
    is_cv3 = _has_yaml(model_dir, "cosyvoice3.yaml")
    sr = int(getattr(model, "sample_rate", 24000))
    peak_vram = (torch.cuda.max_memory_allocated() / 1e9
                 if torch.cuda.is_available() else None)
    print("[%s] 加载完成 %.2fs，采样率 %dHz，峰值显存 %s"
          % (name, load_s, sr,
             ("%.2f GB" % peak_vram) if peak_vram is not None else "—"))

    rows = []
    for i, text in enumerate(texts):
        wav, total, first = _synth(model, text, args.prompt_wav,
                                   args.prompt_text, stream=args.measure_stream,
                                   is_cv3=is_cv3)
        audio_s = len(wav) / float(sr)
        row = {
            "text": text,
            "synth_s": round(total, 3),
            "audio_s": round(audio_s, 3),
            "rtf": round(total / audio_s, 3) if audio_s else None,
            "first_chunk_s": round(first, 3) if first is not None else None,
        }
        rows.append(row)
        _write(out_root / name / ("%d.wav" % (i + 1)), wav, sr)
        print("[%s] %d/%d  synth %.2fs  audio %.2fs  RTF %.2f  %s"
              % (name, i + 1, len(texts), total, audio_s,
                 row["rtf"] or 0.0, text[:18]))

    del model
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return {
        "engine": name,
        "model_dir": model_dir,
        "sample_rate": sr,
        "load_s": round(load_s, 3),
        "peak_vram_gb": round(peak_vram, 2) if peak_vram is not None else None,
        "sentences": rows,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CosyVoice2 vs CosyVoice3 离线 A/B")
    ap.add_argument("--model-a", default="models/tts/CosyVoice2-0.5B",
                    help="基准（默认 CosyVoice2-0.5B）")
    ap.add_argument("--model-b", default="models/tts/Fun-CosyVoice3-0.5B-2512",
                    help="候选（默认 Fun-CosyVoice3-0.5B-2512）")
    ap.add_argument("--engines", default="a,b", help="要跑哪些：a / b / a,b")
    ap.add_argument("--prompt-wav",
                    default="data/voices/example/prompt.wav",
                    help="参考音（默认剑魔 24k；本人素材到位后换 prompt_10s.wav）")
    ap.add_argument("--prompt-text", default="",
                    help="参考音逐字稿；留空=跨语种通道（需要模型支持）")
    ap.add_argument("--cosyvoice-root", default="",
                    help="third_party/CosyVoice；缺省读 COSYVOICE_ROOT 或按仓库位置推")
    ap.add_argument("--text", action="append", dest="texts",
                    help="要合成的句子，可重复；缺省用内置三句")
    ap.add_argument("--out", default="outputs/cosyvoice-ab")
    ap.add_argument("--measure-stream", action="store_true",
                    help="用 stream=True 量首块延迟（speed 固定 1.0）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只检查模型目录/参考音并打印计划，不加载模型、不占 GPU")
    args = ap.parse_args(argv)

    texts = args.texts or DEFAULT_TEXTS
    args.prompt_wav = _abs(args.prompt_wav)
    if not os.path.isfile(args.prompt_wav):
        print("参考音不存在：%s" % args.prompt_wav)
        return 2

    args.cosyvoice_root = (args.cosyvoice_root
                           or str(REPO / "third_party" / "CosyVoice"))
    out_root = Path(_abs(args.out))
    if args.dry_run:
        print("CosyVoice 源码：%s（%s）"
              % (args.cosyvoice_root,
                 "存在" if os.path.isdir(args.cosyvoice_root) else "缺失"))
        print("参考音：%s" % args.prompt_wav)
        data, sr = _read_prompt(args.prompt_wav)
        if data is not None:
            dur = len(data) / float(sr)
            print("参考音时长：%.1fs%s" % (
                dur, "（>30s，跑之前会裁到 20s）" if dur > 30.0 else ""))
        print("通道：%s" % ("零样本（有逐字稿）" if args.prompt_text.strip()
                           else "跨语种（无逐字稿）"))
        for name, model_dir in (("a", args.model_a), ("b", args.model_b)):
            d = _abs(model_dir)
            print("[%s] %s  %s  %s" % (
                name, d, "存在" if os.path.isdir(d) else "缺失",
                "识别为 CV3" if _has_yaml(d, "cosyvoice3.yaml") else
                ("识别为 CV2" if _has_yaml(d, "cosyvoice2.yaml") else "未识别")))
        print("句子数：%d" % len(texts))
        print("产物目录：%s" % out_root)
        return 0

    out_root.mkdir(parents=True, exist_ok=True)
    args.prompt_wav = _prepare_prompt(args.prompt_wav, out_root / "_prompt")

    print("参考音：%s" % args.prompt_wav)
    print("通道：%s" % ("零样本（有逐字稿）" if args.prompt_text.strip()
                       else "跨语种（无逐字稿）"))
    want = {x.strip() for x in args.engines.split(",") if x.strip()}
    results = []
    for name, model_dir in (("a", args.model_a), ("b", args.model_b)):
        if name not in want:
            continue
        r = _run_engine(name, model_dir, args, texts, out_root)
        if r:
            results.append(r)

    if not results:
        print("\n没有可跑的引擎。先下载 CV3 权重：")
        print("  python -m modelscope download --model "
              "FunAudioLLM/Fun-CosyVoice3-0.5B-2512 "
              "--local_dir models/tts/Fun-CosyVoice3-0.5B-2512")
        return 3

    summary = out_root / "summary.json"
    summary.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                       encoding="utf-8")
    print("\n=== 汇总 ===")
    for r in results:
        print("%s  %s  加载 %.2fs  峰值显存 %s"
              % (r["engine"], os.path.basename(r["model_dir"]), r["load_s"],
                 ("%.2fGB" % r["peak_vram_gb"]) if r["peak_vram_gb"] else "—"))
        for i, s in enumerate(r["sentences"], 1):
            print("   %d) synth %5.2fs  audio %5.2fs  RTF %4.2f  first %s  %s"
                  % (i, s["synth_s"], s["audio_s"], s["rtf"] or 0.0,
                     ("%.2fs" % s["first_chunk_s"]) if s["first_chunk_s"] else "—",
                     s["text"][:20]))
    print("\n产物：%s" % out_root)
    print("人耳 A/B 后，可对单个 wav 算 CER：")
    print("  python scripts/check_tts_output.py "
          "outputs/cosyvoice-ab/b/1.wav \"原句文本\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
