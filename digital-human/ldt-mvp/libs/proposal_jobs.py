"""提案的异步生成：把 LLM 长任务从 HTTP 请求里挪出去。

为什么必须异步
--------------
生成一笔提案要 6~30 秒（LLM 写文件）+ 可能几十秒测试。同步 HTTP 会让前端转圈、
让网关超时，而且一旦客户端断开就白跑。所以这里做「提交即返回 job_id → 后台线程跑
→ 前端轮询」——和 `voice_model` 的训练任务同一个模式。

三个约束
--------
1. **串行执行**：`create_proposal` 要建 git worktree，并发会撞 `index.lock`。
   用一把全局锁排队，而不是让它们互相踩。
2. **job 只在内存**：进程重启后 job 丢失，但**提案本身已落盘**
   （`out/proposals/<id>.json`），不会白干。这是有意的取舍——为 job 建表不值。
3. **路径必须校验**：target_files 来自 HTTP 请求体，要挡 `..`、绝对路径、盘符，
   否则等于给了"读任意文件"的口子（虽然还要过人品门禁，但不该走到那一步）。
"""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any

# job_id → {status, proposal_id, error, ts, params}
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
# 串行执行：git worktree 操作不能并发
_RUN_LOCK = threading.Lock()
_MAX_JOBS = 50


class JobError(ValueError):
    """参数不合法（4xx），与"执行失败"（job.status=failed）区分。"""


def safe_target(rel: str) -> str:
    """校验目标路径。返回规范化后的仓库相对路径，不合法抛 JobError。"""
    s = (rel or "").strip().replace("\\", "/")
    if not s:
        raise JobError("目标文件不能为空")
    if s.startswith("/") or (len(s) > 1 and s[1] == ":"):
        raise JobError(f"不接受绝对路径：{rel}")
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise JobError(f"路径不允许包含 ..：{rel}")
    return "/".join(parts)


def submit(params: dict[str, Any], runner: Any) -> str:
    """登记一个 job 并启动后台线程。``runner(params) -> proposal_id``。"""
    job_id = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        # 只留最近的若干条，防止长跑进程里 dict 无限增长
        if len(_JOBS) > _MAX_JOBS:
            for k in sorted(_JOBS, key=lambda k: _JOBS[k].get("ts", 0))[:10]:
                _JOBS.pop(k, None)
        _JOBS[job_id] = {"status": "queued", "proposal_id": "", "error": "",
                         "ts": int(time.time() * 1000), "params": params}
    threading.Thread(target=_run, args=(job_id, params, runner),
                     name=f"proposal-{job_id}", daemon=True).start()
    return job_id


def _run(job_id: str, params: dict[str, Any], runner: Any) -> None:
    with _RUN_LOCK:
        _update(job_id, status="running")
        t0 = time.perf_counter()
        try:
            pid = runner(params)
            _update(job_id, status="done", proposal_id=pid,
                    elapsed_s=round(time.perf_counter() - t0, 1))
        except Exception as e:                             # noqa: BLE001
            _update(job_id, status="failed",
                    error=f"{type(e).__name__}: {e}",
                    elapsed_s=round(time.perf_counter() - t0, 1))


def _update(job_id: str, **kw: Any) -> None:
    with _JOBS_LOCK:
        if job_id in _JOBS:
            _JOBS[job_id].update(kw)


def get(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def busy() -> bool:
    """是否已有 job 在跑（界面用来禁用「提交」按钮）。"""
    with _JOBS_LOCK:
        return any(j.get("status") in ("queued", "running") for j in _JOBS.values())


def list_recent(limit: int = 10) -> list[dict[str, Any]]:
    with _JOBS_LOCK:
        rows = [{"job_id": k, **v} for k, v in _JOBS.items()]
    rows.sort(key=lambda r: r.get("ts", 0), reverse=True)
    return rows[:limit]
