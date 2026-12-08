"""RVC singing 子进程 worker——在 ml venv（有 torch）里跑一次完整转换。

被 ``services.singing.svc_rvc_sing.RVCSingEngine`` 在主进程（py313，无 torch）
里以子进程方式调用：

    <ml-python> rvc_worker.py --input dry.wav --ref ref.wav --output out.wav
        --rvc-root <RVC-WebUI 根> --model <ckpt.pth> --index <.index|空>
        --speaker-id 0 --pitch 0 --f0-method rmvpe
        --index-rate 0.75 --rms-mix-rate 1.0 --protect 0.33

成功时 stdout 打印 ``RVC_WORKER_OK sr=... samples=...``（编排器以该标记判定
成功，与 SoulX 探活的 'ok' 标记同一约定），并把转换结果（含低通 + 噪声门）
写成 16-bit wav。任何失败都带着 stderr 退出，由编排器转成
SingingEngineError 上浮——不许静默。

也可手动单测一条链路：
    .venv-ml\\Scripts\\python.exe services\\singing\\rvc_worker.py --input ...
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

# 让 services.* 可 import（worker 以脚本方式跑，不在包上下文里）
_LDT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _LDT not in sys.path:
    sys.path.insert(0, _LDT)

from services.singing.svc_rvc_sing import RVCInferCore  # noqa: E402


def build_parser():
    p = argparse.ArgumentParser(description="RVC singing 子进程 worker")
    p.add_argument("--input", required=True, help="目标干声（已切片）wav")
    p.add_argument("--ref", required=True, help="噪声门参考干声 wav")
    p.add_argument("--output", required=True, help="输出 wav 路径")
    p.add_argument("--rvc-root", required=True, help="RVC-WebUI 项目根")
    p.add_argument("--model", required=True, help="RVC .pth 权重路径")
    p.add_argument("--index", default="", help="RVC .index 路径（空 = 按模型名自动匹配）")
    p.add_argument("--speaker-id", type=int, default=0)
    p.add_argument("--pitch", type=int, default=0)
    p.add_argument("--f0-method", default="rmvpe")
    p.add_argument("--index-rate", type=float, default=0.75)
    p.add_argument("--rms-mix-rate", type=float, default=1.0)
    p.add_argument("--protect", type=float, default=0.33)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("rvc_worker")

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cfg = SimpleNamespace(
        rvc_root=args.rvc_root,
        rvc_model=args.model,
        rvc_index=args.index,
        speaker_id=args.speaker_id,
    )
    core = RVCInferCore(log=log)
    core.load(cfg)   # 内部会 chdir 到 rvc_root（仅本子进程）
    sr, vocal = core.convert_full(
        args.input, args.ref, args.pitch, args.f0_method,
        args.index_rate, args.rms_mix_rate, args.protect,
    )

    import soundfile as sf
    sf.write(str(out_path), vocal, sr)
    log.info("写出 %s (sr=%d dur=%.2fs peak=%.3f)",
             out_path, sr, len(vocal) / sr, float(abs(vocal).max()))
    core.close()

    print("RVC_WORKER_OK sr=%d samples=%d" % (sr, len(vocal)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
