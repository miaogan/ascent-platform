# -*- coding: utf-8 -*-
"""统一环境（.venv-ml）自检 —— 一条命令验完所有重负载能力。

2026-11-21 把 .venv-gpu / .venv-tts / .venv-singing 三套合并成一套 .venv-ml
（151 包，py3.11 + torch 2.6.0+cu124，省约 10GB）。这个脚本是合并后的**统一入口**：
依次跑 singing 与 TTS 两个子自检，任何一个失败就整体失败。

为什么用子进程而不是直接 import 两个 main()：
两个自检脚本都会往 sys.path 插路径、import 同名三方包，放同一进程里会互相污染。
子进程完全隔离，代价只是多起两次解释器（几秒）。

用法（用统一环境的解释器）
--------------------------
    .venv-ml\\Scripts\\python.exe scripts\\check_ml_env.py
    .venv-ml\\Scripts\\python.exe scripts\\check_ml_env.py --synth   # 真跑合成验收

--synth 会同时让两个子自检真跑（SVC 6s + Kokoro 两句话），约 1~2 分钟。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(name: str, script: str, synth: bool) -> int:
    cmd = [sys.executable, str(ROOT / "scripts" / script)]
    if synth:
        cmd.append("--synth")
    print("\n" + "#" * 72)
    print(f"#  {name}")
    print("#" * 72)
    r = subprocess.run(cmd, cwd=str(ROOT))   # 子进程继承当前解释器（.venv-ml）
    return r.returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="统一环境 .venv-ml 自检")
    ap.add_argument("--synth", action="store_true",
                    help="真跑合成验收（SVC 6s + Kokoro 两句话，约 1~2 分钟）")
    ap.add_argument("--only", choices=("singing", "tts", "all"), default="all",
                    help="只跑其中一项（默认 all）")
    args = ap.parse_args(argv)

    print("=" * 72)
    print(f"统一环境自检（{sys.executable}）")
    print("=" * 72)

    results: list[tuple[str, int]] = []
    if args.only in ("singing", "all"):
        results.append(("唱歌 / SoulX+RVC", run("唱歌环境", "check_singing_env.py", args.synth)))
    if args.only in ("tts", "all"):
        results.append(("TTS / Kokoro", run("零素材 TTS", "check_tts_env.py", args.synth)))

    print("\n" + "=" * 72)
    print("汇总")
    print("=" * 72)
    failed = 0
    for name, rc in results:
        print(f"  [{'OK' if rc == 0 else 'FAIL'}] {name}  (exit={rc})")
        failed += 1 if rc else 0
    if failed:
        print(f"\n{failed} 项未通过，按上面各项的「修法」处理。")
        return 1
    print("\n统一环境就绪。四条链路（Wav2Lip / Kokoro / SoulX / RVC）依赖全通。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
