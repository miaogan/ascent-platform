from __future__ import annotations

import asyncio

import pytest

from app.core.config import Settings
from app.retrieval import pipeline, recall
from app.retrieval.fusion import Chunk
from app.schemas import RecallRoute, SearchRequest


def test_environment_flag_is_not_a_retrieval_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLAMAINDEX_STRICT_RETRIEVAL", "false")

    configured = Settings(_env_file=None)

    assert not hasattr(configured, "strict_retrieval")


def test_any_route_failure_fails_closed_when_environment_disables_strict_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLAMAINDEX_STRICT_RETRIEVAL", "false")

    def retrieve(route, query, filters):
        if route.type == "bm25":
            raise RuntimeError("sparse index down")
        return [Chunk("v1", "vector hit")]

    monkeypatch.setattr(pipeline, "retrieve", retrieve)
    with pytest.raises(pipeline.RecallUnavailable):
        asyncio.run(
            pipeline.search(
                SearchRequest(
                    query="anything",
                    routes=[RecallRoute(type="vector"), RecallRoute(type="bm25")],
                )
            )
        )


def test_rerank_failure_never_returns_rrf_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLAMAINDEX_STRICT_RETRIEVAL", "false")
    monkeypatch.setattr(pipeline.settings, "rerank_url", "http://rerank")
    monkeypatch.setattr(
        pipeline,
        "retrieve",
        lambda route, query, filters: [Chunk("v1", "vector hit")],
    )

    def fail(*_args, **_kwargs):
        raise RuntimeError("rerank down")

    monkeypatch.setattr(pipeline, "rerank", fail)
    with pytest.raises(pipeline.RecallUnavailable):
        asyncio.run(
            pipeline.search(
                SearchRequest(
                    query="anything",
                    routes=[RecallRoute(type="vector")],
                    rerank_model="bge",
                )
            )
        )


def test_graph_failure_never_uses_cooccurrence_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLAMAINDEX_STRICT_RETRIEVAL", "false")
    monkeypatch.setattr(recall.lightrag_engine, "enabled", lambda: False)

    with pytest.raises(recall.RecallUnavailable):
        recall._graph_recall("q", 3, {"tenant_id": "t1", "kb_id": "kb1"})
