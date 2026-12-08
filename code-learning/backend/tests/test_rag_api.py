"""Fail-closed RAG contract for the fused Ascent runtime."""

from __future__ import annotations

from typing import Any

import pytest

from app.core.config import get_settings


@pytest.fixture()
def fusion_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("NEXUSFLOW_BASE_URL", "http://nexusflow-gateway:8080")
    monkeypatch.setenv("JWT_SECRET", "x" * 64)
    monkeypatch.setenv("DB_REPLICA_ENABLED", "false")
    monkeypatch.setenv("RAG_SEED_TUTORIALS", "false")
    monkeypatch.setenv("RAG_SEED_QUESTIONS", "false")
    monkeypatch.setenv("VECTOR_MODE", "nexusflow")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_status_reports_nexusflow_owned_index(client: Any) -> None:
    body = client.get("/api/rag/status").json()
    assert body["engine"] == "nexusflow"
    assert body["vector_mode"] == "nexusflow"
    assert body["vector_engine"] == "qdrant"
    assert "NexusFlow" in body["notice"]


@pytest.mark.parametrize("path", ["/api/rag/rebuild", "/api/rag/ingest"])
def test_local_index_mutation_is_unavailable(client: Any, path: str) -> None:
    payload = (
        {
            "items": [
                {
                    "chapter_id": "legacy",
                    "section_id": "intro",
                    "title": "Legacy",
                    "content": "must not be indexed",
                }
            ]
        }
        if path.endswith("ingest")
        else None
    )
    response = client.post(path, json=payload)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CAPABILITY_UNAVAILABLE"
    assert "不可用" in response.json()["error"]["message"]


def test_search_requires_nexusflow_identity(client: Any) -> None:
    response = client.post("/api/rag/search", json={"query": "Redis"})
    assert response.status_code == 401


def test_search_uses_nexusflow_only(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import rag as rag_router

    client.cookies.set("nf_at", "user-jwt")
    called: dict[str, Any] = {}

    async def fake_search(
        token: str, query: str, kb_ids: list[str], **kwargs: Any
    ) -> tuple[list[dict[str, Any]], str]:
        called.update(token=token, query=query, kb_ids=kb_ids, kwargs=kwargs)
        return (
            [
                {
                    "chunk_id": "c1",
                    "content": "Redis 持久化",
                    "score": 0.9,
                    "metadata": {
                        "source_type": "tutorial",
                        "chapter_id": "redis-durability",
                        "section_id": "rdb",
                    },
                }
            ],
            "trace-1",
        )

    monkeypatch.setattr(
        rag_router.nexusflow, "search_knowledge_bases_with_trace", fake_search
    )
    response = client.post(
        "/api/rag/search", json={"query": "Redis", "kinds": ["tutorial"], "limit": 3}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["engine"] == "nexusflow"
    assert body["items"][0]["ref_id"] == "redis-durability"
    assert body["trace_id"] == "trace-1"
    assert called["kb_ids"] == ["kb_sys_tutorials"]
    assert "search_chunks" not in vars(rag_router)


def test_answer_fails_when_search_has_no_evidence(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import rag as rag_router

    client.cookies.set("nf_at", "user-jwt")

    async def empty_search(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str]:
        return [], ""

    monkeypatch.setattr(
        rag_router.nexusflow, "search_knowledge_bases_with_trace", empty_search
    )
    empty_response = client.post("/api/rag/search", json={"query": "未知问题"})
    assert empty_response.status_code == 503
    assert empty_response.json()["error"]["code"] == "CAPABILITY_UNAVAILABLE"
    response = client.post("/api/rag/answer", json={"query": "未知问题"})

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "CAPABILITY_UNAVAILABLE"
    assert body["error"]["retryable"] is True
    assert "不可用" in body["error"]["message"]


def test_answer_uses_grounded_nexusflow_chat(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import rag as rag_router

    client.cookies.set("nf_at", "user-jwt")

    async def fake_search(*_args: Any, **_kwargs: Any) -> tuple[list[dict[str, Any]], str]:
        return (
            [
                {
                    "chunk_id": "c1",
                    "content": "索引是加速查询的物理结构",
                    "score": 0.9,
                    "metadata": {
                        "source_type": "tutorial",
                        "chapter_id": "db-index",
                        "section_id": "intro",
                    },
                }
            ],
            "trace-search",
        )

    seen: dict[str, Any] = {}

    async def fake_chat(_token: str, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {
            "answer": "索引用于加速查询。",
            "citations": [
                {
                    "chunk_id": "c1",
                    "content": "索引是加速查询的物理结构",
                    "score": 0.9,
                    "meta": {
                        "source_type": "tutorial",
                        "chapter_id": "db-index",
                        "section_id": "intro",
                    },
                }
            ],
            "trace_id": "trace-chat",
        }

    monkeypatch.setattr(
        rag_router.nexusflow, "search_knowledge_bases_with_trace", fake_search
    )
    monkeypatch.setattr(rag_router.nexusflow, "chat_complete", fake_chat)

    response = client.post("/api/rag/answer", json={"query": "什么是指引"})

    assert response.status_code == 200
    body = response.json()
    assert body["engine"] == "nexusflow"
    assert body["trace_id"] == "trace-chat"
    assert body["citations"][0]["ref_id"] == "db-index"
    assert "材料" in seen["system_prompt"]


def test_upstream_failure_maps_to_capability_unavailable(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.errors import capability_unavailable
    from app.routers import rag as rag_router

    client.cookies.set("nf_at", "user-jwt")

    async def unavailable(*_args: Any, **_kwargs: Any) -> Any:
        raise capability_unavailable("RAG 检索", "Qdrant 不可达")

    monkeypatch.setattr(
        rag_router.nexusflow, "search_knowledge_bases_with_trace", unavailable
    )
    response = client.post("/api/rag/search", json={"query": "Redis"})

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "CAPABILITY_UNAVAILABLE"
    assert "Qdrant" in error["message"]
