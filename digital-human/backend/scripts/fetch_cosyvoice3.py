"""下载 Fun-CosyVoice3-0.5B-2512 推理权重（ModelScope，跳过 RL/TRT 大文件）。

为什么要单独写：CV3 仓库整包 8.35GB，其中一半是**推理用不到**的
``llm.rl.pt``（1.93GB）和 ``flow.decoder.estimator.fp32.onnx``（1.26GB TRT），
外加一份 batch 版 speech tokenizer（0.92GB）。直播链路只需要：

    llm.pt / flow.pt / hift.pt / campplus.onnx
    speech_tokenizer_v3.onnx / cosyvoice3.yaml / configuration.json
    CosyVoice-BlankEN/（Qwen 底座分词器等）

合计约 4.9GB。HF 在本机超时，ModelScope 可达（实测 200），所以默认走 ModelScope。

用法（在 ``backend`` 下）：
    python scripts/fetch_cosyvoice3.py --dry-run   # 只打印计划
    python scripts/fetch_cosyvoice3.py             # 真下载（~4.9GB）
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]      # backend/
MODEL_ID = "FunAudioLLM/Fun-CosyVoice3-0.5B-2512"
TARGET = ROOT / "models" / "tts" / "Fun-CosyVoice3-0.5B-2512"

ALLOW = [
    "llm.pt",
    "flow.pt",
    "hift.pt",
    "campplus.onnx",
    "speech_tokenizer_v3.onnx",
    "cosyvoice3.yaml",
    "configuration.json",
    "CosyVoice-BlankEN/**",
]

REQUIRED = [
    "llm.pt",
    "flow.pt",
    "hift.pt",
    "campplus.onnx",
    "speech_tokenizer_v3.onnx",
    "cosyvoice3.yaml",
]
MIN_BYTES = 500_000_000          # 与 services/audio/tts._weights_present 同口径


def _verify(target: Path) -> tuple[bool, str]:
    if not target.is_dir():
        return False, "目录不存在：%s" % target
    missing = [f for f in REQUIRED if not (target / f).is_file()]
    if missing:
        return False, "缺文件：%s" % ", ".join(missing)
    total = sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
    if total < MIN_BYTES:
        return False, "权重总量只有 %.0fMB，疑似没下完" % (total / 1e6)
    if not (target / "CosyVoice-BlankEN").is_dir():
        return False, "缺 CosyVoice-BlankEN/（Qwen 底座）"
    return True, "%.1fGB" % (total / 1e9)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="下载 Fun-CosyVoice3-0.5B-2512 权重")
    ap.add_argument("--target", default=str(TARGET))
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不联网")
    args = ap.parse_args(argv)
    target = Path(args.target)

    print("模型：%s（ModelScope）" % MODEL_ID)
    print("目标：%s" % target)
    print("只拉：%s" % ", ".join(ALLOW))
    if args.dry_run:
        return 0

    try:
        from modelscope import snapshot_download
    except Exception as exc:                                # noqa: BLE001
        print("需要 modelscope：pip install modelscope（当前：%s）" % exc)
        return 2

    target.mkdir(parents=True, exist_ok=True)
    try:
        snapshot_download(MODEL_ID, local_dir=str(target),
                          allow_patterns=ALLOW)
    except TypeError:
        # 老版 modelscope 不认 allow_patterns → 退回整包（会多下 ~3.4GB）
        print("当前 modelscope 版本不支持 allow_patterns，改为整包下载（约 8.35GB）")
        snapshot_download(MODEL_ID, local_dir=str(target))

    ok, detail = _verify(target)
    print(("✅ 权重就绪：%s" % detail) if ok else ("❌ %s" % detail))
    if ok:
        print("下一步：python scripts/cosyvoice_ab.py --engines a,b")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
