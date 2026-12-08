from __future__ import annotations

import pytest

from nexusflow_agents.agents.memory.core.config import Settings
from nexusflow_agents.agents.memory.deps import build_store
from nexusflow_agents.agents.memory.embedding import HttpEmbedder
from nexusflow_agents.agents.memory.graph import ExtractGraph
from nexusflow_agents.agents.memory.store import InMemoryMemoryStore, QdrantMemoryStore


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_strict_memory_requires_qdrant_and_postgres() -> None:
    settings = _settings(strict=True, database_url="", qdrant_url="", driver="memory")

    assert settings.store_kind == "qdrant"
    with pytest.raises(ValueError, match="MEMORY_DATABASE_URL"):
        build_store(settings)


def test_strict_memory_embedding_never_falls_back_to_lexical() -> None:
    embedder = HttpEmbedder(_settings(strict=True))

    with pytest.raises(RuntimeError, match="embedding service"):
        embedder.embed(["weekend only"])


def test_strict_memory_extraction_never_falls_back_to_rules() -> None:
    settings = _settings(strict=True)
    extract = ExtractGraph(settings, InMemoryMemoryStore(), HttpEmbedder(settings))

    with pytest.raises(RuntimeError, match="extraction LLM"):
        extract.invoke(
            "t1", "u1", [{"role": "user", "content": "I prefer concise answers"}]
        )


def test_strict_qdrant_recall_raises_instead_of_lexical_fallback() -> None:
    class Content:
        searched = False

        def search(self, *_args: object, **_kwargs: object) -> list[dict[str, object]]:
            self.searched = True
            return [{"id": "fallback", "content": "must not be used"}]

    class BrokenQdrant:
        def query_points(self, **_kwargs: object) -> object:
            raise ConnectionError("qdrant unavailable")

    content = Content()
    store = QdrantMemoryStore(
        "postgresql://unused",
        "http://qdrant",
        embedding_dim=3,
        content_store=content,
        client=BrokenQdrant(),
        ensure_collection=False,
        strict=True,
    )

    with pytest.raises((ConnectionError, ModuleNotFoundError)):
        store.search("t1", "u1", "query", [1.0, 0.0, 0.0], 3)
    assert content.searched is False
