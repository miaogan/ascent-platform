"""Mock agent server：一个 OpenAI 兼容 + 流式的假 agent，用来验证接入链路。

它模仿真实 agent 的三个特征，这样探针量出来的数才有参考价值：
    1. **前置思考**：先空转 think_s 再吐第一个字（模拟"判断要不要检索"）
    2. **逐字流式**：按 token_delay 逐个吐，不是攒完一次性返回
    3. **偶发抖动**：按 jitter 概率叠加额外延迟，测超时逻辑

用法
----
    python scripts/mock_agent_server.py                  # 默认 8971 端口
    python scripts/mock_agent_server.py --think 2.5      # 模拟慢 agent
    python scripts/probe_agent.py --base-url http://127.0.0.1:8971/v1 --model mock

端点
----
    POST /v1/chat/completions    流式 / 非流式都支持
    GET  /v1/models              列出模型
    GET  /healthz                健康检查
"""
from __future__ import annotations

import argparse
import json
import random
import time
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

REPLIES = [
    "我在的。有什么想聊的？",
    "今天多云，气温大概十八度，出门带件外套就行。",
    "同步这块用的是音频主时钟：音频按 PTS 往前走，视频帧拿自己的 PTS 去比，"
    "落后太多就丢帧，落后更多就拨时钟。这样不会越播越歪。",
    "我是你的数字分身，能替你说话，也能帮你查东西。不过我只会说你授权我说的内容。",
    "一加一等于二。这个我还是会的。",
]


def build_app(think: float, token_delay: float, jitter: float) -> FastAPI:
    app = FastAPI(title="Mock Agent")

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/v1/models")
    def models() -> dict:
        return {"object": "list", "data": [{"id": "mock", "object": "model", "owned_by": "mock"}]}

    @app.post("/v1/chat/completions")
    async def chat(body: dict[str, Any]) -> Any:
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])
        user = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")

        # 按问题挑一条相似的回复，让输出看起来像回事
        reply = REPLIES[hash(user) % len(REPLIES)]
        model = body.get("model", "mock")
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        extra = random.uniform(0, jitter) if jitter > 0 and random.random() < 0.3 else 0.0

        if not stream:
            import asyncio
            await asyncio.sleep(think + extra)
            return JSONResponse({
                "id": cid, "object": "chat.completion", "created": created, "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": reply},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": len(reply), "total_tokens": 10 + len(reply)},
            })

        async def gen():
            import asyncio
            await asyncio.sleep(think + extra)
            # 首包只带 role，模拟标准 OpenAI 行为（此时还没有正文）
            first = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                     "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
            yield f"data: {json.dumps(first, ensure_ascii=False)}\n\n"

            for ch in reply:
                await asyncio.sleep(token_delay)
                chunk = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                         "choices": [{"index": 0, "delta": {"content": ch}, "finish_reason": None}]}
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

            last = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {json.dumps(last, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8971)
    ap.add_argument("--think", type=float, default=0.6, help="首包前空转秒数（模拟检索/规划）")
    ap.add_argument("--token-delay", type=float, default=0.02, help="逐字间隔秒数")
    ap.add_argument("--jitter", type=float, default=0.5, help="偶发额外延迟上限")
    args = ap.parse_args()

    import uvicorn
    app = build_app(args.think, args.token_delay, args.jitter)
    print(f"Mock agent on http://{args.host}:{args.port}/v1  "
          f"(think={args.think}s token={args.token_delay}s jitter={args.jitter}s)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
