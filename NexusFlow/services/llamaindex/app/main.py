import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from prometheus_client import make_asgi_app

from app.api.routes import router
from app.core.config import settings

app = FastAPI(
    title="NexusFlow LlamaIndex Service",
    version="4.0.0",
    description="Chunking, indexing, multi-route recall and rerank for NexusFlow.",
)
app.include_router(router)
app.mount("/metrics", make_asgi_app())


@app.get("/healthz")
def healthz() -> dict[str, str]:
    if settings.strict_retrieval:
        missing = []
        if not settings.qdrant_url.strip():
            missing.append("LLAMAINDEX_QDRANT_URL")
        if not settings.embedding_api_base.strip():
            missing.append("LLAMAINDEX_EMBEDDING_API_BASE")
        if not settings.embedding_api_key.strip():
            missing.append("LLAMAINDEX_EMBEDDING_API_KEY")
        if settings.lightrag_enabled:
            if not settings.llm_base_url.strip():
                missing.append("LLAMAINDEX_LLM_BASE_URL")
            if not settings.llm_api_key.strip():
                missing.append("LLAMAINDEX_LLM_API_KEY")
        if missing:
            raise HTTPException(
                status_code=503,
                detail="missing required retrieval configuration: " + ", ".join(missing),
            )
        try:
            resp = httpx.get(settings.qdrant_url.rstrip("/") + "/healthz", timeout=2.0)
            resp.raise_for_status()
        except Exception as exc:  # readiness surfaces dependency failure
            raise HTTPException(status_code=503, detail=f"Qdrant is unavailable: {exc}") from exc
    return {"status": "ok", "service": "llamaindex"}


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=settings.host, port=settings.port)
