"""唱歌点歌台路由（3 端点，从 main.py 拆出）。

架构约束（如实告知前端，不假装能跨进程）：
  唱歌是多进程的——svc_cmds["singing"] 队列活在 supervisor 进程里，API 是独立
  进程摸不到它。这里做"点歌接收 + 校验 + 排队"，状态如实标注 queued 而非"正在唱"。

_SING_BOX 全局与其依赖的 import 留在 main.py（测试直接访问 api_main._SING_BOX）。
拆分约定见 routers/__init__.py：共享符号一律走 ``api.`` 前缀以保住 monkeypatch。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


class SingRequestBody(api.BaseModel):
    title: str
    lyrics: str                       # 一段歌词文本（按行/句号切）
    source: str = "web"


@router.post("/sing/request")
def sing_request(req: SingRequestBody, request: Request) -> dict[str, Any]:
    """点歌：校验 + 入队。返回排队状态与是否已被本机全链路接管。唱歌合成**耗算力** → user+。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    try:
        job = api._SING_BOX.submit(req.title, req.lyrics, source=req.source)
    except api.SingRequestError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "ok": True, "job_id": job.job_id, "title": job.title,
        "line_count": job.line_count, "duration_s": job.track.get("duration_s"),
        "position": len(api._SING_BOX),
        # 关键：如实标注"已入队待接管"，不是"正在唱"。
        "status": "queued",
        "taken_over": False,
        "note": "已入队。当前 API 进程未连本机唱歌链路（supervisor/singing 独立进程），"
                "故为排队待接管状态；接管后自动播放。",
    }


@router.get("/sing/status")
def sing_status() -> dict[str, Any]:
    """点歌队列与接管状态。RBAC：公开端点（guest 可看排队状态，不含敏感信息）。"""
    api._load_state()
    return {
        "queued": [{"job_id": j.job_id, "title": j.title,
                    "line_count": j.line_count, "source": j.source}
                   for j in api._SING_BOX.list_queue()],
        "queue_len": len(api._SING_BOX),
        "taken_over": False,   # 全链路接管后由 supervisor 回写
        "engine": api._state["config"].singing.engine if api._state.get("config") else "?",
    }


@router.post("/sing/clear")
def sing_clear(request: Request) -> dict[str, Any]:
    """清空点歌队列（房管/主播）→ admin。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    n = len(api._SING_BOX)
    api._SING_BOX.clear()
    return {"ok": True, "cleared": n}
