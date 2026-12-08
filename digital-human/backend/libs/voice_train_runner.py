"""RVC 训练执行器（voice_model 的 executor="rvc"）。

职责
----
- 把一条 voice_train_job 变成真实的 RVC 训练子进程（scripts/rvc_train.py）
- 解析子进程 stdout 的 [STEP]/[PROGRESS]/[EPOCH]/[DONE]/[ERROR] 协议，
  回写 voice_train_job 进度；成功 finish_train、失败 fail_train
- 串行化：RVC 训练吃满 GPU，同一时刻只允许一个训练进程

SoulX-Singer 不在这里：third_party/SoulX-Singer 只有推理入口（webui.py /
webui_svc.py），没有训练/微调代码，所以 soulx_singer 只能作为推理引擎，
不能作为训练 executor。
"""
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from libs import voice_model_pg

ROOT = Path(__file__).resolve().parents[1]          # backend/
REPO = Path(__file__).resolve().parents[2]          # 仓库根（third_party 在这里）
SCRIPT = ROOT / "scripts" / "rvc_train.py"
_configured_rvc_python = os.environ.get("LDT_RVC_PYTHON", "").strip()
DEFAULT_RVC_PYTHON = Path(_configured_rvc_python).expanduser() if _configured_rvc_python else None

_LOCK = threading.Lock()
_CANCEL = threading.Event()

# 等待 GPU 锁的上限（默认 6h）：上一个训练卡死时，排队的 job 不会无限期挂住
_LOCK_TIMEOUT_S = float(os.environ.get("LDT_RVC_LOCK_TIMEOUT_S", "21600"))
# 子进程静默上限（默认 15min）：rvc_train 每个 epoch 都会打 [EPOCH]/[PROGRESS]，
# 长时间无输出基本等于卡死（显存被占 / DataLoader 死锁）
_IDLE_TIMEOUT_S = float(os.environ.get("LDT_RVC_IDLE_TIMEOUT_S", "900"))
# 子进程退出等待上限（默认 60s）：stdout 已关但进程不退，属于卡死
_EXIT_TIMEOUT_S = float(os.environ.get("LDT_RVC_EXIT_TIMEOUT_S", "60"))

_PROGRESS_RE = re.compile(r"^\[PROGRESS\]\s+([0-9.]+)")
_CURRENT_RE = re.compile(r"^\[CURRENT\]\s+(.*)$")
_STEP_RE = re.compile(r"^\[STEP\]\s+(.*)$")
_EPOCH_RE = re.compile(r"^\[EPOCH\]\s+(.*)$")
_DONE_RE = re.compile(r"^\[DONE\]\s+ckpt=(.*?)\s*(?:index=(.*?))?\s*(?:seconds=.*)?$")
_ERROR_RE = re.compile(r"^\[ERROR\]\s+(.*)$")


def cancel() -> None:
    """请求中止当前训练：置取消标志，_run 会在 1s 内杀掉子进程并回写 failed。"""
    _CANCEL.set()


def is_cancelled() -> bool:
    """当前是否有未消化的取消请求。"""
    return _CANCEL.is_set()


def _terminate(proc: subprocess.Popen) -> None:
    """杀掉训练子进程（含 Windows 上的进程树），失败也吞掉不抛。"""
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=15, check=False)
    except Exception:                                       # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:                                       # noqa: BLE001
        pass
    try:
        proc.wait(timeout=10)
    except Exception:                                       # noqa: BLE001
        pass


def _python() -> str:
    p = os.environ.get("LDT_RVC_PYTHON") or (str(DEFAULT_RVC_PYTHON) if DEFAULT_RVC_PYTHON else "")
    if p and Path(p).is_file():
        return p
    return sys.executable


def _build_cmd(train_config: dict[str, Any]) -> list[str]:
    ds = str(train_config.get("dataset_dir") or "").strip()
    if not ds:
        raise ValueError("train_config.dataset_dir 必填（RVC 训练用的音频目录）")
    exp = str(train_config.get("exp_name") or "").strip()
    cmd = [
        _python(), str(SCRIPT),
        "--dataset-dir", ds,
        "--epochs", str(int(train_config.get("epochs", 200))),
        "--batch-size", str(int(train_config.get("batch_size", 4))),
        "--save-every-epoch", str(int(train_config.get("save_every_epoch", 10))),
        "--sample-rate", str(train_config.get("sample_rate", "40k")),
        "--version", str(train_config.get("version", "v2")),
        "--if-f0", str(int(train_config.get("if_f0", 1))),
        "--n-p", str(int(train_config.get("n_p", 8))),
        "--gpu", str(train_config.get("gpu", "0")),
        "--device", str(train_config.get("device", "cuda")),
    ]
    if exp:
        cmd += ["--exp-name", exp]
    return cmd


