"""Cortex 单次执行路由（1 端点，从 main.py 拆出，调试用）。

POST /cortex/run —— 直接跑一次 Cortex 链，user+（调试执行也走 LLM，耗算力）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from services.api import _app_ctx as api

router = APIRouter()


@router.post("/cortex/run")
def cortex_run(req: api.CortexRunRequest, request: Request) -> dict[str, Any]:
    """Cortex 单次执行（调试）。user+。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    result = api._state["cortex"].run(req.goal, trace_id=req.trace_id)
    return {
        "status": result.status.value,
        "response": result.response_text,
        "tools": result.tool_outputs,
        "audit": result.audit_log,
        "elapsed_ms": round(result.elapsed_ms, 1),
    }
