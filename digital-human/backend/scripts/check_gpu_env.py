# -*- coding: utf-8 -*-
"""GPU 运行环境自检。

用途
----
回答一个问题：**这台机器现在能不能真的跑 Wav2Lip？**

之所以单独写一个脚本，是因为这个项目里「环境看起来能用」和「真能用」差很远：
  * 系统 Python 3.13 装了 fastapi/pytest，但**没有 torch**，AVATAR 会静默降级成静态人像；
  * 装了 torch 但装成 CPU 版时，`import torch` 成功、`torch.cuda.is_available()` 是 False，
    推理会跑到 CPU 上，720p 下慢到没法用，日志里却一切正常；
  * 权重文件存在但内容坏掉（曾经从 HF 下到 163KB 的 HTML 拦截页）时，
    只有 `torch.load` 那一步才会暴露。

所以这里逐项检查，不通过就明确说缺什么、怎么修，退出码非 0。

用法
----
    <venv-gpu>/Scripts/python.exe scripts/check_gpu_env.py
    <venv-gpu>/Scripts/python.exe scripts/check_gpu_env.py --load-weights

`--load-weights` 会真的 `torch.load` 一次权重并比对网络结构（约 3 秒、占 400MB 内存），
不加时只做文件大小与魔数检查。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

OK = "[ OK ]"
BAD = "[FAIL]"
WARN = "[WARN]"

# 官方 wav2lip.pth 的字节数（Nekochu/Wav2Lip、numz/wav2lip_studio 两份转存一致）。
# 用「精确字节数」而不是「>100MB」来判断，是因为踩过坑：
# 下回来的 163KB 文件是代理拦截页，尺寸检查是唯一能在加载前发现它的手段。
WAV2LIP_EXPECTED_SIZE = 435_807_851
WAV2LIP_GAN_SIZE = 435_801_865


class Report:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.warnings: list[str] = []

    def ok(self, msg: str) -> None:
        print(f"{OK} {msg}")

    def bad(self, msg: str, fix: str = "") -> None:
        print(f"{BAD} {msg}")
        if fix:
            print(f"       修法: {fix}")
        self.failures.append(msg)

    def warn(self, msg: str) -> None:
        print(f"{WARN} {msg}")
        self.warnings.append(msg)


def check_python(r: Report) -> None:
    v = sys.version_info
    print(f"\n--- Python ---")
    print(f"     解释器: {sys.executable}")
    if v < (3, 9):
        r.bad(f"Python {v.major}.{v.minor} 过旧，torch 2.x 需要 >=3.9")
        return
    if v >= (3, 13):
        # 不是硬失败：torch 2.6+ 开始支持 3.13，但生态里 librosa/opencv 的
        # 预编译轮子往往滞后。这里只提示，交给下面的 torch 实际可用性判定。
        r.warn(f"Python {v.major}.{v.minor} 偏新，部分预编译轮子可能缺失"
               f"（推荐 3.11/3.12）")
    else:
        r.ok(f"Python {v.major}.{v.minor}.{v.micro}")


def check_torch(r: Report) -> bool:
    print(f"\n--- PyTorch / CUDA ---")
    try:
        import torch
    except ImportError:
        r.bad("没有 torch —— AVATAR 会降级成静态人像（嘴不会动）",
              r"scripts\setup_gpu_env.bat 或参考 requirements-gpu.runtime.txt")
        return False

    r.ok(f"torch {torch.__version__}")

    # CPU 版 torch 是最容易「装上了却没用」的形态：import 成功、能推理，
    # 只是每秒 0.2 帧。必须显式区分，否则用户会以为是自己电脑慢。
    cuda_ver = getattr(torch.version, "cuda", None)
    if cuda_ver is None:
        r.bad(f"装的是 CPU 版 torch（torch.version.cuda=None）—— 无法用 GPU 推理",
              "卸载后从 https://download.pytorch.org/whl/cu124 装 +cu124 版本")
        return False
    r.ok(f"编译时 CUDA {cuda_ver}")

    if not torch.cuda.is_available():
        r.bad("torch.cuda.is_available() = False —— 驱动/运行时对不上",
              "先跑 nvidia-smi 确认驱动正常；再确认装的 wheel 的 cuXXX 不高于驱动支持的版本")
        return False

    n = torch.cuda.device_count()
    for i in range(n):
        name = torch.cuda.get_device_name(i)
        props = torch.cuda.get_device_properties(i)
        total = props.total_memory / 1024 ** 3
        r.ok(f"GPU{i}: {name}  {total:.1f} GiB  sm_{props.major}{props.minor}")

    # 真跑一次矩阵乘：CUDA 上下文能初始化 ≠ 内核能执行（驱动/算力不匹配时常在这炸）。
    try:
        a = torch.randn(512, 512, device="cuda")
        t0 = torch.cuda.Event(enable_timing=True)
        t1 = torch.cuda.Event(enable_timing=True)
        t0.record()
        for _ in range(20):
            a = a @ a
        t1.record()
        torch.cuda.synchronize()
        ms = t0.elapsed_time(t1) / 20
        r.ok(f"GPU 矩阵乘实测 {ms:.2f} ms/次（512×512×20）—— 内核可执行")
        del a
        torch.cuda.empty_cache()
    except Exception as e:                                   # noqa: BLE001
        r.bad(f"GPU 内核执行失败: {type(e).__name__}: {e}")
        return False

    # fp16：wav2lip.py 里 .half() 是写死的，不支持 fp16 的卡会直接报错。
    try:
        x = torch.randn(64, 64, device="cuda", dtype=torch.float16)
        _ = x @ x
        r.ok("fp16 运算可用（wav2lip.py 依赖 .half()）")
        del x
        torch.cuda.empty_cache()
    except Exception as e:                                   # noqa: BLE001
        r.bad(f"fp16 不可用: {e} —— wav2lip.py 会在这里崩")

    return True


def check_deps(r: Report) -> None:
    print(f"\n--- 推理依赖 ---")
    try:
        import numpy as np
        major = int(np.__version__.split(".")[0])
        if major >= 2:
            r.warn(f"numpy {np.__version__} —— 本项目的 cosyvoice 链钉 <2，"
                   f"若要共用同一环境请降到 1.26.x")
        else:
            r.ok(f"numpy {np.__version__}")
    except ImportError:
        r.bad("没有 numpy")

    try:
        import cv2
        r.ok(f"opencv {cv2.__version__}")
    except ImportError:
        r.bad("没有 opencv —— wav2lip.py 的 resize 与 AvatarService 读图都要用",
              "uv pip install opencv-python")

    try:
        import librosa
        r.ok(f"librosa {librosa.__version__}")
    except ImportError:
        r.bad("没有 librosa —— Wav2Lip 的 80 维 mel 特征由它计算",
              "uv pip install librosa")


def check_weights(r: Report, load: bool) -> None:
    print(f"\n--- Wav2Lip 权重 ---")
    candidates = [ROOT / "models" / "avatar" / "wav2lip.pth",
                  ROOT / "models" / "avatar" / "wav2lip_gan.pth"]
    path = next((p for p in candidates if p.exists()), None)
    if path is None:
        r.bad("models/avatar/ 下没有 wav2lip.pth —— 引擎会降级为静态人像",
              "官方无公开直链（声明的使用范围：个人/研究/非商用）。"
              "可用镜像：https://hf-mirror.com/Nekochu/Wav2Lip/resolve/main/wav2lip.pth")
        return

    size = path.stat().st_size
    if size in (WAV2LIP_EXPECTED_SIZE, WAV2LIP_GAN_SIZE):
        r.ok(f"{path.name}  {size:,} 字节（与官方一致）")
    elif size < 10 * 1024 * 1024:
        # 踩过的坑：代理把请求拦成 HTML 页，落盘 163KB，torch.load 时才炸。
        head = path.read_bytes()[:64]
        hint = "内容是 HTML/文本，不是权重" if b"<" in head[:8] or b"html" in head.lower() else "文件过小"
        r.bad(f"{path.name} 只有 {size:,} 字节 —— {hint}",
              "删掉重下；下载后先比对字节数再加载")
        return
    else:
        r.warn(f"{path.name} {size:,} 字节，与官方已知值不符（可能被重新序列化过）")

    if not load:
        print("     （加 --load-weights 可实际加载并比对网络结构）")
        return

    try:
        import torch
        from services.avatar.models_wav2lip import Wav2Lip
    except ImportError:
        print("     （torch / 网络定义不可用，跳过实际加载）")
        return

    try:
        state = torch.load(str(path), map_location="cpu", weights_only=False)
        state = state.get("state_dict", state)
        state = {k.removeprefix("module."): v for k, v in state.items()}
        net = Wav2Lip()
        missing, unexpected = net.load_state_dict(state, strict=False)
        if missing or unexpected:
            r.bad(f"权重与网络结构不匹配：缺 {len(missing)} 项 / 多 {len(unexpected)} 项",
                  "检查是否是官方 Wav2Lip 权重（不是 Wav2Lip-HD / 别的分支）")
        else:
            r.ok(f"权重可加载，{len(state)} 个张量与网络完全匹配")
    except Exception as e:                                   # noqa: BLE001
        r.bad(f"权重加载失败: {type(e).__name__}: {e}")


def main() -> int:
    ap = argparse.ArgumentParser(description="GPU 运行环境自检")
    ap.add_argument("--load-weights", action="store_true",
                    help="实际 torch.load 权重并比对网络结构（更慢但更可信）")
    args = ap.parse_args()

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    print("=" * 68)
    print("Digital Human GPU 环境自检")
    print("=" * 68)

    r = Report()
    check_python(r)
    has_gpu = check_torch(r)
    check_deps(r)
    check_weights(r, args.load_weights)

    print("\n" + "=" * 68)
    if r.failures:
        print(f"结论：{len(r.failures)} 项不通过 —— 现在跑不了 GPU 口型推理")
        for f in r.failures:
            print(f"  - {f}")
    elif not has_gpu:
        print("结论：依赖齐了但 GPU 不可用")
    else:
        print("结论：GPU 口型推理链路就绪")
    if r.warnings:
        print(f"另有 {len(r.warnings)} 项提示（不阻塞）")
    print("=" * 68)
    return 1 if r.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
