from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from prometheus_client import make_asgi_app

from nexusflow_agents.api.admin import router as admin_router
from nexusflow_agents.api.call import router as call_router
from nexusflow_agents.core.config import get_hub_settings
from nexusflow_agents.core.database import safe_error_code
from nexusflow_agents.core.runtime import get_runtime

hub = get_hub_settings()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    try:
        runtime = get_runtime()
    except Exception as exc:  # noqa: BLE001 - sanitize every startup dependency
        code = safe_error_code(exc, "startup_error")
        logging.getLogger(__name__).error("agent-hub startup failed code=%s", code)
        raise RuntimeError(f"agent-hub startup failed ({code})") from None
    runtime.lifecycle.start()
    runtime.reconciler.start()
    try:
        yield
    finally:
        runtime.reconciler.stop()
        runtime.lifecycle.stop()
        runtime.hub.shutdown()


app = FastAPI(
    title="NexusFlow Agent Hub",
    version="1.0.0",
    description="Star-topology scheduler for RAG, intent, summary and memory agents.",
    lifespan=lifespan,
)
app.mount("/metrics", make_asgi_app())
app.include_router(admin_router)

# /v1/call also serves custom SubAgents, so it stays mounted even when tools
# are disabled; the tool branch enforces its own switch.
app.include_router(call_router)

if hub.hitl_enabled or hub.tools_enabled or hub.workflow_enabled:
    from nexusflow_agents.api.approvals import router as approvals_router

    app.include_router(approvals_router)

if hub.mcp_enabled:
    from nexusflow_agents.mcp.server import router as mcp_router

    app.include_router(mcp_router)

if hub.tools_enabled or hub.workflow_enabled or hub.hitl_enabled:
    from nexusflow_agents.api.audit import router as audit_router

    app.include_router(audit_router)

if hub.role in {"all", "rag"}:
    from nexusflow_agents.agents.rag.api.routes import router as rag_router

    app.include_router(rag_router)

if hub.role in {"all", "intent"}:
    from nexusflow_agents.agents.intent.api.routes import router as intent_router

    app.include_router(intent_router)

if hub.role in {"all", "summary"}:
    from nexusflow_agents.agents.summary.api.routes import router as summary_router

    app.include_router(summary_router)

if hub.role in {"all", "memory"}:
    from nexusflow_agents.agents.memory.api.routes import router as memory_router

    app.include_router(memory_router)


@app.exception_handler(HTTPException)
async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
    # Keep the gateway/web error shape consistent with the Go services.
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})


def health_payload() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "agent-hub",
        "role": hub.role,
        "mode": hub.mode,
    }


@app.get("/healthz")
def healthz() -> dict[str, object]:
    return health_payload()


@app.get("/readyz")
def readyz() -> JSONResponse:
    payload = get_runtime().readiness()
    return JSONResponse(
        payload,
        status_code=200 if payload["status"] == "ok" else 503,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    uvicorn.run("nexusflow_agents.main:app", host="0.0.0.0", port=hub.port)