def _rel(p: str) -> str:
    """把路径落库成「相对 backend 根」；不在 backend 内才退到仓库根/绝对路径。

    为什么 ROOT 优先：消费方是 API，``api.ROOT`` 就是 backend。之前先试 REPO，
    demo 落在 ``backend/out/...`` 时被写成 ``backend/out/...``（带前缀），端点再拼
    一次 ``api.ROOT`` 就成了 ``backend/backend/out/...`` → 404（2026-11-21 实测）。
    权重在 third_party（backend 外）时自然落到 REPO 相对路径。
    """
    if not p:
        return ""
    path = Path(p)
    for base in (ROOT, REPO):
        try:
            return str(path.resolve().relative_to(base.resolve()))
        except Exception:
            continue
    return str(path)


def preflight(train_config: dict[str, Any]) -> dict[str, Any]:
    """只校验路径与拼命令（scripts/rvc_train.py --dry-run），不训练。"""
    try:
        cmd = _build_cmd(train_config) + ["--dry-run"]
    except ValueError as e:
        return {"ok": False, "error": str(e), "output": ""}
    try:
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "error": f"预检启动失败: {e}", "output": ""}
    out = (r.stdout or "") + (r.stderr or "")
    return {"ok": r.returncode == 0, "error": "" if r.returncode == 0 else out[-2000:],
            "output": out[-8000:], "returncode": r.returncode}


def _render_demo(model_id: str, ckpt: str, index: str) -> tuple[str, str]:
    """用刚训好的模型转换它自己的参考音，产出一段 demo。返回 (相对路径, 文案)。

    为什么必须有：``finish_train`` 之前固定 ``demo_audio_path=None``，前端
    「试听」必然 404——训练跑完了却听不到，闭环缺最后一环（2026-11-21 实测）。

    用参考音自转换（而不是另找文本+合成）：素材已在、不需要 TTS，还能顺带
    证明"这个模型真的能出声"。
    失败只返回空、不把训练判失败——权重已产出，demo 是锦上添花。
    """
    try:
        m = voice_model_pg.get(model_id)
        ref = str(getattr(m, "ref_audio_path", "") or "")
        if not ref:
            return "", ""
        ref_path = Path(ref) if os.path.isabs(ref) else (ROOT / ref)
        if not ref_path.is_file():
            return "", ""
        from libs.pyenv import find_ml_python
        py = find_ml_python()
        if not py:
            return "", ""
        out = ROOT / "out" / "voice-models" / model_id / "demo.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        rvc_root = REPO / "third_party" / "Retrieval-based-Voice-Conversion-WebUI"
        cmd = [str(py), str(ROOT / "services" / "singing" / "rvc_worker.py"),
               "--input", str(ref_path), "--ref", str(ref_path),
               "--output", str(out), "--rvc-root", str(rvc_root),
               "--model", str(ckpt), "--index", index or "",
               "--speaker-id", "0", "--pitch", "0"]
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
        if r.returncode != 0 or not out.is_file() or out.stat().st_size < 2048:
            return "", ""
        text = str(getattr(m, "ref_text", "") or "这是训练后的试听样音。")
        return _rel(str(out)), text
    except Exception:                                       # noqa: BLE001
        return "", ""


def start(job_id: str, model_id: str, actor: str,
          train_config: dict[str, Any]) -> None:
    """后台起训练线程（立即返回）。job 进度靠轮询 /train/status 看。"""
    cfg = dict(train_config or {})
    cfg.setdefault("exp_name", model_id)
    t = threading.Thread(
        target=_run, args=(job_id, model_id, actor, cfg),
        name=f"rvc-train-{job_id}", daemon=True)
    t.start()


