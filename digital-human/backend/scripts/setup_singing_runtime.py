# -*- coding: utf-8 -*-
"""一键准备唱歌运行时：第三方仓库 + 权重 + 环境探测 + 自检。

为什么需要这个脚本
------------------
唱歌链路要三样东西，**缺一样就静默降级成静音占位**（2026-12-10 实测验证）：
``engine: passthrough`` / ``produces_audio: False``。

    1. 两个第三方仓库：``third_party/SoulX-Singer`` 与
       ``third_party/Retrieval-based-Voice-Conversion-WebUI``
    2. 约 3 GB 权重（SoulX SVC 本体 + RMVPE），加人声分离再 +1.7 GB
    3. 能跑 torch 的解释器

本脚本把前两样下载好、第三样探测清楚，最后逐项自检并给出配置指引。

**它不做的一件事**：不替你训练 RVC 音色模型。那个需要你自己的声音
（10–30 分钟干声），脚本只能告诉你缺了、该放哪。

环境这件事必须说清楚
--------------------
代码默认找 ``.venv-ml`` 统一环境（``libs/pyenv.py``），但**两个引擎的官方
torch 要求不同**：SoulX 锁 2.2.0、RVC 要 2.7.1+cu128。
``requirements-singing.runtime.txt`` 记录过"两者在 torch 2.6.0+cu124 下都能跑"，
但那是 ``.venv-ml`` 存在时的结论。本脚本会探测**所有**可用解释器并如实报告，
包括 conda 环境——`pyenv.py` 已移除 conda 自动回退，所以用 conda 必须显式设
``LDT_ML_PYTHON``。

用法
----
    # 只检查现状，不下载任何东西
    python scripts/setup_singing_runtime.py --check

    # 缺什么补什么（clone 仓库 + 下载权重）
    python scripts/setup_singing_runtime.py

    # 连人声分离模型一起下（rvc_cover 完整流水线需要，+1.7GB）
    python scripts/setup_singing_runtime.py --with-separation

    # 已有 RVC 音色模型时，登记路径以便自检
    python scripts/setup_singing_runtime.py --rvc-model path/to/me.pth \
        --rvc-index path/to/me.index
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]          # digital-human/backend
PRODUCT = BACKEND.parent                                # digital-human
THIRD_PARTY = PRODUCT / "third_party"

SOULX_DIR = THIRD_PARTY / "SoulX-Singer"
RVC_DIR = THIRD_PARTY / "Retrieval-based-Voice-Conversion-WebUI"

SOULX_REPO = "https://github.com/Soul-AILab/SoulX-Singer.git"
RVC_REPO = "https://github.com/RVC-Boss/Retrieval-based-Voice-Conversion-WebUI.git"

# 权重：镜像优先（国内直连 huggingface.co 常被拦，引擎代码里也是这个策略）
HF_ENDPOINTS = ["https://hf-mirror.com", "https://huggingface.co"]

SOULX_WEIGHTS = [
    # (相对 SOULX_DIR 的路径, HF 仓库内路径, 最小合理字节数, 是否必需)
    ("pretrained_models/SoulX-Singer/model-svc.pt",
     "Soul-AILab/SoulX-Singer/resolve/main/model-svc.pt",
     2_000_000_000, True),
    ("pretrained_models/SoulX-Singer-Preprocess/rmvpe/rmvpe.pt",
     "Soul-AILab/SoulX-Singer-Preprocess/resolve/main/rmvpe/rmvpe.pt",
     100_000_000, True),
]
SEPARATION_WEIGHT = (
    "pretrained_models/SoulX-Singer-Preprocess/mel-band-roformer-karaoke/"
    "mel_band_roformer_karaoke_becruily.ckpt",
    "Soul-AILab/SoulX-Singer-Preprocess/resolve/main/"
    "mel-band-roformer-karaoke/mel_band_roformer_karaoke_becruily.ckpt",
    1_000_000_000,
)

OK, WARN, FAIL, TODO = "ok", "warn", "fail", "todo"
MARK = {OK: "[OK]  ", WARN: "[WARN]", FAIL: "[FAIL]", TODO: "[TODO]"}
results: list[tuple[str, str, str]] = []


def record(level: str, name: str, detail: str) -> None:
    results.append((level, name, detail))
    print(f"  {MARK[level]} {name:<22} {detail}", flush=True)


def run(cmd: list[str], timeout: int = 7200) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


# ---------------------------------------------------------------- 解释器探测
def _conda_envs() -> list[Path]:
    """列出所有 conda 环境目录。

    优先问 conda 自己（最准，能发现不在 envs/ 下的环境），conda 不在 PATH 时
    再扫常见安装位置。**不要硬编码盘符**——miniconda 未必装在系统盘，
    写死某个盘符会漏掉（本机实测就装在非系统盘）。
    """
    envs: list[Path] = []
    conda = shutil.which("conda")
    if conda:
        try:
            out = run([conda, "env", "list"], timeout=120)
            for line in out.stdout.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                path = Path(line.split()[-1])
                if path.is_dir():
                    envs.append(path)
        except Exception:                                    # noqa: BLE001
            pass
    roots = [
        Path(os.environ["CONDA_PREFIX"]) if os.environ.get("CONDA_PREFIX") else None,
        Path.home() / "miniconda3", Path.home() / "anaconda3",
    ]
    # 兜底：扫各盘符的 ProgramData（只扫存在的盘，不遍历文件系统）
    for drive in "CDEFGH":
        roots.append(Path(f"{drive}:\\ProgramData\\miniconda3"))
        roots.append(Path(f"{drive}:\\ProgramData\\anaconda3"))
    for root in roots:
        if not root or not root.is_dir():
            continue
        candidate = root / "envs"
        if candidate.is_dir():
            envs.extend(p for p in candidate.iterdir() if p.is_dir())
    seen, unique = set(), []
    for e in envs:
        key = str(e).lower()
        if key not in seen:
            seen.add(key)
            unique.append(e)
    return unique


def probe_interpreters() -> dict[str, str]:
    """找出所有可能能跑 torch 的解释器。返回 {标签: 路径}。

    两个引擎要不同 torch 版本，所以必须把候选都列出来，不能只给一个。
    """
    found: dict[str, str] = {}
    for key in ("LDT_ML_PYTHON", "LDT_SINGING_PYTHON"):
        val = os.environ.get(key, "").strip()
        if val and Path(val).is_file():
            found[f"环境变量 {key}"] = val
    venv = BACKEND / ".venv-ml" / "Scripts" / "python.exe"
    if venv.is_file():
        found[".venv-ml"] = str(venv)
    # conda：代码已移除自动回退，但环境可能还在——列出来让用户自己决定
    for env in _conda_envs():
        py = env / "python.exe"
        if py.is_file() and env.name.lower() in ("soulxsinger", "rvc", "singing", "ml"):
            found.setdefault(f"conda {env.name}", str(py))
    return found


def torch_version(py: str) -> str:
    try:
        out = run([py, "-c",
                   "import torch;print(torch.__version__, torch.cuda.is_available())"],
                  timeout=180)
        if out.returncode == 0:
            ver, cuda = out.stdout.strip().split()
            return f"torch {ver} cuda={cuda}"
    except Exception:                                        # noqa: BLE001
        pass
    return "torch 不可用"


# ---------------------------------------------------------------- 下载
def download(url_path: str, dest: Path, min_bytes: int) -> tuple[bool, str]:
    """下载一个权重文件。优先 curl（支持断点续传），否则 urllib。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size >= min_bytes:
        return True, f"已存在 {dest.stat().st_size / 1e9:.2f}GB"

    curl = shutil.which("curl")
    last_err = ""
    for endpoint in HF_ENDPOINTS:
        url = f"{endpoint}/{url_path}"
        print(f"      下载 {url}", flush=True)
        if curl:
            # -C - 断点续传；-L 跟随重定向；大文件必须留足超时
            out = run([curl, "-L", "-C", "-", "--fail", "--retry", "3",
                       "-o", str(dest), url])
            if out.returncode == 0 and dest.is_file() and dest.stat().st_size >= min_bytes:
                return True, f"{dest.stat().st_size / 1e9:.2f}GB"
            last_err = (out.stderr or "").strip().splitlines()[-1:] or ["curl 失败"]
            last_err = last_err[0][:120]
        else:
            import urllib.request
            try:
                with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:
                    shutil.copyfileobj(r, f, length=1 << 20)
                if dest.stat().st_size >= min_bytes:
                    return True, f"{dest.stat().st_size / 1e9:.2f}GB"
            except Exception as exc:                          # noqa: BLE001
                last_err = str(exc)[:120]
        # 镜像下到 HTML 拦截页时文件会很小，删掉换下一个源
        if dest.is_file() and dest.stat().st_size < min_bytes:
            dest.unlink()
    return False, last_err or "所有下载源都失败"


