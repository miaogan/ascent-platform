from __future__ import annotations

import pytest

from app.core.config import settings


class _Response:
    def raise_for_status(self) -> None:
        return None


def test_healthz_requires_qdrant(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(settings, "strict_retrieval", True)
    monkeypatch.setattr(settings, "qdrant_url", "http://qdrant:6333")
    monkeypatch.setattr(settings, "embedding_api_base", "http://embedding/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "local")
    monkeypatch.setattr(main.httpx, "get", lambda *_args, **_kwargs: _Response())

    assert TestClient(main.app).get("/healthz").status_code == 200


def test_healthz_reports_qdrant_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(settings, "strict_retrieval", True)
    monkeypatch.setattr(settings, "qdrant_url", "http://qdrant:6333")
    monkeypatch.setattr(settings, "embedding_api_base", "http://embedding/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "local")

    def down(*_args, **_kwargs):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(main.httpx, "get", down)

    response = TestClient(main.app).get("/healthz")
    assert response.status_code == 503
    assert "Qdrant" in response.json()["detail"]
