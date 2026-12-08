"""RVC 翻唱端到端流水线 CLI。

输入一首任意歌曲 + 一个训练好的 RVC 模型 → 输出目标音色的翻唱成品。

全流程（与手工跑通的剑魔 Teeth 全曲版完全一致）：
    歌曲 → [karaoke 人声分离] → 干声 + 伴奏
         → [RVC 转换]          → 目标音色人声
         → [低通柔化 + 噪声门]  → 去电音/压静音段电流声
         → [mid/side 净化伴奏]  → 压残留原唱
         → [响度对齐 + 混音]    → 成品 wav

环境说明（2026-11-21 起统一）：
    - 人声分离走 SoulX karaoke 模型，子进程调用。
    - RVC 推理 + 后处理在本进程内 import torch（RVCInferCore）。
    - 两者共用统一 ML 环境 ``ldt-mvp/.venv-ml``（torch 2.6.0+cu124）。
      API 主进程（py313）不跑本 CLI，也不实例化 RVCInferCore。

用法（用统一 ML 环境的 python 跑）：
    .venv-ml\\Scripts\\python.exe -m services.singing.rvc_cover ...
    python -m services.singing.rvc_cover \
        --song  data/raw/singing/teeth.mp3 \
        --model assets/weights/<voice-model>.pth \
        --out   out/rvc/cover_teeth.wav \
        [--pitch 0] [--index-rate 0.75] [--protect 0.33] [--no-mix]

    # 也支持跳过分离（已有干声时）：
    python -m services.singing.rvc_cover --dry vocal.wav --no-separate ...
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

import numpy as np

# rvc 推理 + 流水线都需在 ldt-mvp 根可被 import
_LDT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _LDT not in sys.path:
    sys.path.insert(0, _LDT)

from services.singing import rvc_pipeline  # noqa: E402
from services.singing.svc_rvc_sing import RVCInferCore  # noqa: E402
from services.singing.soulx_singer import SoulXSingerEngine  # noqa: E402
from libs.singing_packets import MelodySegment  # noqa: E402

log = logging.getLogger("rvc_cover")

# 默认环境/路径（可被参数覆盖）。third_party 按仓库相对位置推——
# 默认值全部由项目根派生，避免目录迁移后写死路径失效。
_THIRD = os.path.join(os.path.dirname(_LDT), "third_party")
DEF_SOULX_REPO = os.path.join(_THIRD, "SoulX-Singer")
# 复用引擎自己的探测逻辑（libs/pyenv：LDT_ML_PYTHON → .venv-ml）。
# 之前写死 conda 路径，conda 卸载后分离子进程直接 FileNotFoundError。
DEF_SOULX_PY = SoulXSingerEngine._default_python()
DEF_RVC_ROOT = os.path.join(_THIRD, "Retrieval-based-Voice-Conversion-WebUI")


def _load_audio(path, sr, mono):
    import librosa
    y, _ = librosa.load(path, sr=sr, mono=mono)
    return y


def run(args) -> str:
    sr = 44100  # 成品采样率
    work = os.path.abspath(args.workdir)
    os.makedirs(work, exist_ok=True)
    stem = os.path.splitext(os.path.basename(args.song or args.dry))[0]

    # ---- 1. 人声分离（或复用现成干声） ----
    if args.no_separate:
        dry_path = args.dry
        accomp_path = args.accomp
        if not dry_path:
            raise SystemExit("--no-separate 需提供 --dry")
        log.info("[1/5] 跳过分离，用现成干声: %s", dry_path)
    else:
        dry_path = os.path.join(work, f"{stem}_vocal.wav")
        accomp_path = os.path.join(work, f"{stem}_accomp.wav")
        log.info("[1/5] 人声分离: %s", args.song)
        rvc_pipeline.separate_vocals(
            args.song, dry_path, accomp_path,
            soulx_repo=args.soulx_repo, python_exe=args.soulx_py, log=log,
        )

    # ---- 2. RVC 转换 ----
    log.info("[2/5] RVC 转换: model=%s pitch=%d", os.path.basename(args.model), args.pitch)

    class _Cfg:
        rvc_root = args.rvc_root
        rvc_model = args.model
        rvc_index = args.index
        speaker_id = args.speaker_id

    eng = RVCInferCore(log=log)
    eng.load(_Cfg())
    # 用引擎内部 _convert 直接拿整段（避免再切片），保持与 stream 同款后处理解耦
    rvc_sr, vocal = eng._convert(
        dry_path, args.pitch, args.f0_method, args.index_rate, 1.0, args.protect,
    )
    eng.close()
    log.info("       转换完成: sr=%d dur=%.1fs", rvc_sr, len(vocal) / rvc_sr)

    # ---- 3. 低通柔化 + 噪声门（重采样到成品 sr）----
    log.info("[3/5] 低通柔化 + 噪声门")
    import librosa
    if rvc_sr != sr:
        vocal = librosa.resample(vocal, orig_sr=rvc_sr, target_sr=sr)
    ref = _load_audio(dry_path, sr, mono=True)
    vocal = rvc_pipeline.lowpass(vocal, sr, cutoff=args.lowpass)
    n = min(len(vocal), len(ref))
    vocal, ref = vocal[:n], ref[:n]
    vocal, gate = rvc_pipeline.noise_gate(vocal, ref, sr, thresh=args.gate_thresh)
    # 对齐伴奏长度
    if args.no_separate and not accomp_path:
        accomp = None
    else:
        accomp = _load_audio(accomp_path, sr, mono=False)
    # 纯人声干声落盘（可选）
    if args.save_vocal:
        import soundfile as sf
        voc_out = os.path.join(work, f"{stem}_rvc_vocal.wav")
        sf.write(voc_out, vocal, sr)
        log.info("       纯人声 -> %s", voc_out)

    # ---- 4 + 5. 净化伴奏 + 混音 ----
    if args.no_mix or accomp is None:
        log.info("[4/5] 跳过混音（--no-mix 或无伴奏），输出纯人声")
        out = vocal if vocal.ndim > 1 else vocal
        import soundfile as sf
        # 混音分支下面有 mkdir，这条原来漏了——输出目录不存在时
        # 推理跑完几十秒才在 sf.write 报 LibsndfileError，很浪费。
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        sf.write(args.out, out, sr)
        return args.out
    log.info("[4/5] mid/side 净化伴奏 (mid×%.2f)", args.mid_gain)
    if accomp.ndim == 1:
        accomp = np.stack([accomp, accomp])
    m = min(accomp.shape[1], n)
    accomp = accomp[:, :m]
    vocal = vocal[:m]
    ref = ref[:m]
    gate = gate[:m]
    acc_clean = rvc_pipeline.clean_accompaniment(accomp, mid_gain=args.mid_gain)

    log.info("[5/5] 响度对齐 + 混音")
    vocal = rvc_pipeline.align_loudness(vocal, ref, gate, target_ratio=args.loud_ratio)
    mix = rvc_pipeline.mix(vocal, acc_clean, accomp_gain=args.accomp_gain, limit=0.98)
    import soundfile as sf
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    sf.write(args.out, mix.T, sr)
    log.info("       成品 -> %s (rms=%.3f)", args.out,
             float(np.sqrt(np.mean(mix ** 2))))
    return args.out


def build_parser():
    p = argparse.ArgumentParser(description="RVC 翻唱端到端流水线")
    p.add_argument("--song", help="任意歌曲路径（需分离）")
    p.add_argument("--model", required=True, help="RVC .pth 模型路径")
    p.add_argument("--out", required=True, help="输出成品 wav 路径")
    p.add_argument("--index", default="", help="RVC .index 路径（默认按模型名自动匹配）")
    p.add_argument("--speaker-id", type=int, default=0)
    p.add_argument("--pitch", type=int, default=0, help="半音变调，默认 0 保原调")
    p.add_argument("--f0-method", default="rmvpe")
    p.add_argument("--index-rate", type=float, default=0.75)
    p.add_argument("--protect", type=float, default=0.33)
    # 分离
    p.add_argument("--no-separate", action="store_true", help="跳过分离，用现成干声")
    p.add_argument("--dry", default="", help="现成干声（--no-separate 时必填）")
    p.add_argument("--accomp", default="", help="现成伴奏（可选）")
    # 后处理
    p.add_argument("--lowpass", type=float, default=9000.0, help="人声低通截止 Hz")
    p.add_argument("--gate-thresh", type=float, default=0.01, help="噪声门阈值")
    p.add_argument("--mid-gain", type=float, default=0.18, help="伴奏 mid 衰减比")
    p.add_argument("--loud-ratio", type=float, default=1.05, help="响度对齐目标比")
    p.add_argument("--accomp-gain", type=float, default=0.95, help="伴奏混入增益")
    p.add_argument("--no-mix", action="store_true", help="只出纯人声，不混伴奏")
    p.add_argument("--save-vocal", action="store_true", help="额外保存纯人声干声")
    # 环境
    p.add_argument("--workdir", default=os.path.join(_LDT, "out", "rvc_work"))
    p.add_argument("--soulx-repo", default=DEF_SOULX_REPO)
    p.add_argument("--soulx-py", default=DEF_SOULX_PY)
    p.add_argument("--rvc-root", default=DEF_RVC_ROOT)
    return p


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    if not args.no_separate and not args.song:
        raise SystemExit("需 --song（分离模式）或 --no-separate --dry（复用干声）")
    out = run(args)
    print("COVER_OK " + out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
