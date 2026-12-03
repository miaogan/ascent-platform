# -*- coding: utf-8 -*-
"""torch / GPU 环境自检 —— 用来证明「后端真的能用显卡跑 CosyVoice」。

背景：系统 Python 3.13 没装 torch，用它起后端不会报错，只会在 /health 里
静默把 tts.engine 变成 EdgeTTS（CPU + 联网），GPU 全程不动。这种降级
从日志里看不出来，所以需要一个 2 秒钟能跑完的自检。

用法（必须用目标环境的解释器跑）：

    <path-to-target-python> scripts/check_torch_env.py

退出码：0 = 关键项全过；1 = 有关键项失败。WARN 不影响退出码。
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK, WARN, FAIL = "OK  ", "WARN", "FAIL"
_issues: list[str] = []


def line(status: str, label: str, detail: str = "") -> None:
    print(f"[{status}] {label:22s} {detail}")
    if status == FAIL:
        _issues.append(label)


def check_import(name: str, critical: bool = True) -> bool:
    try:
        mod = importlib.import_module(name)
        line(OK, name, getattr(mod, "__version__", "-"))
        return True
    except Exception as e:                                   # noqa: BLE001
        line(FAIL if critical else WARN, name, f"{type(e).__name__}: {e}"[:90])
        return False


def main() -> int:
    print(f"解释器 {sys.executable}")
    print(f"Python {sys.version.split()[0]}")

    # ---- torch：最关键的一项
    if not check_import("torch"):
        print("\n结论：这个解释器没有 torch —— 用它起后端只会退到 EdgeTTS。")
        return 1
    import torch

    cuda = torch.cuda.is_available()
    line(OK if cuda else FAIL, "cuda.is_available()", str(cuda))
    if cuda:
        idx = torch.cuda.current_device()
        props = torch.cuda.get_device_properties(idx)
        line(OK, "device", f"{props.name} · {props.total_memory / 1024**3:.1f} GB")
        try:
            x = torch.randn(512, 512, device="cuda")
            line(OK, "cuda 矩阵乘", f"{(x @ x).sum().item():.1f}")
        except Exception as e:                               # noqa: BLE001
            line(FAIL, "cuda 矩阵乘", f"{type(e).__name__}: {e}"[:90])

    # ---- 后端运行时依赖（缺了起不来或测试跑不了）
    for m in ("numpy", "yaml", "fastapi", "uvicorn", "pydantic", "pypinyin",
              "soundfile", "edge_tts", "websockets"):
        check_import(m)

    # ---- onnxruntime：CosyVoice 的说话人向量走 ONNX。CPU 版能跑，
    #      但会在日志里刷 CUDAExecutionProvider 不可用的警告，且多占一份 CPU。
    try:
        import onnxruntime as ort
        provs = ort.get_available_providers()
        has_cuda = "CUDAExecutionProvider" in provs
        line(OK if has_cuda else WARN, "onnxruntime", f"{ort.__version__} · {provs}")
        if not has_cuda:
            print("       → 说话人向量走 CPU。实测 CV3 暖机后 RTF≈0.3，够用；")
            print("         装 onnxruntime-gpu 还需另配 cuDNN 8，否则只是多一条")
            print("         EP Error 回退日志，并不会真的上显卡（2026-11-09 实测）")
    except Exception as e:                                   # noqa: BLE001
        line(WARN, "onnxruntime", f"{type(e).__name__}: {e}"[:90])

    # ---- CosyVoice 源码与权重：缺了同样是「静默退到 Edge」
    try:
        import yaml
        cfg = yaml.safe_load((ROOT / "configs" / "default.yaml").read_text(encoding="utf-8"))
        d = cfg.get("dialogue") or {}
        model_dir = Path(d.get("tts_model_dir") or "")
        cv_root = Path(d.get("tts_cosyvoice_root") or "")
        for label, p in (("tts_model_dir", model_dir), ("tts_cosyvoice_root", cv_root)):
            full = p if p.is_absolute() else (ROOT / p)
            exists = bool(str(p)) and full.exists()
            line(OK if exists else FAIL, label, str(full))
        prompt = Path(d.get("tts_prompt_wav") or "")
        prompt = prompt if prompt.is_absolute() else ROOT / prompt
        has_prompt = prompt.exists() and bool((d.get("tts_prompt_text") or "").strip())
        line(OK if has_prompt else WARN, "参考音 + 逐字稿",
             f"{prompt.name} · 转录{'有' if has_prompt else '缺'}")
        line(OK, "配置的 tts_engine", str(d.get("tts_engine") or "-"))
    except Exception as e:                                   # noqa: BLE001
        line(WARN, "configs/default.yaml", f"{type(e).__name__}: {e}"[:90])

    if _issues:
        print("\n结论：有关键项失败 → " + "，".join(_issues))
        return 1
    print("\n结论：这个环境可以用 GPU 跑 CosyVoice。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
