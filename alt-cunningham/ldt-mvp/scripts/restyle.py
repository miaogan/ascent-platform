"""按曲风重新编曲：保留人声，用 ACE-Step 重生成伴奏并混音。

流程：
    歌曲/伴奏 + 人声
      →（没有现成人声/伴奏时）SoulX karaoke 分离
      → ACE-Step cover（instrumental=true，只出伴奏）
      → 与（可指定剑魔等）人声对齐/混音
      → 成品 wav / mp3

为什么只把「伴奏」丢给 ACE-Step：cover 任务会按 caption 重新编曲；只给伴奏 +
instrumental=True 才能保住我们自己的演唱人声。整首歌丢进去通常连人声也会被重生成。

用法（在 ldt-mvp 下，用 cosyvoice 环境跑；ACE-Step 需先起在 8001）：
    python scripts/restyle.py --song ../source/numb.mp3 --style acoustic \
        --out outputs/restyle/numb_acoustic.wav --mp3

    # 已有分离/翻唱人声（推荐，省一次分离）
    python scripts/restyle.py \
        --vocal  outputs/soulx-cover/source_vocal.wav \
        --accomp outputs/soulx-cover/work-full/accomp.wav \
        --style rock --strength 0.5 --out outputs/restyle/source_rock.wav --mp3

    python scripts/restyle.py --list-styles
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]          # ldt-mvp/
REPO = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.style_presets import get_preset, list_presets  # noqa: E402
from services.singing import acestep_client, rvc_pipeline  # noqa: E402

log = logging.getLogger("restyle")

SR = 44100
DEF_SOULX_REPO = REPO / "third_party" / "SoulX-Singer"
DEF_SOULX_PY = os.environ.get("LDT_SINGING_PYTHON", "")


def _read(path: Path, sr: int = SR) -> np.ndarray:
    """读成 44.1k；返回 (mono 或 stereo, 采样率固定 SR)。"""
    import soundfile as sf
    data, got = sf.read(str(path), dtype="float32", always_2d=True)
    if got != sr:
        import librosa
        data = np.stack([librosa.resample(ch, orig_sr=got, target_sr=sr)
                         for ch in data.T]).T
    return data


def _slice(data: np.ndarray, start_s: float, max_s: float) -> np.ndarray:
    a = max(0, int(start_s * SR))
    b = len(data) if max_s <= 0 else min(len(data), a + int(max_s * SR))
    return data[a:b]


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.asarray(x, dtype=np.float64) ** 2)) + 1e-9)


def _normalize(x: np.ndarray, target_rms: float = 0.12) -> np.ndarray:
    cur = _rms(x)
    return x * (target_rms / cur) if cur > 1e-6 else x


def _mp3(wav_path: Path, bitrate: str = "192k") -> Path | None:
    out = wav_path.with_suffix(".mp3")
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i",
                        str(wav_path), "-b:a", bitrate, str(out)], check=True)
        return out
    except Exception as exc:                                # noqa: BLE001
        log.warning("mp3 转换失败（wav 已生成）：%s", exc)
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="按曲风重新编曲（ACE-Step cover + 保留人声）")
    ap.add_argument("--song", help="整首歌（未分离时自动用 SoulX karaoke 分离）")
    ap.add_argument("--vocal", help="现成人声 wav（与 --accomp 一起用可跳过分離）")
    ap.add_argument("--accomp", help="现成伴奏 wav")
    ap.add_argument("--style", help="曲风 key（--list-styles 查看）")
    ap.add_argument("--caption", help="直接给 ACE-Step 的英文风格描述（覆盖 --style）")
    ap.add_argument("--strength", type=float, default=None,
                    help="保留原结构强度 0~1；不填用预设值")
    ap.add_argument("--out", default="outputs/restyle/restyled.wav")
    ap.add_argument("--workdir", default="outputs/restyle/work")
    ap.add_argument("--api-url", default=acestep_client.DEFAULT_BASE_URL)
    ap.add_argument("--model", default=None, help="ACE-Step DiT 模型名（可选）")
    ap.add_argument("--start-seconds", type=float, default=0.0)
    ap.add_argument("--max-seconds", type=float, default=0.0)
    ap.add_argument("--mp3", action="store_true", help="额外输出 mp3")
    ap.add_argument("--list-styles", action="store_true")
    ap.add_argument("--soulx-repo", default=str(DEF_SOULX_REPO))
    ap.add_argument("--soulx-python", default=DEF_SOULX_PY)
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.list_styles:
        for p in list_presets():
            print("%-10s %-12s %s（strength=%.2f）" %
                  (p["key"], p["label"], p["desc"], p["strength"]))
        return 0

    if not args.style and not args.caption:
        print("需要 --style 或 --caption（--list-styles 查看预设）")
        return 2
    preset = get_preset(args.style) if args.style else None
    caption = args.caption or preset.caption
    strength = args.strength if args.strength is not None else (
        preset.strength if preset else 0.55)
    accomp_gain = preset.accomp_gain if preset else 0.95

    # ACE-Step 服务探活：不在就如实报错，不做静默降级
    try:
        info = acestep_client.health(args.api_url)
    except acestep_client.AceStepError as exc:
        print("ACE-Step 服务不可用（%s）：%s" % (args.api_url, exc))
        print("先启动：third_party/ACE-Step-1.5-portable 下的 start_api_server.bat")
        return 3
    log.info("ACE-Step 在线：%s", info.get("version") or info.get("service"))

    work = Path(args.workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)

    # ---- 人声/伴奏 ----
    if args.vocal and args.accomp:
        vocal_path, accomp_path = Path(args.vocal).resolve(), Path(args.accomp).resolve()
        if not vocal_path.is_file() or not accomp_path.is_file():
            print("--vocal / --accomp 文件不存在")
            return 2
    else:
        if not args.song:
            print("需要 --song，或同时给 --vocal 与 --accomp")
            return 2
        song = Path(args.song).resolve()
        vocal_path = work / "vocal.wav"
        accomp_path = work / "accomp.wav"
        if not (vocal_path.is_file() and accomp_path.is_file()):
            log.info("分离人声/伴奏（SoulX karaoke）…")
            t = time.time()
            rvc_pipeline.separate_vocals(str(song), str(vocal_path), str(accomp_path),
                                         str(Path(args.soulx_repo).resolve()),
                                         str(Path(args.soulx_python).resolve()), log=log)
            log.info("分离完成 %.1fs", time.time() - t)
        else:
            log.info("复用已分离的 vocal/accomp：%s", work)

    vocal = _slice(_read(vocal_path), args.start_seconds, args.max_seconds)
    accomp = _slice(_read(accomp_path), args.start_seconds, args.max_seconds)
    n = min(len(vocal), len(accomp))
    vocal, accomp = vocal[:n], accomp[:n]
    if n < SR:
        print("音频太短（<1s）")
        return 2
    dur = n / SR
    log.info("处理区间 %.1fs，共 %.1fs", args.start_seconds, dur)

    accomp_mono = accomp.mean(axis=1).astype(np.float32)
    if accomp_mono.ndim > 1:
        accomp_mono = accomp_mono.mean(axis=1)
    src_wav = work / "accomp_slice.wav"
    import soundfile as sf
    sf.write(str(src_wav), accomp_mono, SR)

    log.info("ACE-Step cover（style=%s, strength=%.2f, %.1fs）…",
             args.style or "custom", strength, dur)
    t = time.time()
    meta = acestep_client.restyle(
        src_wav, work / "restyled_accomp.wav",
        caption=caption, strength=strength, duration=dur,
        instrumental=True, base_url=args.api_url, model=args.model,
        on_progress=lambda st, el: log.info("  ACE-Step 状态=%s %.0fs", st, el),
    )
    log.info("伴奏重编曲完成 %.1fs -> %s", time.time() - t, meta["out"])

    new_acc = _read(Path(meta["out"]))
    m = min(len(vocal), len(new_acc))
    if abs(len(new_acc) - n) > SR // 2:
        log.warning("重编曲长度差 %.2fs，按较短的裁剪（不做变速对齐）",
                    abs(len(new_acc) - n) / SR)
    vocal, new_acc = vocal[:m], new_acc[:m]
    voc_mono = _normalize(vocal.mean(axis=1), 0.12)
    acc = new_acc if new_acc.shape[1] == 2 else np.stack(
        [new_acc.mean(axis=1)] * 2, axis=1)
    mixed = rvc_pipeline.mix(voc_mono, acc.T, accomp_gain=accomp_gain, limit=0.98)

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_path), mixed.T, SR)
    mp3 = _mp3(out_path) if args.mp3 else None
    meta_path = out_path.with_suffix(".json")
    meta_path.write_text(json.dumps({
        "style": args.style, "caption": caption, "strength": strength,
        "duration_s": round(m / SR, 2), "out": str(out_path),
        "mp3": str(mp3) if mp3 else None, "acestep": meta,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("成品 -> %s%s", out_path, (" / %s" % mp3) if mp3 else "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