def clone(url: str, dest: Path) -> tuple[bool, str]:
    if (dest / ".git").is_dir() or dest.is_dir() and any(dest.iterdir()):
        return True, "已存在"
    if not shutil.which("git"):
        return False, "系统里没有 git，无法 clone"
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"      git clone --depth 1 {url}", flush=True)
    out = run(["git", "clone", "--depth", "1", url, str(dest)])
    if out.returncode != 0:
        return False, (out.stderr or "").strip().splitlines()[-1:][0][:160] if out.stderr else "clone 失败"
    return True, "clone 完成"


# ---------------------------------------------------------------- 自检
def check_weights(with_separation: bool, check_only: bool) -> None:
    items = list(SOULX_WEIGHTS)
    if with_separation:
        items.append((*SEPARATION_WEIGHT, True))
    for rel, hf_path, min_bytes, required in items:
        dest = SOULX_DIR / rel
        if dest.is_file() and dest.stat().st_size >= min_bytes:
            record(OK, f"SoulX {dest.name}", f"{dest.stat().st_size / 1e9:.2f}GB")
            continue
        if check_only:
            record(FAIL if required else TODO, f"SoulX {dest.name}",
                   f"缺失（需 {min_bytes / 1e9:.1f}GB+）")
            continue
        ok, detail = download(hf_path, dest, min_bytes)
        record(OK if ok else FAIL, f"SoulX {dest.name}", detail)


