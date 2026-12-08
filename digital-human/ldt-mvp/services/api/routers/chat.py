"""文本对话路由：HTTP /chat 与占位 WS /ws/chat。

身份无关内核 ``_chat_impl`` 与红线闸 ``_gate_output`` 留 main：WS 以本机
local/admin 身份复用同一内核，测试也直接 patch 这些符号。
"""
import json
import time
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect

from services.api import _app_ctx as api

router = APIRouter()


@router.post("/chat", response_model=api.ChatResponse)
def chat(req: api.ChatRequest, request: Request) -> api.ChatResponse:
    """文本对话：Cortex.run() 先走 HeuristicReasoner，memory.recall 接真实库。

    这是当前最小闭环。后续接入 LLMReasoner 只是换一行构造。
    走 LLM **耗算力** → 按权限矩阵要 user+（guest 只读体验不可私聊）。
    """
    account, role = api.require_role(request, api.ROLE_USER)
    return api._chat_impl(req, account, role)


@router.websocket("/ws/chat")
async def ws_chat(ws: WebSocket) -> None:
    """实时对话通道（占位实现——先 echo 文本，后续接音频流）。

    协议（文本消息，JSON）：
        {"type": "text", "text": "..."}     → 立即回复
        {"type": "audio", "base64": "..."} → 接收 PCM（后续接 ASR）
        {"type": "ping"}                    → 保活
    """
    await ws.accept()
    try:
        while True:
            msg = await ws.receive_text()
            data = json.loads(msg)
            t = data.get("type", "text")
            if t == "ping":
                await ws.send_json({"type": "pong", "ts": int(time.time() * 1000)})
                continue
            if t == "text":
                resp = api._chat_impl(api.ChatRequest(user_input=data.get("text", "")),
                                      api.LOCAL_ACCOUNT, api.ROLE_ADMIN)
                await ws.send_json({
                    "type": "reply",
                    "reply": resp.reply,
                    "status": resp.status,
                    "trace_id": resp.trace_id,
                    "elapsed_ms": resp.elapsed_ms,
                })
            else:
                await ws.send_json({"type": "error", "detail": f"unsupported type {t}"})
    except WebSocketDisconnect:
        api.log.info("ws client disconnected")
    except Exception as e:                    # noqa: BLE001
        api.log.exception("ws handler error: %s", e)
