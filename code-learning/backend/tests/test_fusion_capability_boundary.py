"""Fused long-term-memory boundary tests."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.core.config import get_settings


@pytest.fixture()
def fusion_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("NEXUSFLOW_BASE_URL", "http://nexusflow-gateway:8080")
    monkeypatch.setenv("JWT_SECRET", "x" * 64)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_taifu_memory_list_forwards_to_nexusflow(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import taifu as taifu_router

    client.cookies.set("nf_at", "user-jwt")

    async def fake_list(token: str, *, limit: int = 20) -> list[dict[str, Any]]:
        assert token == "user-jwt"
        assert limit == 20
        return [{"id": "m1", "content": "只能周末学习", "created_at": "2026-12-03"}]

    monkeypatch.setattr(taifu_router.nexusflow, "list_memories", fake_list)

    response = client.get("/api/taifu/memories")

    assert response.status_code == 200
    assert response.json()["items"] == [
        {"id": "m1", "content": "只能周末学习", "created_at": "2026-12-03"}
    ]


def test_taifu_memory_delete_forwards_to_nexusflow(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import taifu as taifu_router

    client.cookies.set("nf_at", "user-jwt")
    seen: list[tuple[str, str]] = []

    async def fake_delete(token: str, memory_id: str) -> bool:
        seen.append((token, memory_id))
        return True

    monkeypatch.setattr(taifu_router.nexusflow, "delete_memory", fake_delete)

    response = client.delete("/api/taifu/memories/m1")

    assert response.status_code == 200
    assert response.json()["deleted"] == 1
    assert seen == [("user-jwt", "m1")]


def test_taifu_remember_writes_to_nexusflow_only(
    fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core import repository
    from app.services.taifu import tools

    seen: list[dict[str, str]] = []

    async def fake_extract(
        token: str, messages: list[dict[str, str]]
    ) -> dict[str, Any]:
        assert token == "user-jwt"
        seen.extend(messages)
        return {
            "created": 1,
            "merged": 0,
            "memories": [{"id": "m2", "content": "更想留在杭州"}],
        }

    monkeypatch.setattr(tools.nexusflow, "extract_memories", fake_extract)
    context = tools.ToolContext(
        profile=None,
        report=None,
        attempts=[],
        memories=[],
        access_token="user-jwt",
    )

    result = asyncio.run(
        tools.run("remember", '{"content":"更想留在杭州"}', context)
    )

    assert result["ok"] is True
    assert result["summary"] == "更想留在杭州"
    assert context.memories_added == 1
    assert seen == [{"role": "user", "content": "更想留在杭州"}]
    assert repository.list_taifu_memories() == []
