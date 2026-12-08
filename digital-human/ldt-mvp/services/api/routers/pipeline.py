"""克隆声音流水线路由（3 端点，从 main.py 拆出）。

- /pipeline/status  资源盘点（admin）
- /pipeline/run     触发白名单步骤（异步 subprocess，admin）
- /pipeline/log     轮询步骤日志（admin）

_PIPELINE_RUNNING / _PIPELINE_STEPS 是进程级全局（测试直接访问 api_main._PIPELINE_*），
留 main。共享符号走 api. 前缀保住 monkeypatch。
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


@router.get("/pipeline/status")
def pipeline_status(request: Request) -> dict[str, Any]:
    """资源盘点：克隆声音每一项的就绪状态。admin（含敏感资源路径）。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    rows = api._pipeline_items()
    blocking = [r for r in rows if not r["ready"] and r["kind"] != "INFO"]
    return {
        "items": rows,
        "ready": sum(1 for r in rows if r["ready"] and r["kind"] != "INFO"),
        "total": len(rows),
        "blocking": len(blocking),
        "manual_blocking": sum(1 for r in blocking if r["kind"] in ("MANUAL", "ENV")),
        "steps": [{"key": k, "title": v["title"], "note": v["note"],
                   "running": k in api._PIPELINE_RUNNING}
                  for k, v in api._PIPELINE_STEPS.items()],
    }


@router.post("/pipeline/run")
async def pipeline_run(req: api.PipelineRunRequest, request: Request) -> dict[str, Any]:
    """按 key 触发一个白名单步骤（异步 subprocess）。返回立即，日志轮询 /pipeline/log。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    step = api._PIPELINE_STEPS.get(req.step)
    if step is None:
        raise HTTPException(status_code=400,
                            detail=f"未知步骤 {req.step!r}，可选: {list(api._PIPELINE_STEPS)}")
    if req.step in api._PIPELINE_RUNNING:
        return {"ok": False, "step": req.step, "reason": "该步骤正在运行", "running": True}

    log_buf: list[str] = []
    entry = {"log": log_buf, "done": False, "returncode": None,
             "started_ms": api._now_ms(), "title": step["title"]}
    api._PIPELINE_RUNNING[req.step] = entry

    async def _exec() -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *step["cmd"], cwd=str(api.ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                log_buf.append(line.decode("utf-8", "replace").rstrip())
                if len(log_buf) > 2000:           # 防内存胀：留尾部
                    del log_buf[:1000]
            entry["returncode"] = await proc.wait()
        except Exception as e:                    # noqa: BLE001
            log_buf.append(f"[api] 执行异常: {e}")
            entry["returncode"] = -1
        finally:
            entry["done"] = True

    asyncio.create_task(_exec())
    api.log.info("pipeline step %s started: %s", req.step, step["cmd"])
    return {"ok": True, "step": req.step, "title": step["title"], "running": True}


@router.get("/pipeline/log")
def pipeline_log(request: Request, step: str, tail: int = 200) -> dict[str, Any]:
    """轮询某步骤的日志。step 跑完会从 RUNNING 摘除，但这里仍回最后一次状态。admin。"""
    api.require_role(request, api.ROLE_ADMIN)
    entry = api._PIPELINE_RUNNING.get(step)
    if entry is None:
        return {"step": step, "running": False, "log": [], "done": True,
                "returncode": None, "note": "未在运行（或已完成被清理）"}
    lines = entry["log"][-max(1, min(tail, 2000)):]
    out = {"step": step, "running": not entry["done"], "log": lines,
           "done": entry["done"], "returncode": entry["returncode"],
           "title": entry["title"]}
    if entry["done"]:
        api._PIPELINE_RUNNING.pop(step, None)     # 读走最终态后清理，允许重跑
    return out
