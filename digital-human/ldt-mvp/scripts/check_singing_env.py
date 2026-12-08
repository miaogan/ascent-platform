"""唱歌环境自检（必须在统一 ML 环境 `.venv-ml` 下跑）。

为什么单独做：SoulX 官方锁 torch 2.2.0、RVC 官方要 2.7.1+cu128，conda 卸载后
整条链路静默失效——报错只说"python.exe 未找到"，看不出该装什么。这里一次性
把解释器、torch/CUDA、三方包、权重、三个入口 import 全查完，一条说清缺什么。

用法：
    .venv-ml\\Scripts\\python.exe scripts\\check_singing_env.py
    .venv-ml\\Scripts\\python.exe scripts\\check_singing_env.py --synth   # 真跑 6 秒 SVC

通常不用单独跑：`scripts\\check_ml_env.py` 会子进程调它 + check_tts_env.py。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
SOULX = WORKSPACE / "third_party" / "SoulX-Singer"
RVC = WORKSPACE / "third_party" / "Retrieval-based-Voice-Conversion-WebUI"

results: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "", fix: str = "") -> None:
    results.append((bool(ok), name, detail if ok else (detail + "  修法：" + fix).strip()))


def probe(code: str, cwd: Path) -> tuple[bool, str]:
    """在指定 cwd 下跑一段 import 探针，返回 (是否成功, 错误摘要)。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(cwd) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        out = subprocess.run([sys.executable, "-c", code], cwd=str(cwd),
                             capture_output=True, text=True, timeout=180, env=env)
    except Exception as e:                                  # noqa: BLE001
        return False, str(e)
    if out.returncode == 0:
        return True, ""
    lines = [l.strip() for l in out.stderr.splitlines() if l.strip()]
    return False, (lines[-1] if lines else "退出码 %s" % out.returncode)[:240]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--synth", action="store_true", help="真跑 6 秒 SVC 合成（约 1 分钟）")
    args = ap.parse_args(argv)

    print("=" * 72)
    print("唱歌环境自检", sys.executable)
    print("=" * 72)

    ok311 = sys.version_info[:2] == (3, 11)
    check("Python 3.11", ok311,
          ".".join(map(str, sys.version_info[:3])),
          "跑 scripts\\setup_ml_env.bat 建 .venv-ml；主进程 py313 无 torch，不能用")

    if ok311:
        try:
            import torch
            import torchaudio
            cuda = bool(torch.cuda.is_available())
            check("torch + CUDA", cuda,
                  f"torch={torch.__version__} torchaudio={torchaudio.__version__} "
                  f"cuda={cuda} {torch.cuda.get_device_name(0) if cuda else ''}",
                  "cu124 轮子；确认 NVIDIA 驱动，或显式用 CPU（会降低速度）")
        except Exception as e:                              # noqa: BLE001
            check("torch + CUDA", False, str(e), "装 requirements-singing.runtime.txt")

        mods = ["numpy", "librosa", "soundfile", "scipy", "transformers",
                "faiss", "wandb", "omegaconf", "ml_collections", "av",
                "ffmpeg", "accelerate", "einops", "beartype", "loralib",
                "rotary_embedding_torch"]
        missing = []
        for m in mods:
            try:
                __import__(m)
            except Exception:                               # noqa: BLE001
                missing.append(m)
        check("三方依赖", not missing,
              f"{len(mods) - len(missing)}/{len(mods)} 可导入",
              "uv pip install -r requirements-singing.runtime.txt；"
              "torchaudio 从 download.pytorch.org/whl/cu124 装。缺：" + ",".join(missing))

    # 权重：三条链路各自要的东西
    rvc_weights = sorted((RVC / "assets/weights").glob("*.pth"))
    weights = [
        SOULX / "pretrained_models/SoulX-Singer/model-svc.pt",
        SOULX / "pretrained_models/SoulX-Singer-Preprocess/rmvpe/rmvpe.pt",
        SOULX / "pretrained_models/SoulX-Singer-Preprocess/mel-band-roformer-karaoke/mel_band_roformer_karaoke_becruily.ckpt",
        *rvc_weights[:1],
    ]
    absent = [str(p.relative_to(WORKSPACE)) for p in weights if not p.is_file()]
    check("权重齐备", not absent,
          f"{len(weights) - len(absent)}/{len(weights)}",
          "权重在 gitignore 下、换机器要单独备份；缺：" + ",".join(absent))

    # 三个真实入口 import（用子进程隔离，RVC 会 chdir + 改 sys.path）
    probes = [
        ("SoulX 模型定义",
         "import torch; from soulxsinger.models.soulxsinger_svc import SoulXSingerSVC;"
         " from preprocess.tools.f0_extraction import F0Extractor; print('ok')", SOULX),
        ("SoulX 人声分离",
         "from preprocess.tools.vocal_separation.model import VocalSeparator; print('ok')", SOULX),
        ("RVC 推理核心",
         "from configs.config import Config; from infer.vc.modules import VC; print('ok')", RVC),
    ]
    for name, code, cwd in probes:
        ok, err = probe(code, cwd)
        check(name, ok, "import 正常" if ok else err,
              "对照 requirements-singing.runtime.txt 补依赖；"
              "cwd 必须是对应 third_party 仓库根")

    # 路径探测：主进程 py313 也要能找到这个解释器
    sys.path.insert(0, str(ROOT))
    try:
        from services.singing.soulx_singer import SoulXSingerEngine
        found = SoulXSingerEngine._default_python()
        check("解释器探测", bool(found) and Path(found).is_file(), found or "(未找到)",
              "建 .venv-ml（scripts\\setup_ml_env.bat）或设 LDT_ML_PYTHON")
    except Exception as e:                                  # noqa: BLE001
        check("解释器探测", False, str(e), "检查 ldt-mvp 是否在 sys.path")

    # 打印
    print()
    bad = 0
    for ok, name, detail in results:
        print(f"  [{'OK' if ok else 'FAIL'}] {name:<18} {detail}")
        bad += 0 if ok else 1
    print("-" * 72)
    if bad:
        print(f"未通过 {bad} 项。先按上面 [FAIL] 项的修法处理，再跑一次。")
        return 1

    print("环境就绪。三条链路（RVC 转换 / SoulX 分离 / SoulX SVC）的 import 全通。")
    if args.synth:
        print("\n真跑 6 秒 SVC（约 1 分钟，GPU 占用）…")
        from libs.singing_packets import MelodySegment
        import numpy as np
        import soundfile as sf
        import time
        prompt = Path(os.environ.get(
            "LDT_VOICE_PROMPT", str(ROOT / "data/voices/example/prompt.wav")))
        dry = ROOT / "out/_verify/sep_vocal.wav"
        if not prompt.is_file() or not dry.is_file():
            print("缺参考音或分离干声，跳过合成。先跑一次 rvc_cover 分离。")
            return 0
        e = SoulXSingerEngine()
        e.load(type("C", (), {"soulx_repo": "", "soulx_python": "", "soulx_model": "",
                              "soulx_rmvpe": "", "soulx_device": "cuda",
                              "soulx_fp16": True, "soulx_prompt_wav": "",
                              "soulx_hf_endpoint": ""})())
        t0 = time.time()
        chunks = list(e.stream(MelodySegment(start_s=0, end_s=6), "",
                               {"source_dry_path": str(dry), "prompt_wav": str(prompt),
                                "pitch": 0}))
        audio = np.concatenate(chunks)
        out = ROOT / "out/_verify/check_synth_6s.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), audio, 24000)
        dur = len(audio) / 24000
        print(f"合成 OK: {dur:.1f}s / {time.time()-t0:.1f}s = "
              f"{dur/(time.time()-t0):.2f}x 实时, peak={np.abs(audio).max():.3f} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
