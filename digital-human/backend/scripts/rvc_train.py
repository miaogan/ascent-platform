"""RVC 音色训练流水线（单说话人）。

把 RVC WebUI 的「一键训练」拆成可脚本化的一串命令。它是离线运维工具，
不是数字人 API 的本地训练控制面；训练产物如需发布，应通过 NexusFlow 语音工作台
作为受控 artifact 导入。

    1. 数据切分      train/preprocess.py
    2. F0 提取       train/dataset/extract_f0.py
    3. HuBERT 特征   train/dataset/extract_hubert_feature.py
    4. 生成 config.json + filelist.txt
    5. 模型训练      train/train.py
    6. 索引训练      train/train_index.py

约定（调用方按行解析 stdout）：
    [STEP] 阶段名
    [PROGRESS] 0.00~1.00
    [EPOCH] 12/200
    [DONE] ckpt=<绝对路径> index=<绝对路径>
    [ERROR] 原因

``--dry-run`` 只校验路径并打印将要执行的命令，不落任何训练产物。前置校验包含
解释器的 torch、HuBERT / rmvpe 权重、配置模板和预训练底模——底模缺失默认直接
``[ERROR]``，因为缺了会**从随机初始化静默训练**；确实要从零训练才加
``--allow-scratch``。

用法（在 backend 下）：
    python scripts/rvc_train.py --dataset-dir data/voices/example/rvc_dataset \
        --exp-name local_voice --epochs 200
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).resolve().parents[1]          # backend/（数据与脚本相对这里）
REPO = Path(__file__).resolve().parents[2]          # 仓库根（third_party 在这里）
DEFAULT_RVC = REPO / "third_party" / "Retrieval-based-Voice-Conversion-WebUI"
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}


def log(msg: str) -> None:
    print(msg, flush=True)


def step(name: str) -> None:
    log(f"[STEP] {name}")


def progress(value: float, current: str = "") -> None:
    value = max(0.0, min(1.0, value))
    log(f"[PROGRESS] {value:.4f}")
    if current:
        log(f"[CURRENT] {current}")


def fail(msg: str) -> NoReturn:
    log(f"[ERROR] {msg}")
    raise SystemExit(2)


def _audio_files(dataset_dir: Path) -> list[Path]:
    return [p for p in sorted(dataset_dir.rglob("*"))
            if p.is_file() and p.suffix.lower() in AUDIO_EXTS]


def _dataset_seconds(ds: Path, files: list[Path]) -> float | None:
    """估算数据集的人声总时长（秒）；数不出来就返回 None。

    优先读 ``audit_audio.py --split-out`` 写的 ``manifest.json``——那是扣掉含削顶
    片段后的净值，正是训练真正会吃到的量。没有清单时退到按 wav 头累加（只认 wav，
    其它格式不猜）。
    """
    manifest = ds / "manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            segs = data.get("segments") or []
            total = sum(float(s["end_s"]) - float(s["start_s"]) for s in segs
                        if "end_s" in s and "start_s" in s)
            if total > 0:
                return total
        except (OSError, ValueError, KeyError, TypeError):
            pass
    total, counted = 0.0, 0
    for p in files:
        if p.suffix.lower() != ".wav":
            continue
        try:
            with wave.open(str(p), "rb") as w:
                rate = w.getframerate()
                if rate:
                    total += w.getnframes() / float(rate)
                    counted += 1
        except (OSError, wave.Error, EOFError, ZeroDivisionError):
            # 空文件 / 截断的 wav 会抛 EOFError；坏文件不该让整个预检崩掉，
            # 少算一个文件即可（时长只是提示，不是硬门槛）。
            continue
    return total if counted else None


def _preflight(rvc: Path, ds: Path, files: list[Path], sr: str, version: str,
               allow_scratch: bool) -> tuple[Path | None, Path | None]:
    """开跑前把解释器、模型权重和配置模板查一遍，返回底模 ``(f0G, f0D)``。

    原来的校验只看 5 个脚本文件在不在，于是下面三种情况都会「跑到一半才炸」，
    或者更糟——**静默产出废模型**：

    * 解释器没有 torch：第 1 步就 ImportError，但 ``--dry-run`` 照样 exit 0，
      看起来像"校验通过"；
    * ``assets/hubert_base`` 或 ``assets/rmvpe/rmvpe.pt`` 缺失：切分和 F0 都跑完
      才发现，几分钟到几十分钟白等；
    * 底模 ``f0G/f0D`` 缺失：``train.py`` 不带 ``-pg/-pd``，**从随机初始化开始
      训练**——不报错、不告警，训完才发现音色完全不对。

    所以这里缺什么就直接 ``[ERROR]`` 并说清怎么补；只有显式 ``--allow-scratch``
    才允许从零训练（那时返回 ``(None, None)``）。
    """
    if importlib.util.find_spec("torch") is None:
        fail("当前解释器没有 torch，训练子进程会第一步就 ImportError："
             f"{sys.executable}。改用带 torch 的解释器跑本脚本"
             "（.venv-ml / conda rvc 环境），或设 LDT_RVC_PYTHON 让调用方换解释器")

    hubert = rvc / "assets" / "hubert_base"
    if not (hubert / "config.json").is_file() or not any(
            (hubert / n).is_file() for n in ("pytorch_model.bin", "model.safetensors")):
        fail(f"HuBERT 特征模型缺失：{hubert}（需要 config.json + 权重）。"
             "RVC 的第 3 步 extract_hubert_feature 用 local_files_only 加载，"
             "不会自动下载，必须先放好")

    rmvpe = rvc / "assets" / "rmvpe" / "rmvpe.pt"
    if not rmvpe.is_file():
        fail(f"F0 提取模型缺失：{rmvpe}。cuda 与 cpu 两条路径都用 rmvpe，"
             "缺了会在第 2 步炸")

    tpl = rvc / "configs" / ("v1" if (version == "v1" or sr == "40k") else "v2") / f"{sr}.json"
    if not tpl.is_file():
        fail(f"训练配置模板缺失：{tpl}（--sample-rate {sr} / --version {version} 组合）")

    pg = rvc / "assets" / "pretrained_v2" / f"f0G{sr}.pth"
    pd = rvc / "assets" / "pretrained_v2" / f"f0D{sr}.pth"
    if not (pg.is_file() and pd.is_file()):
        missing = "、".join(str(p.name) for p in (pg, pd) if not p.is_file())
        if not allow_scratch:
            fail(f"预训练底模缺失：{missing}。缺了 train.py 会不带 -pg/-pd，"
                 "**从随机初始化开始训练且不报错**，训完音色完全不对。"
                 "补齐底模，或确实想从零训练时显式加 --allow-scratch")
        log(f"[WARN] 底模缺失（{missing}）且已显式 --allow-scratch："
            "本次从随机初始化训练，不要指望音色质量")

    seconds = _dataset_seconds(ds, files)
    if seconds is None:
        log("[WARN] 数不出数据集时长（非 wav 且无 manifest.json），"
            "无法判断是否够 10 分钟；建议先用 audit_audio.py 切一遍")
    elif seconds < 600:
        log(f"[WARN] 数据集只有 {seconds / 60:.1f} 分钟（{len(files)} 个文件），"
            "低于 RVC 建议的 10 分钟——能训但音色会不稳")

    return (pg, pd) if (pg.is_file() and pd.is_file()) else (None, None)


def _child_env(rvc_root: Path) -> dict[str, str]:
    """子进程环境：**必须把 RVC 仓库根塞进 PYTHONPATH**。

    子进程用 ``python -m train.preprocess`` 而不是 ``python train/preprocess.py``：
    后者把 ``train/`` 放进 sys.path[0]，``import train`` 会命中 ``train/train.py``
    造成循环导入、``infer`` 也找不到——2026-11-21 首次真训练实测卡在"数据切分"。
    ``-m`` 要求仓库根在 PYTHONPATH 里，所以本例同时注入。
    """
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    root = str(rvc_root)
    pp = env.get("PYTHONPATH", "")
    parts = [p for p in pp.split(os.pathsep) if p]
    if root not in parts:
        env["PYTHONPATH"] = os.pathsep.join([root] + parts)
    return env


def _run(cmd: list[str], cwd: Path, step_name: str, base: float, span: float,
         total_epoch: int = 0) -> None:
    """跑一条子进程命令，边转发日志边按 epoch 报进度。"""
    log(f"[CMD] {' '.join(cmd)}")
    env = _child_env(cwd if (cwd / "infer").is_dir() else DEFAULT_RVC)
    proc = subprocess.Popen(
        cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
    )
    assert proc.stdout is not None
    epoch_re = re.compile(r"(?:====>\s*轮次[:：]\s*|训练轮次[:：]\s*)(\d+)")
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            log(line)
        m = epoch_re.search(line)
        if m and total_epoch > 0:
            ep = int(m.group(1))
            frac = min(1.0, ep / total_epoch)
            progress(base + span * frac, f"{step_name} epoch {ep}/{total_epoch}")
            log(f"[EPOCH] {ep}/{total_epoch}")
    code = proc.wait()
    if code != 0:
        fail(f"{step_name}失败（退出码 {code}）")
    progress(base + span, f"{step_name} 完成")


def _write_filelist(exp_dir: Path, version: str, if_f0: bool,
                    speaker_id: int = 0) -> int:
    """按 RVC WebUI 的格式生成 filelist.txt，返回有效条数。"""
    gt = exp_dir / "0_gt_wavs"
    feat = exp_dir / ("3_feature256" if version == "v1" else "3_feature768")
    f0a = exp_dir / "2a_f0"
    f0b = exp_dir / "2b-f0nsf"
    if not gt.is_dir() or not feat.is_dir():
        fail(f"特征目录缺失：{gt} / {feat}")

    stems = {p.stem for p in gt.glob("*.wav")} & {p.stem for p in feat.glob("*.npy")}
    if if_f0:
        if not f0a.is_dir() or not f0b.is_dir():
            fail(f"F0 目录缺失：{f0a} / {f0b}")
        stems &= {p.name.split(".wav")[0] for p in f0a.glob("*.npy")}
        stems &= {p.name.split(".wav")[0] for p in f0b.glob("*.npy")}
    if not stems:
        fail("没有可用于训练的有效音频（切分/特征提取没产出）")

    lines: list[str] = []
    for name in sorted(stems):
        wav = gt / f"{name}.wav"
        fea = feat / f"{name}.npy"
        if if_f0:
            a = f0a / f"{name}.wav.npy"
            b = f0b / f"{name}.wav.npy"
            if not (a.is_file() and b.is_file()):
                continue
            lines.append(
                f"{wav.as_posix()}|{fea.as_posix()}|{a.as_posix()}|{b.as_posix()}|{speaker_id}")
        else:
            lines.append(f"{wav.as_posix()}|{fea.as_posix()}|{speaker_id}")
    if not lines:
        fail("filelist 为空")
    (exp_dir / "filelist.txt").write_text("\n".join(lines), encoding="utf-8")
    return len(lines)


def _write_config(exp_dir: Path, rvc: Path, sr: str, version: str) -> None:
    """沿用 WebUI 的选模板规则：40k 或 v1 都用 configs/v1，其余用 configs/v2。"""
    tpl = rvc / "configs" / ("v1" if (version == "v1" or sr == "40k") else "v2") / f"{sr}.json"
    if not tpl.is_file():
        fail(f"找不到训练配置模板：{tpl}")
    dst = exp_dir / "config.json"
    data = json.loads(tpl.read_text(encoding="utf-8"))
    dst.write_text(json.dumps(data, ensure_ascii=False, indent=4, sort_keys=True) + "\n",
                   encoding="utf-8")


def _newest(pattern_dir: Path, glob_pat: str) -> Path | None:
    if not pattern_dir.is_dir():
        return None
    paths = [p for p in pattern_dir.glob(glob_pat) if p.is_file()]
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset-dir", required=True)
    ap.add_argument("--exp-name", required=True)
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--batch-size", type=int, default=4)
    ap.add_argument("--save-every-epoch", type=int, default=10)
    ap.add_argument("--sample-rate", choices=("32k", "40k", "48k"), default="40k")
    ap.add_argument("--version", choices=("v1", "v2"), default="v2")
    ap.add_argument("--if-f0", type=int, choices=(0, 1), default=1)
    ap.add_argument("--n-p", type=int, default=8)
    ap.add_argument("--gpu", default="0")
    ap.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-scratch", action="store_true",
                    help="底模 f0G/f0D 缺失时仍继续（从随机初始化训练，默认拒绝）")
    args = ap.parse_args()

    rvc = Path(os.environ.get("LDT_RVC_ROOT", str(DEFAULT_RVC))).resolve()
    ds = Path(args.dataset_dir)
    if not ds.is_absolute():
        ds = (ROOT / ds).resolve()

    # ---- 前置校验：缺任何一样都直接 [ERROR]，别等跑到一半才炸 ----
    if not rvc.is_dir():
        fail(f"RVC 根目录不存在：{rvc}")
    for rel in ("train/preprocess.py", "train/dataset/extract_f0.py",
                "train/dataset/extract_hubert_feature.py", "train/train.py",
                "train/train_index.py"):
        if not (rvc / rel).is_file():
            fail(f"RVC 脚本缺失：{rvc / rel}")
    if not ds.is_dir():
        fail(f"数据集目录不存在：{ds}")
    files = _audio_files(ds)
    if not files:
        fail(f"数据集里没有音频（支持 {sorted(AUDIO_EXTS)}）：{ds}")

    pg, pd = _preflight(rvc, ds, files, args.sample_rate, args.version,
                        args.allow_scratch)

    exp_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", args.exp_name).strip("._") or "exp"
    exp_dir = rvc / "logs" / exp_name
    sr_num = {"32k": 32000, "40k": 40000, "48k": 48000}[args.sample_rate]
    py = sys.executable

    pre_cmd = [py, "-m", "train.preprocess", str(ds), str(sr_num), str(args.n_p),
               str(exp_dir), "False", "3.7"]
    if args.device == "cuda":
        f0_cmd = [py, "-m", "train.dataset.extract_f0", "cuda", "1", "0",
                  str(args.gpu), str(exp_dir), "true"]
        hu_cmd = [py, "-m", "train.dataset.extract_hubert_feature",
                  f"cuda:{args.gpu}", "1", "0", str(args.gpu), str(exp_dir),
                  args.version, "true"]
    else:
        f0_cmd = [py, "-m", "train.dataset.extract_f0", "cpu", str(exp_dir),
                  str(args.n_p), "rmvpe"]
        hu_cmd = [py, "-m", "train.dataset.extract_hubert_feature", "cpu", "1", "0",
                  str(exp_dir), args.version, "false"]
    train_cmd = [py, "-m", "train.train", "-e", exp_name, "-sr", args.sample_rate,
                 "-f0", str(args.if_f0), "-bs", str(args.batch_size),
                 "-te", str(args.epochs), "-se", str(args.save_every_epoch),
                 "-l", "0", "-c", "0", "-sw", "1", "-v", args.version]
    if args.device == "cuda":
        train_cmd += ["-g", args.gpu]
    if pg and pd:
        train_cmd += ["-pg", str(pg), "-pd", str(pd)]
    index_cmd = [py, "-m", "train.train_index", exp_name, args.version,
                 str(rvc / "assets" / "indices"), str(args.n_p), "single"]

    log(f"[INFO] dataset={ds} files={len(files)}")
    log(f"[INFO] rvc={rvc} exp={exp_name} sr={args.sample_rate} "
        f"version={args.version} epochs={args.epochs}")

    if args.dry_run:
        log(f"[PLAN] 切分: {' '.join(pre_cmd)}")
        log(f"[PLAN] F0: {' '.join(f0_cmd)}")
        log(f"[PLAN] HuBERT: {' '.join(hu_cmd)}")
        log(f"[PLAN] 模板: {(rvc / 'configs' / ('v1' if (args.version == 'v1' or args.sample_rate == '40k') else 'v2') / (args.sample_rate + '.json'))}")
        log(f"[PLAN] 训练: {' '.join(train_cmd)}")
        log(f"[PLAN] 索引: {' '.join(index_cmd)}")
        log("[DONE] dry_run=true")
        return

    exp_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    step("数据切分")
    progress(0.02, "数据切分")
    _run(pre_cmd, rvc, "数据切分", 0.02, 0.13)

    step("F0 提取")
    _run(f0_cmd, rvc, "F0 提取", 0.15, 0.10)

    step("HuBERT 特征提取")
    _run(hu_cmd, rvc, "HuBERT 特征提取", 0.25, 0.15)

    step("生成训练清单")
    n = _write_filelist(exp_dir, args.version, bool(args.if_f0))
    _write_config(exp_dir, rvc, args.sample_rate, args.version)
    log(f"[INFO] filelist={n} 条")
    progress(0.40, f"训练清单就绪（{n} 条）")

    step("模型训练")
    _run(train_cmd, rvc, "模型训练", 0.40, 0.55, total_epoch=args.epochs)

    step("索引训练")
    _run(index_cmd, rvc, "索引训练", 0.95, 0.04)

    ckpt = rvc / "assets" / "weights" / f"{exp_name}.pth"
    if not ckpt.is_file():
        ckpt = _newest(rvc / "assets" / "weights", f"{exp_name}_e*.pth") or ckpt
    if not ckpt.is_file():
        fail(f"训练结束但没找到权重：{ckpt}")
    index = _newest(rvc / "assets" / "indices", f"*{exp_name}*added*.index")
    if index is None:
        index = _newest(rvc / "assets" / "indices", f"*{exp_name}*.index")

    progress(1.0, "训练完成")
    log(f"[DONE] ckpt={ckpt} index={index or ''} "
        f"seconds={int(time.time() - t0)}")


if __name__ == "__main__":
    main()