def check_rvc_assets(rvc_model: str, rvc_index: str, check_only: bool) -> None:
    """RVC 侧：rmvpe（F0 提取）+ 音色模型 + 索引。

    rmvpe 与 SoulX 用的是同一个模型，直接复用，不重复下 180MB。
    """
    rvc_rmvpe = RVC_DIR / "assets" / "rmvpe" / "rmvpe.pt"
    soulx_rmvpe = SOULX_DIR / "pretrained_models" / "SoulX-Singer-Preprocess" / "rmvpe" / "rmvpe.pt"
    if rvc_rmvpe.is_file():
        record(OK, "RVC rmvpe.pt", f"{rvc_rmvpe.stat().st_size / 1e6:.0f}MB")
    elif soulx_rmvpe.is_file() and not check_only:
        rvc_rmvpe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(soulx_rmvpe, rvc_rmvpe)
        record(OK, "RVC rmvpe.pt", "复用 SoulX 的同一模型")
    else:
        record(FAIL, "RVC rmvpe.pt", "缺失（先下 SoulX 权重，脚本会复用）")

    for label, path in (("RVC 音色模型", rvc_model), ("RVC 索引", rvc_index)):
        if path and Path(path).is_file():
            record(OK, label, path)
        else:
            record(TODO, label,
                   "未提供——需要你自己的声音训练，或自备模型（见文档）")


