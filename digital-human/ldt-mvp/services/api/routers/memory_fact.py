"""记忆写入路由：核心事实（SPO）与 L3 自我叙事。

``_write_fact`` 与 ``_mem`` 留 main——飞升流水线与讨论组共用同一写路径，
router 经 ``api.`` 访问以保住测试 monkeypatch。
"""
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


@router.post("/memory/fact")
def memory_fact(req: api.MemoryFactRequest, request: Request) -> dict[str, Any]:
    """喂一条核心事实进记忆库（人格补全「核心记忆」块）。来源账户挂 account_id。

    RBAC：user+（记忆是个人数据，guest 不能写）。
    """
    api._load_state()
    account, _role = api.require_role(request, api.ROLE_USER)
    return api._write_fact(req.subject, req.predicate, req.obj,
                           confidence=req.confidence, shareable=req.shareable,
                           account_id=account,
                           persona_id=req.persona_id, team_id=req.team_id)


@router.post("/memory/narrative")
def memory_narrative(req: api.SelfNarrativeRequest, request: Request) -> dict[str, Any]:
    """写一段连贯的「我是谁」自我叙事（L3）。persona_id 分档：每人格一份
    自我叙事，缺省=_default（单机无感）。

    RBAC：user+（记忆是个人数据，guest 不能写）。
    """
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    res = api._mem().set_self_narrative(text, persona_id=req.persona_id)
    return {"ok": getattr(res, "ok", True), "length": len(text),
            "persona_id": req.persona_id or "default"}