def _run(job_id: str, model_id: str, actor: str,
         train_config: dict[str, Any]) -> None:
    tail: deque[str] = deque(maxlen=200)

    def push(status: str, p: float, current: str, error: str | None = None,
             metrics: dict | None = None) -> None:
        try:
            voice_model_pg.update_train_progress(
                job_id, status, p, current, "\n".join(tail), error=error,
                metrics=metrics)
        except Exception:                                   # noqa: BLE001
            pass

    try:
        cmd = _build_cmd(train_config)
    except ValueError as e:
        voice_model_pg.fail_train(job_id, actor, str(e))
        return

    # 同一个模型不允许重复 job 由 start_train 保证；这里只管 GPU 串行。
    # 带超时：上一个训练卡死时，排队的 job 不能陪着一起挂住。
    if not _LOCK.acquire(blocking=False):
        push("queued", 0.0, "等待上一个 RVC 训练结束")
        if not _LOCK.acquire(timeout=_LOCK_TIMEOUT_S):
            msg = f"等待上一个训练超过 {_LOCK_TIMEOUT_S:.0f}s（疑似卡死），本任务未启动"
            push("failed", 0.0, "训练未启动", error=msg)
            voice_model_pg.fail_train(job_id, actor, msg)
            return
    _CANCEL.clear()                     # 新任务开始，清掉上一轮的取消请求
    try:
        push("preparing", 0.01, "启动 RVC 训练进程")
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        proc = subprocess.Popen(
            cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
        assert proc.stdout is not None
        # 读行放独立线程 + 队列：阻塞式 for line in stdout 既响应不了 cancel，
        # 也做不了「静默即卡死」的超时判断
        lines: queue.Queue[str | None] = queue.Queue()

        def _pump() -> None:
            stdout = proc.stdout
            try:
                if stdout is not None:
                    for raw in stdout:
                        lines.put(raw)
            finally:
                lines.put(None)

        threading.Thread(target=_pump, name=f"rvc-pump-{job_id}",
                         daemon=True).start()

        last_progress = 0.0
        ckpt = ""
        index = ""
        abort = ""
        abort_kind = ""                 # "cancel" = 用户取消；"idle" = 静默超时
        last_out = time.time()
        while True:
            if _CANCEL.is_set():
                abort = "训练被 cancel() 中止"
                abort_kind = "cancel"
                break
            try:
                raw = lines.get(timeout=1.0)
            except queue.Empty:
                if time.time() - last_out > _IDLE_TIMEOUT_S:
                    abort = (f"RVC 训练进程 {_IDLE_TIMEOUT_S:.0f}s 无输出"
                             "（疑似卡死），已终止")
                    abort_kind = "idle"
                    break
                continue
            if raw is None:
                break
            last_out = time.time()
            line = raw.rstrip()
            if not line:
                continue
            tail.append(line)
            m_p = _PROGRESS_RE.match(line)
            m_c = _CURRENT_RE.match(line)
            m_s = _STEP_RE.match(line)
            m_e = _EPOCH_RE.match(line)
            m_d = _DONE_RE.match(line)
            m_err = _ERROR_RE.match(line)
            if m_s:
                push("training", last_progress, m_s.group(1).strip())
                continue
            if m_c:
                push("training", last_progress, m_c.group(1).strip())
                continue
            if m_e:
                push("training", last_progress, f"训练 epoch {m_e.group(1).strip()}")
                continue
            if m_p:
                last_progress = max(last_progress, float(m_p.group(1)))
                push("training", last_progress, "")
                continue
            if m_d:
                ckpt = (m_d.group(1) or "").strip()
                index = (m_d.group(2) or "").strip()
                continue
            if m_err:
                tail.append(line)

        if abort:
            _terminate(proc)
            if abort_kind == "cancel":
                push("cancelled", last_progress, "训练已取消", error=abort)
                voice_model_pg.cancel_train(job_id, actor, abort)
            else:
                push("failed", last_progress, "训练已终止", error=abort)
                voice_model_pg.fail_train(job_id, actor, abort)
            return

        try:
            code = proc.wait(timeout=_EXIT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _terminate(proc)
            msg = (f"训练进程 stdout 已结束但 {_EXIT_TIMEOUT_S:.0f}s 不退出"
                   "（疑似卡死），已终止")
            push("failed", last_progress, "训练失败", error=msg)
            voice_model_pg.fail_train(job_id, actor, msg)
            return
        if code != 0:
            err = next((x for x in reversed(tail) if x.startswith("[ERROR]")), "")
            msg = err.replace("[ERROR]", "").strip() or f"RVC 训练进程退出码 {code}"
            push("failed", last_progress, "训练失败", error=msg)
            voice_model_pg.fail_train(job_id, actor, msg)
            return
        if not ckpt:
            msg = "训练进程结束但没有产出权重路径（看日志尾部）"
            push("failed", last_progress, "训练失败", error=msg)
            voice_model_pg.fail_train(job_id, actor, msg)
            return
        push(0.99, last_progress, "生成试听样音")
        demo_path, demo_text = _render_demo(model_id, ckpt, index)
        voice_model_pg.finish_train(
            job_id, actor, _rel(ckpt),
            demo_audio_path=demo_path or None,
            demo_text=demo_text,
            metrics={"executor": "rvc", "ckpt": _rel(ckpt),
                     "index": _rel(index),
                     "dataset_dir": str(train_config.get("dataset_dir") or ""),
                     "exp_name": str(train_config.get("exp_name") or ""),
                     "epochs": int(train_config.get("epochs", 200))})
    except Exception as e:                                  # noqa: BLE001
        try:
            voice_model_pg.fail_train(job_id, actor, f"训练执行异常: {e}")
        except Exception:                                   # noqa: BLE001
            pass
    finally:
        _LOCK.release()