# ---------------------------------------------------------------- 入口
def main() -> int:
    ap = argparse.ArgumentParser(
        description="一键准备唱歌运行时（仓库 + 权重 + 环境探测 + 自检）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--check", action="store_true", help="只检查现状，不下载")
    ap.add_argument("--with-separation", action="store_true",
                    help="额外下载人声分离模型（+1.7GB，rvc_cover 完整流水线需要）")
    ap.add_argument("--rvc-model", default="", help="已有 RVC 音色模型 .pth")
    ap.add_argument("--rvc-index", default="", help="已有 RVC 索引 .index")
    args = ap.parse_args()

    mode = "检查" if args.check else "准备"
    print("=" * 74)
    print(f"唱歌运行时{mode}（{BACKEND}）")
    print("=" * 74)

    # ---- 1. 解释器 ----
    print("\n[1/4] ML 解释器")
    interps = probe_interpreters()
    if not interps:
        record(FAIL, "ML 解释器", "一个都没找到。跑 scripts/setup_ml_env.bat 建 .venv-ml，"
                                  "或设 LDT_ML_PYTHON 指向已有环境")
    else:
        for label, py in interps.items():
            record(OK, label, f"{torch_version(py)}  {py}")

    # ---- 2. 第三方仓库 ----
    print("\n[2/4] 第三方仓库")
    for name, url, dest in (("SoulX-Singer", SOULX_REPO, SOULX_DIR),
                            ("RVC WebUI", RVC_REPO, RVC_DIR)):
        if dest.is_dir() and any(dest.iterdir()):
            record(OK, name, f"已存在 {dest}")
        elif args.check:
            record(FAIL, name, f"缺失（应 clone 到 {dest}）")
        else:
            ok, detail = clone(url, dest)
            record(OK if ok else FAIL, name, detail)

    # ---- 3. 权重 ----
    print("\n[3/4] 权重")
    if SOULX_DIR.is_dir():
        check_weights(args.with_separation, args.check)
    else:
        record(FAIL, "SoulX 权重", "仓库不在，跳过")
    if RVC_DIR.is_dir():
        check_rvc_assets(args.rvc_model, args.rvc_index, args.check)
    else:
        record(FAIL, "RVC 资产", "仓库不在，跳过")

    # ---- 4. 指引 ----
    print("\n[4/4] 下一步")
    soulx_py = next((p for k, p in interps.items() if "soulx" in k.lower()), "")
    rvc_py = next((p for k, p in interps.items() if "rvc" in k.lower()), "")
    if not soulx_py and not rvc_py and interps:
        only = next(iter(interps.values()))
        soulx_py = rvc_py = only
        print("  只找到一个解释器，两个引擎将共用它。")
        print("  注意：SoulX 官方锁 torch 2.2.0、RVC 要 2.7.1+cu128，")
        print("  共用环境要求 torch 2.6.x（requirements-singing.runtime.txt 记录过可行）。")
    if soulx_py:
        print(f"  SoulX:  set LDT_ML_PYTHON={soulx_py}")
    if rvc_py:
        print(f"  RVC:    set LDT_ML_PYTHON={rvc_py}")
    print("  然后在 configs/default.yaml 的 singing 段确认：")
    print("    engine: soulx_singer | svc_rvc_sing")
    print("    soulx_repo / rvc_root 留空即可（默认定位 third_party/）")
    print("    soulx_prompt_wav 指向 30 秒参考音色")
    print("    rvc_model / rvc_index 指向你的音色模型")
    print("  自检：python scripts/check_singing_env.py")

    # ---- 汇总 ----
    counts = {lv: sum(1 for r in results if r[0] == lv) for lv in (OK, WARN, FAIL, TODO)}
    print("\n" + "=" * 74)
    print(f"[OK] {counts[OK]}  [WARN] {counts[WARN]}  [FAIL] {counts[FAIL]}  "
          f"[TODO] {counts[TODO]}")
    if counts[FAIL]:
        print("有 [FAIL] 项：按上面每项的说明处理后重跑。")
        print("在补齐之前，唱歌引擎会降级成静音占位（produces_audio=false），")
        print("不会假成功——但也唱不出声。")
        return 1
    if counts[TODO]:
        print("有 [TODO] 项：RVC 音色模型需要你自己的声音，脚本无法代劳。")
        print("只做 SoulX 的话可以先不管——它零样本，30 秒参考音就够。")
    else:
        print("全部就绪。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
