from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from nexusflow_agents.agents.memory.rules import clean_content
from nexusflow_agents.agents.memory.similarity import cosine, lexical_score, vector_literal
from nexusflow_agents.agents.memory.vector_index import (
    index_statements,
    normalize_index_type,
    runtime_settings,
)

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


_UNSET = object()

_SCOPE_DEFAULTS: dict[str, Any] = {
    "account_id": "",
    "persona_id": "_default",
    "team_id": "_default",
    "profile": "private",
    "shareable": False,
}


def _scope_meta(scope: dict[str, Any] | None) -> dict[str, Any]:
    raw = dict(scope or {})
    profile = str(raw.get("profile") or "private")
    if profile not in {"private", "public"}:
        profile = "private"
    return {
        "account_id": str(raw.get("account_id") or ""),
        "persona_id": str(raw.get("persona_id") or "_default"),
        "team_id": str(raw.get("team_id") or "_default"),
        "profile": profile,
        "shareable": bool(raw.get("shareable") or False),
    }


def _row_scope(row: dict[str, Any]) -> dict[str, Any]:
    return _scope_meta(row)


def _same_scope(row: dict[str, Any], scope: dict[str, Any]) -> bool:
    return _row_scope(row) == _scope_meta(scope)


def _visible(row: dict[str, Any], user_id: str, scope: dict[str, Any]) -> bool:
    """Apply the memory visibility contract before scoring a candidate."""
    meta = _scope_meta(scope)
    if meta["account_id"] and str(row.get("account_id") or "") != meta["account_id"]:
        return False
    if meta["profile"] == "public" and not bool(row.get("shareable")):
        return False
    if bool(row.get("shareable")):
        return True
    if (
        str(row.get("user_id") or "") == user_id
        and str(row.get("persona_id") or "_default") == meta["persona_id"]
    ):
        return True
    return (
        str(row.get("team_id") or "") == meta["team_id"]
        and meta["team_id"] != "_default"
        and str(row.get("persona_id") or "") == "_default"
    )


def _postgres_scope_filter(
    user_id: str,
    scope: dict[str, Any] | None,
    args: list[Any],
) -> str:
    """Build the pre-ranking SQL predicate for memory visibility."""
    if not scope:
        args.append(user_id)
        return "user_id = %s"
    meta = _scope_meta(scope)
    if meta["profile"] == "public":
        if meta["account_id"]:
            args.append(meta["account_id"])
            return "shareable = TRUE AND account_id = %s"
        return "shareable = TRUE"

    clauses = ["shareable = TRUE"]
    clauses.append(
        "(user_id = %s AND (persona_id = %s OR persona_id = '_default'))"
    )
    args.extend([user_id, meta["persona_id"]])
    if meta["team_id"] and meta["team_id"] != "_default":
        clauses.append("(team_id = %s AND persona_id = '_default')")
        args.append(meta["team_id"])
    predicate = "(" + " OR ".join(clauses) + ")"
    if meta["account_id"]:
        # Account isolation is an additional hard boundary, never a way to
        # broaden the owner/team/shareable grant.
        args.append(meta["account_id"])
        predicate += " AND account_id = %s"
    return predicate


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _expired(value: Any) -> bool:
    parsed = _parse_ts(value)
    return parsed is not None and parsed <= datetime.now(UTC)


def _default_expiry(ttl_days: int) -> str | None:
    if ttl_days <= 0:
        return None
    return (datetime.now(UTC) + timedelta(days=ttl_days)).isoformat()


def _resolve_expiry(candidate: dict[str, Any], ttl_days: int) -> str | None | object:
    """Return the expiry to store, or ``_UNSET`` to keep the current value."""
    if "expires_at" in candidate:
        return candidate.get("expires_at") or None
    default = _default_expiry(ttl_days)
    return default if default is not None else _UNSET


class MemoryStore(Protocol):
    def upsert(
        self,
        tenant_id: str,
        user_id: str,
        candidates: list[dict[str, Any]],
        scope: dict[str, Any] | None = None,
    ) -> tuple[int, int]: ...

    def search(
        self,
        tenant_id: str,
        user_id: str,
        query_text: str,
        query_embedding: list[float] | None,
        top_k: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]: ...

    def list(
        self,
        tenant_id: str,
        user_id: str,
        limit: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]: ...

    def update(
        self,
        tenant_id: str,
        user_id: str,
        memory_id: str,
        *,
        content: str | None = None,
        kind: str | None = None,
        expires_at: Any = _UNSET,
    ) -> dict[str, Any] | None: ...

    def delete(self, tenant_id: str, user_id: str, memory_id: str) -> bool: ...


class InMemoryMemoryStore:
    """Process-local memories, scoped by tenant + user."""

    def __init__(self, dedupe_threshold: float = 0.85, ttl_days: int = 0) -> None:
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._threshold = dedupe_threshold
        self._ttl_days = ttl_days

    def upsert(
        self,
        tenant_id: str,
        user_id: str,
        candidates: list[dict[str, Any]],
        scope: dict[str, Any] | None = None,
    ) -> tuple[int, int]:
        created = merged = 0
        meta = _scope_meta(scope)
        with self._lock:
            rows = self._data.setdefault((tenant_id, user_id), [])
            live = [row for row in rows if not _expired(row.get("expires_at"))]
            rows[:] = live
            for candidate in candidates:
                content = clean_content(candidate.get("content") or "")
                if not content:
                    continue
                match = self._find(rows, content, meta)
                if match is not None:
                    self._apply(match, candidate, content)
                    merged += 1
                else:
                    row = self._new_row(candidate, content, meta)
                    rows.append(row)
                    created += 1
        return created, merged

    def update(
        self,
        tenant_id: str,
        user_id: str,
        memory_id: str,
        *,
        content: str | None = None,
        kind: str | None = None,
        expires_at: Any = _UNSET,
    ) -> dict[str, Any] | None:
        with self._lock:
            for row in self._data.get((tenant_id, user_id), []):
                if row["id"] != memory_id:
                    continue
                if expires_at is not _UNSET:
                    row["expires_at"] = expires_at or None
                elif self._ttl_days > 0:
                    row["expires_at"] = _default_expiry(self._ttl_days)
                if content is not None:
                    cleaned = clean_content(content)
                    if cleaned:
                        row["content"] = cleaned
                        row["normalized"] = cleaned.lower()
                if kind is not None:
                    row["kind"] = kind
                row["updated_at"] = _now()
                return dict(row)
        return None

    def delete(self, tenant_id: str, user_id: str, memory_id: str) -> bool:
        with self._lock:
            rows = self._data.get((tenant_id, user_id), [])
            remaining = [row for row in rows if row["id"] != memory_id]
            self._data[(tenant_id, user_id)] = remaining
            return len(remaining) != len(rows)

    def _find(
        self,
        rows: list[dict[str, Any]],
        content: str,
        scope: dict[str, Any],
    ) -> dict[str, Any] | None:
        normalized = content.lower()
        for row in rows:
            if not _same_scope(row, scope):
                continue
            if row["normalized"] == normalized:
                return row
            if lexical_score(row["content"], content) >= self._threshold:
                return row
        return None

    def _new_row(
        self,
        candidate: dict[str, Any],
        content: str,
        scope: dict[str, Any],
    ) -> dict[str, Any]:
        ts = _now()
        expiry = _resolve_expiry(candidate, self._ttl_days)
        return {
            "id": uuid.uuid4().hex,
            "content": content,
            "kind": candidate.get("kind") or "fact",
            "normalized": content.lower(),
            "embedding": candidate.get("embedding"),
            "expires_at": None if expiry is _UNSET else expiry,
            "created_at": ts,
            "updated_at": ts,
            **_scope_meta(scope),
        }

    def _apply(
        self, row: dict[str, Any], candidate: dict[str, Any], content: str
    ) -> None:
        row["content"] = content
        row["normalized"] = content.lower()
        row["kind"] = candidate.get("kind") or row["kind"]
        if candidate.get("embedding"):
            row["embedding"] = candidate["embedding"]
        expiry = _resolve_expiry(candidate, self._ttl_days)
        if expiry is not _UNSET:
            row["expires_at"] = expiry
        row["updated_at"] = _now()

    def search(
        self,
        tenant_id: str,
        user_id: str,
        query_text: str,
        query_embedding: list[float] | None,
        top_k: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        meta = _scope_meta(scope)
        with self._lock:
            owner_rows = [
                {**dict(row), "tenant_id": tenant_id, "user_id": user_id}
                for row in self._data.get((tenant_id, user_id), [])
            ]
            if meta["team_id"] != "_default":
                for (row_tenant, _row_user), rows in self._data.items():
                    if row_tenant == tenant_id:
                        owner_rows.extend(
                            {
                                **dict(row),
                                "tenant_id": row_tenant,
                                "user_id": _row_user,
                            }
                            for row in rows
                        )
            rows = list({
                (
                    str(row.get("tenant_id") or ""),
                    str(row.get("user_id") or ""),
                    str(row.get("id") or ""),
                ): row
                for row in owner_rows
            }.values())
        scored: list[dict[str, Any]] = []
        for row in rows:
            if _expired(row.get("expires_at")):
                continue
            if scope is not None and not _visible(row, user_id, meta):
                continue
            if query_embedding is not None:
                score = cosine(query_embedding, row.get("embedding"))
            else:
                score = lexical_score(query_text, row["content"])
            if score > 0:
                scored.append({**row, "score": round(score, 4)})
        scored.sort(key=lambda item: (item["score"], item["updated_at"]), reverse=True)
        return scored[:top_k]

    def list(
        self,
        tenant_id: str,
        user_id: str,
        limit: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        meta = _scope_meta(scope)
        supplied = bool((scope or {}).get("_filters_supplied"))
        shareable_supplied = bool((scope or {}).get("_shareable_supplied"))
        with self._lock:
            rows = [dict(row) for row in self._data.get((tenant_id, user_id), [])]
        rows = [row for row in rows if not _expired(row.get("expires_at"))]
        if supplied:
            rows = [
                row
                for row in rows
                if (not meta["account_id"] or row.get("account_id") == meta["account_id"])
                and (
                    not meta["persona_id"]
                    or meta["persona_id"] == "_default"
                    or row.get("persona_id") == meta["persona_id"]
                )
                and (
                    not meta["team_id"]
                    or meta["team_id"] == "_default"
                    or row.get("team_id") == meta["team_id"]
                )
                and (not meta["profile"] or row.get("profile") == meta["profile"])
                and (
                    not shareable_supplied
                    or bool(row.get("shareable")) == meta["shareable"]
                )
            ]
        rows.sort(key=lambda item: item["updated_at"], reverse=True)
        return [{**row, "score": 0.0} for row in rows[:limit]]


class PostgresMemoryStore:
    """Persists memories in ``rag_memories``.

    With embeddings enabled the table uses a pgvector column and cosine search;
    otherwise recall falls back to lexical scoring over recent rows.
    """

    def __init__(
        self,
        dsn: str,
        *,
        embedding_dim: int = 0,
        dedupe_threshold: float = 0.85,
        max_candidates: int = 300,
        ttl_days: int = 0,
        vector_index: str = "hnsw",
        vector_index_recreate: bool = False,
        hnsw_m: int = 16,
        hnsw_ef_construction: int = 64,
        hnsw_ef_search: int = 40,
        ivfflat_lists: int = 100,
        ivfflat_probes: int = 10,
    ) -> None:
        self._dsn = dsn
        self._dim = embedding_dim
        self._threshold = dedupe_threshold
        self._max_candidates = max_candidates
        self._ttl_days = ttl_days
        self._index_type = normalize_index_type(vector_index)
        self._index_recreate = vector_index_recreate
        self._hnsw_m = hnsw_m
        self._hnsw_ef_construction = hnsw_ef_construction
        self._hnsw_ef_search = hnsw_ef_search
        self._ivfflat_lists = ivfflat_lists
        self._ivfflat_probes = ivfflat_probes
        self._init_schema()

    def _connect(self):  # pragma: no cover - exercised against a real database
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self._dsn, row_factory=dict_row)

    def _init_schema(self) -> None:  # pragma: no cover - real database only
        embedding_column = (
            f"embedding vector({self._dim})," if self._dim else ""
        )
        with self._connect() as conn:
            if self._dim:
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS rag_memories (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    account_id TEXT NOT NULL DEFAULT '',
                    persona_id TEXT NOT NULL DEFAULT '_default',
                    team_id TEXT NOT NULL DEFAULT '_default',
                    profile TEXT NOT NULL DEFAULT 'private',
                    shareable BOOLEAN NOT NULL DEFAULT FALSE,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    normalized TEXT NOT NULL,
                    {embedding_column}
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    expires_at TIMESTAMPTZ
                )
                """
            )
            conn.execute(
                "ALTER TABLE rag_memories "
                "ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ"
            )
            for column, ddl in (
                ("account_id", "TEXT NOT NULL DEFAULT ''"),
                ("persona_id", "TEXT NOT NULL DEFAULT '_default'"),
                ("team_id", "TEXT NOT NULL DEFAULT '_default'"),
                ("profile", "TEXT NOT NULL DEFAULT 'private'"),
                ("shareable", "BOOLEAN NOT NULL DEFAULT FALSE"),
            ):
                conn.execute(
                    f"ALTER TABLE rag_memories ADD COLUMN IF NOT EXISTS {column} {ddl}"
                )
            conn.execute(
                "UPDATE rag_memories SET account_id = user_id WHERE account_id = ''"
            )
            if self._dim:
                conn.execute(
                    "ALTER TABLE rag_memories "
                    f"ADD COLUMN IF NOT EXISTS embedding vector({self._dim})"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS rag_memories_owner_idx "
                "ON rag_memories (tenant_id, user_id, updated_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS rag_memories_scope_idx "
                "ON rag_memories "
                "(tenant_id, account_id, persona_id, team_id, shareable, updated_at DESC)"
            )
            statements = index_statements(
                index_type=self._index_type,
                dim=self._dim,
                m=self._hnsw_m,
                ef_construction=self._hnsw_ef_construction,
                lists=self._ivfflat_lists,
                recreate=self._index_recreate,
            )
            for statement in statements:
                try:
                    conn.execute(statement)
                except Exception as exc:  # noqa: BLE001 - index tuning is best-effort
                    logger.warning("vector index setup failed: %s", exc)

    def upsert(
        self,
        tenant_id: str,
        user_id: str,
        candidates: list[dict[str, Any]],
        scope: dict[str, Any] | None = None,
    ) -> tuple[int, int]:  # pragma: no cover - real database only
        created, merged, _ = self.upsert_detailed(
            tenant_id, user_id, candidates, scope
        )
        return created, merged

    def upsert_detailed(
        self,
        tenant_id: str,
        user_id: str,
        candidates: list[dict[str, Any]],
        scope: dict[str, Any] | None = None,
    ) -> tuple[int, int, list[dict[str, Any]]]:  # pragma: no cover - real database only
        """Persist content and return the rows touched by this batch.

        The Qdrant driver uses the returned embeddings to update its vector
        index; Postgres remains the source of truth for content.
        """
        created = merged = 0
        changed: list[dict[str, Any]] = []
        meta = _scope_meta(scope)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, content, kind, normalized, expires_at,
                       account_id, persona_id, team_id, profile, shareable
                FROM rag_memories
                WHERE tenant_id = %s AND user_id = %s
                ORDER BY updated_at DESC
                LIMIT %s
                """,
                (tenant_id, user_id, self._max_candidates),
            ).fetchall()
            existing = [
                dict(row)
                for row in rows
                if not _expired(row.get("expires_at"))
            ]
            for candidate in candidates:
                content = clean_content(candidate.get("content") or "")
                if not content:
                    continue
                normalized = content.lower()
                match = self._find(existing, content, meta)
                embedding = candidate.get("embedding")
                kind = candidate.get("kind") or "fact"
                expiry = _resolve_expiry(candidate, self._ttl_days)
                if match is not None:
                    kind = candidate.get("kind") or match["kind"]
                    effective = {**candidate, "kind": kind}
                    self._update(conn, match["id"], effective, content, expiry)
                    match.update(
                        {
                            "content": content,
                            "kind": kind,
                            "normalized": normalized,
                            **meta,
                        }
                    )
                    if expiry is not _UNSET:
                        match["expires_at"] = expiry
                    if embedding:
                        match["embedding"] = embedding
                    changed.append(
                        {
                            "id": match["id"],
                            "content": content,
                            "kind": kind,
                            "embedding": embedding,
                            **meta,
                        }
                    )
                    merged += 1
                else:
                    new_id = uuid.uuid4().hex
                    self._insert(
                        conn,
                        new_id,
                        tenant_id,
                        user_id,
                        candidate,
                        content,
                        expiry,
                        meta,
                    )
                    existing.append(
                        {
                            "id": new_id,
                            "content": content,
                            "kind": kind,
                            "normalized": normalized,
                            "expires_at": None if expiry is _UNSET else expiry,
                            **meta,
                        }
                    )
                    changed.append(
                        {
                            "id": new_id,
                            "content": content,
                            "kind": kind,
                            "embedding": embedding,
                            **meta,
                        }
                    )
                    created += 1
        return created, merged, changed

    def _find(
        self,
        rows: list[dict[str, Any]],
        content: str,
        scope: dict[str, Any],
    ) -> dict[str, Any] | None:
        normalized = content.lower()
        for row in rows:
            if not _same_scope(row, scope):
                continue
            if row["normalized"] == normalized:
                return row
            if lexical_score(row["content"], content) >= self._threshold:
                return row
        return None

    def _insert(
        self,
        conn: Any,
        memory_id: str,
        tenant_id: str,
        user_id: str,
        candidate: dict[str, Any],
        content: str,
        expiry: Any = _UNSET,
        scope: dict[str, Any] | None = None,
    ) -> None:
        embedding = candidate.get("embedding")
        expires = None if expiry is _UNSET else expiry
        meta = _scope_meta(scope)
        if self._dim and embedding:
            conn.execute(
                """
                INSERT INTO rag_memories
                    (id, tenant_id, user_id, account_id, persona_id, team_id,
                     profile, shareable, kind, content, normalized, embedding, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)
                """,
                (
                    memory_id,
                    tenant_id,
                    user_id,
                    meta["account_id"],
                    meta["persona_id"],
                    meta["team_id"],
                    meta["profile"],
                    meta["shareable"],
                    candidate.get("kind") or "fact",
                    content,
                    content.lower(),
                    vector_literal(embedding),
                    expires,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO rag_memories
                    (id, tenant_id, user_id, account_id, persona_id, team_id,
                     profile, shareable, kind, content, normalized, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    memory_id,
                    tenant_id,
                    user_id,
                    meta["account_id"],
                    meta["persona_id"],
                    meta["team_id"],
                    meta["profile"],
                    meta["shareable"],
                    candidate.get("kind") or "fact",
                    content,
                    content.lower(),
                    expires,
                ),
            )

    def _update(
        self,
        conn: Any,
        memory_id: str,
        candidate: dict[str, Any],
        content: str,
        expiry: Any = _UNSET,
    ) -> None:
        embedding = candidate.get("embedding")
        if self._dim and embedding:
            conn.execute(
                """
                UPDATE rag_memories
                SET kind = %s, content = %s, normalized = %s,
                    embedding = %s::vector,
                    expires_at = CASE WHEN %s THEN expires_at ELSE %s END,
                    updated_at = now()
                WHERE id = %s
                """,
                (
                    candidate.get("kind") or "fact",
                    content,
                    content.lower(),
                    vector_literal(embedding),
                    expiry is _UNSET,
                    None if expiry is _UNSET else expiry,
                    memory_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE rag_memories
                SET kind = %s, content = %s, normalized = %s,
                    expires_at = CASE WHEN %s THEN expires_at ELSE %s END,
                    updated_at = now()
                WHERE id = %s
                """,
                (
                    candidate.get("kind") or "fact",
                    content,
                    content.lower(),
                    expiry is _UNSET,
                    None if expiry is _UNSET else expiry,
                    memory_id,
                ),
            )

    def _apply_runtime_settings(self, conn: Any) -> None:
        """Tunes recall for this connection (pgvector session GUCs)."""
        if not self._dim:
            return
        params = runtime_settings(
            index_type=self._index_type,
            ef_search=self._hnsw_ef_search,
            probes=self._ivfflat_probes,
        )
        for key, value in params.items():
            conn.execute("SELECT set_config(%s, %s, false)", (key, value))

    def search(
        self,
        tenant_id: str,
        user_id: str,
        query_text: str,
        query_embedding: list[float] | None,
        top_k: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:  # pragma: no cover - real database only
        scope_args: list[Any] = []
        predicate = _postgres_scope_filter(user_id, scope, scope_args)
        with self._connect() as conn:
            self._apply_runtime_settings(conn)
            if self._dim and query_embedding:
                literal = vector_literal(query_embedding)
                rows = conn.execute(
                    f"""
                    SELECT id, content, kind, expires_at,
                           created_at, updated_at, account_id, persona_id,
                           team_id, profile, shareable,
                           1 - (embedding <=> %s::vector) AS score
                    FROM rag_memories
                    WHERE tenant_id = %s AND {predicate}
                      AND embedding IS NOT NULL
                      AND (expires_at IS NULL OR expires_at > now())
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s
                    """,
                    (literal, tenant_id, *scope_args, literal, top_k),
                ).fetchall()
                return [
                    {
                        "id": row["id"],
                        "content": row["content"],
                        "kind": row["kind"],
                        "expires_at": _iso(row["expires_at"]) if row.get("expires_at") else None,
                        "created_at": _iso(row["created_at"]) if row.get("created_at") else None,
                        "updated_at": _iso(row["updated_at"]) if row.get("updated_at") else None,
                        "account_id": row.get("account_id") or "",
                        "persona_id": row.get("persona_id") or "_default",
                        "team_id": row.get("team_id") or "_default",
                        "profile": row.get("profile") or "private",
                        "shareable": bool(row.get("shareable")),
                        "score": round(float(row["score"]), 4),
                    }
                    for row in rows
                ]

            rows = conn.execute(
                f"""
                SELECT id, content, kind, expires_at,
                       created_at, updated_at, account_id, persona_id,
                       team_id, profile, shareable
                FROM rag_memories
                WHERE tenant_id = %s AND {predicate}
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY updated_at DESC
                LIMIT %s
                """,
                (tenant_id, *scope_args, self._max_candidates),
            ).fetchall()

        scored = [
            {
                "id": row["id"],
                "content": row["content"],
                "kind": row["kind"],
                "expires_at": _iso(row["expires_at"]) if row.get("expires_at") else None,
                "created_at": _iso(row["created_at"]) if row.get("created_at") else None,
                "updated_at": _iso(row["updated_at"]) if row.get("updated_at") else None,
                "account_id": row.get("account_id") or "",
                "persona_id": row.get("persona_id") or "_default",
                "team_id": row.get("team_id") or "_default",
                "profile": row.get("profile") or "private",
                "shareable": bool(row.get("shareable")),
                "score": round(lexical_score(query_text, row["content"]), 4),
            }
            for row in rows
        ]
        scored = [item for item in scored if item["score"] > 0]
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:top_k]

    def fetch(
        self,
        tenant_id: str,
        user_id: str,
        ids: list[str],
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:  # pragma: no cover - real database only
        """Load memory content for vector hits; Postgres is the source of truth."""
        if not ids:
            return []
        scope_args: list[Any] = []
        predicate = _postgres_scope_filter(user_id, scope, scope_args)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, content, kind, expires_at,
                       created_at, updated_at, account_id, persona_id,
                       team_id, profile, shareable
                FROM rag_memories
                WHERE tenant_id = %s AND {predicate} AND id = ANY(%s)
                  AND (expires_at IS NULL OR expires_at > now())
                """,
                (tenant_id, *scope_args, list(ids)),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "content": row["content"],
                "kind": row["kind"],
                "expires_at": _iso(row["expires_at"]) if row.get("expires_at") else None,
                "created_at": _iso(row["created_at"]) if row.get("created_at") else None,
                "updated_at": _iso(row["updated_at"]) if row.get("updated_at") else None,
                "account_id": row.get("account_id") or "",
                "persona_id": row.get("persona_id") or "_default",
                "team_id": row.get("team_id") or "_default",
                "profile": row.get("profile") or "private",
                "shareable": bool(row.get("shareable")),
            }
            for row in rows
        ]

    def update(
        self,
        tenant_id: str,
        user_id: str,
        memory_id: str,
        *,
        content: str | None = None,
        kind: str | None = None,
        expires_at: Any = _UNSET,
    ) -> dict[str, Any] | None:  # pragma: no cover - real database only
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, content, kind, expires_at
                FROM rag_memories
                WHERE id = %s AND tenant_id = %s AND user_id = %s
                """,
                (memory_id, tenant_id, user_id),
            ).fetchone()
            if row is None:
                return None
            new_content = row["content"]
            if content is not None:
                cleaned = clean_content(content)
                if cleaned:
                    new_content = cleaned
            new_kind = kind or row["kind"]
            if expires_at is _UNSET:
                if self._ttl_days > 0:
                    new_expiry: Any = _default_expiry(self._ttl_days)
                else:
                    new_expiry = row.get("expires_at")
            else:
                new_expiry = expires_at or None
            conn.execute(
                """
                UPDATE rag_memories
                SET content = %s, normalized = %s, kind = %s,
                    expires_at = %s, updated_at = now()
                WHERE id = %s
                """,
                (new_content, new_content.lower(), new_kind, new_expiry, memory_id),
            )
        return {
            "id": memory_id,
            "content": new_content,
            "kind": new_kind,
            "expires_at": _iso(new_expiry) if new_expiry else None,
        }

    def delete(
        self, tenant_id: str, user_id: str, memory_id: str
    ) -> bool:  # pragma: no cover - real database only
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM rag_memories WHERE id = %s AND tenant_id = %s AND user_id = %s",
                (memory_id, tenant_id, user_id),
            )
            return bool(cursor.rowcount)

    def iter_embeddings(
        self, batch_size: int = 500
    ) -> Iterator[dict[str, Any]]:  # pragma: no cover - real database only
        """Yield legacy pgvector rows for a one-time Qdrant backfill."""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT id, tenant_id, user_id, kind, embedding::text AS embedding
                FROM rag_memories
                WHERE embedding IS NOT NULL
                ORDER BY updated_at
                """
            )
            while True:
                batch = cursor.fetchmany(batch_size)
                if not batch:
                    break
                for row in batch:
                    yield dict(row)

    def list(
        self,
        tenant_id: str,
        user_id: str,
        limit: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:  # pragma: no cover - real database only
        supplied = bool((scope or {}).get("_filters_supplied"))
        shareable_supplied = bool((scope or {}).get("_shareable_supplied"))
        meta = _scope_meta(scope)
        args: list[Any] = [tenant_id, user_id]
        filters = ["tenant_id = %s", "user_id = %s"]
        if supplied:
            if meta["account_id"]:
                filters.append("account_id = %s")
                args.append(meta["account_id"])
            if meta["persona_id"] and meta["persona_id"] != "_default":
                filters.append("persona_id = %s")
                args.append(meta["persona_id"])
            if meta["team_id"] and meta["team_id"] != "_default":
                filters.append("team_id = %s")
                args.append(meta["team_id"])
            if scope and scope.get("profile"):
                filters.append("profile = %s")
                args.append(meta["profile"])
            if shareable_supplied:
                filters.append("shareable = %s")
                args.append(meta["shareable"])
        args.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, content, kind, expires_at,
                       created_at, updated_at, account_id, persona_id,
                       team_id, profile, shareable
                FROM rag_memories
                WHERE {' AND '.join(filters)}
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY updated_at DESC
                LIMIT %s
                """,
                tuple(args),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "content": row["content"],
                "kind": row["kind"],
                "expires_at": _iso(row["expires_at"]) if row.get("expires_at") else None,
                "created_at": _iso(row["created_at"]) if row.get("created_at") else None,
                "updated_at": _iso(row["updated_at"]) if row.get("updated_at") else None,
                "account_id": row.get("account_id") or "",
                "persona_id": row.get("persona_id") or "_default",
                "team_id": row.get("team_id") or "_default",
                "profile": row.get("profile") or "private",
                "shareable": bool(row.get("shareable")),
                "score": 0.0,
            }
            for row in rows
        ]


def _parse_vector(value: Any) -> list[float]:
    """Accepts a list or the ``[0.1,0.2]`` text form returned by pgvector."""
    if isinstance(value, (list, tuple)):
        return [float(item) for item in value]
    if not value:
        return []
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [float(item) for item in parsed]


class QdrantMemoryStore:
    """Memory content in Postgres, memory vectors in Qdrant.

    Postgres stays the source of truth; Qdrant holds only the embedding and the
    owner/filter fields. Recall queries Qdrant for ids and then fetches content
    from Postgres, falling back to lexical recall whenever Qdrant is unavailable
    or returns no usable hits.
    """

    def __init__(
        self,
        dsn: str,
        qdrant_url: str,
        *,
        collection: str = "nexusflow_memories",
        embedding_dim: int = 0,
        dedupe_threshold: float = 0.85,
        max_candidates: int = 300,
        ttl_days: int = 0,
        content_store: Any | None = None,
        client: Any | None = None,
        ensure_collection: bool = True,
        strict: bool = False,
    ) -> None:
        self._dim = embedding_dim
        self._collection = collection
        self._qdrant_url = qdrant_url
        self._ensure_on_init = ensure_collection
        self._strict = strict
        self._lock = threading.Lock()
        self._content = content_store or PostgresMemoryStore(
            dsn,
            embedding_dim=0,
            dedupe_threshold=dedupe_threshold,
            max_candidates=max_candidates,
            ttl_days=ttl_days,
        )
        self._client = client
        self._ready = False
        self._retry_at = 0.0
        self._try_init()

    def _try_init(self) -> bool:
        """Lazily (re)connect so a late Qdrant start does not disable vectors."""
        if self._ready:
            return True
        if not self._dim:
            return False
        with self._lock:
            if self._ready:
                return True
            now = time.monotonic()
            if now < self._retry_at:
                return False
            try:
                if self._client is None:
                    if not self._qdrant_url:
                        return False
                    from qdrant_client import QdrantClient

                    self._client = QdrantClient(url=self._qdrant_url)
                if self._ensure_on_init:
                    self._ensure_collection()
                self._ready = True
            except Exception as exc:  # noqa: BLE001
                self._retry_at = now + 30.0
                logger.warning("qdrant memory store init failed: %s", exc)
                if self._strict:
                    raise
                return False
        return True

    @property
    def ready(self) -> bool:
        return self._try_init()

    def _ensure_collection(self) -> None:
        from qdrant_client import models as qmodels

        if self._client.collection_exists(self._collection):
            return
        try:
            self._client.create_collection(
                collection_name=self._collection,
                vectors_config={
                    "dense": qmodels.VectorParams(
                        size=self._dim, distance=qmodels.Distance.COSINE
                    )
                },
            )
            logger.info("created qdrant memory collection %s", self._collection)
        except Exception:
            # Another replica may have created it between the check and create.
            if not self._client.collection_exists(self._collection):
                raise

    @staticmethod
    def point_id(memory_id: str) -> str:
        try:
            return str(uuid.UUID(memory_id))
        except (ValueError, AttributeError, TypeError):
            return str(uuid.uuid5(uuid.NAMESPACE_URL, str(memory_id)))

    def _build_points(
        self,
        rows: list[dict[str, Any]],
        tenant_id: str = "",
        user_id: str = "",
    ) -> list:
        from qdrant_client import models as qmodels

        points = []
        for row in rows:
            embedding = _parse_vector(row.get("embedding"))
            if not embedding:
                continue
            payload = {
                "memory_id": str(row["id"]),
                "tenant_id": str(row.get("tenant_id") or tenant_id),
                "user_id": str(row.get("user_id") or user_id),
                "kind": str(row.get("kind") or "fact"),
            }
            if "account_id" in row:
                payload.update({
                    "account_id": str(row.get("account_id") or ""),
                    "persona_id": str(row.get("persona_id") or "_default"),
                    "team_id": str(row.get("team_id") or "_default"),
                    "profile": str(row.get("profile") or "private"),
                    "shareable": bool(row.get("shareable") or False),
                })
            points.append(
                qmodels.PointStruct(
                    id=self.point_id(str(row["id"])),
                    vector={"dense": embedding},
                    payload=payload,
                )
            )
        return points

    def _upsert_points(
        self,
        rows: list[dict[str, Any]],
        tenant_id: str = "",
        user_id: str = "",
    ) -> int:
        points = self._build_points(rows, tenant_id, user_id)
        if points:
            self._client.upsert(
                collection_name=self._collection, points=points, wait=True
            )
        return len(points)

    def upsert(
        self,
        tenant_id: str,
        user_id: str,
        candidates: list[dict[str, Any]],
        scope: dict[str, Any] | None = None,
    ) -> tuple[int, int]:
        if scope is None:
            created, merged, rows = self._content.upsert_detailed(
                tenant_id, user_id, candidates
            )
        else:
            created, merged, rows = self._content.upsert_detailed(
                tenant_id, user_id, candidates, scope
            )
        if rows and self._try_init():
            try:
                self._upsert_points(rows, tenant_id, user_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "qdrant memory sync failed for %s/%s: %s", tenant_id, user_id, exc
                )
                if self._strict:
                    raise
        elif rows and self._strict:
            raise RuntimeError("Qdrant is unavailable; memory write is incomplete")
        return created, merged

    def _query_points(
        self,
        tenant_id: str,
        user_id: str,
        query_embedding: list[float],
        top_k: int,
        scope: dict[str, Any] | None = None,
    ) -> list[tuple[str, float]]:
        from qdrant_client import models as qmodels

        meta = _scope_meta(scope)
        must = [
            qmodels.FieldCondition(
                key="tenant_id", match=qmodels.MatchValue(value=tenant_id)
            )
        ]
        if scope is None:
            must.append(
                qmodels.FieldCondition(
                    key="user_id", match=qmodels.MatchValue(value=user_id)
                )
            )
            flt = qmodels.Filter(must=must)
        else:
            should = [
                qmodels.FieldCondition(
                    key="user_id", match=qmodels.MatchValue(value=user_id)
                ),
                qmodels.FieldCondition(
                    key="shareable", match=qmodels.MatchValue(value=True)
                ),
            ]
            if meta["team_id"] and meta["team_id"] != "_default":
                should.extend(
                    [
                        qmodels.FieldCondition(
                            key="team_id",
                            match=qmodels.MatchValue(value=meta["team_id"]),
                        ),
                        qmodels.FieldCondition(
                            key="persona_id",
                            match=qmodels.MatchValue(value="_default"),
                        ),
                    ]
                )
            if meta["account_id"]:
                must.append(
                    qmodels.FieldCondition(
                        key="account_id",
                        match=qmodels.MatchValue(value=meta["account_id"]),
                    )
                )
            if meta["profile"] == "public":
                must.append(
                    qmodels.FieldCondition(
                        key="shareable", match=qmodels.MatchValue(value=True)
                    )
                )
                should = None
            flt = qmodels.Filter(must=must, should=should)
        result = self._client.query_points(
            collection_name=self._collection,
            query=query_embedding,
            using="dense",
            query_filter=flt,
            limit=top_k,
            with_payload=True,
        )
        points = getattr(result, "points", result) or []
        hits: list[tuple[str, float]] = []
        for point in points:
            payload = point.payload or {}
            memory_id = payload.get("memory_id")
            if not memory_id:
                memory_id = str(point.id).replace("-", "")
            hits.append((str(memory_id), float(point.score or 0.0)))
        return hits

    def search(
        self,
        tenant_id: str,
        user_id: str,
        query_text: str,
        query_embedding: list[float] | None,
        top_k: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if self._strict and not query_embedding:
            raise RuntimeError("memory embedding is required in strict Ascent mode")
        if query_embedding and self._try_init():
            try:
                hits = self._query_points(
                    tenant_id, user_id, query_embedding, top_k, scope
                )
                if hits:
                    ids = [memory_id for memory_id, _ in hits]
                    if scope is None:
                        rows = self._content.fetch(tenant_id, user_id, ids)
                    else:
                        rows = self._content.fetch(
                            tenant_id, user_id, ids, scope
                        )
                    by_id = {str(row["id"]): row for row in rows}
                    out = []
                    for memory_id, score in hits:
                        row = by_id.get(memory_id)
                        if row is None:
                            continue
                        item = {
                            "id": row["id"],
                            "content": row["content"],
                            "kind": row.get("kind") or "fact",
                            "score": round(score, 4),
                        }
                        if "account_id" in row:
                            item.update({
                                "created_at": row.get("created_at"),
                                "updated_at": row.get("updated_at"),
                                "account_id": row.get("account_id") or "",
                                "persona_id": row.get("persona_id") or "_default",
                                "team_id": row.get("team_id") or "_default",
                                "profile": row.get("profile") or "private",
                                "shareable": bool(row.get("shareable")),
                            })
                        out.append(item)
                    if out:
                        return out
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "qdrant memory recall failed for %s/%s: %s",
                    tenant_id,
                    user_id,
                    exc,
                )
                if self._strict:
                    raise
        if self._strict:
            return []
        if scope is None:
            return self._content.search(
                tenant_id, user_id, query_text, None, top_k
            )
        return self._content.search(
            tenant_id, user_id, query_text, None, top_k, scope
        )

    def list(
        self,
        tenant_id: str,
        user_id: str,
        limit: int,
        scope: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if scope is None:
            return self._content.list(tenant_id, user_id, limit)
        return self._content.list(tenant_id, user_id, limit, scope)

    def update(
        self,
        tenant_id: str,
        user_id: str,
        memory_id: str,
        *,
        content: str | None = None,
        kind: str | None = None,
        expires_at: Any = _UNSET,
    ) -> dict[str, Any] | None:
        row = self._content.update(
            tenant_id,
            user_id,
            memory_id,
            content=content,
            kind=kind,
            expires_at=expires_at,
        )
        if row is not None and kind and self._try_init():
            try:
                self._client.set_payload(
                    collection_name=self._collection,
                    payload={"kind": row["kind"]},
                    points=[self.point_id(memory_id)],
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("qdrant memory payload sync failed: %s", exc)
                if self._strict:
                    raise
        elif row is not None and kind and self._strict:
            raise RuntimeError("Qdrant is unavailable; memory update is incomplete")
        return row

    def delete(self, tenant_id: str, user_id: str, memory_id: str) -> bool:
        deleted = self._content.delete(tenant_id, user_id, memory_id)
        if deleted and self._try_init():
            try:
                self._client.delete(
                    collection_name=self._collection,
                    points_selector=[self.point_id(memory_id)],
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("qdrant memory delete failed: %s", exc)
                if self._strict:
                    raise
        elif deleted and self._strict:
            raise RuntimeError("Qdrant is unavailable; memory delete is incomplete")
        return deleted

    def backfill(self, batch_size: int = 500) -> int:
        """Copy legacy pgvector embeddings into Qdrant (one-time migration)."""
        if not self._try_init():
            raise RuntimeError("qdrant memory store is not ready")
        total = 0
        batch: list[dict[str, Any]] = []
        try:
            for row in self._content.iter_embeddings(batch_size):
                batch.append(row)
                if len(batch) >= batch_size:
                    total += self._upsert_points(batch)
                    batch = []
            if batch:
                total += self._upsert_points(batch)
        except Exception as exc:  # noqa: BLE001 - report progress, keep old data
            logger.warning("memory vector backfill stopped after %d rows: %s", total, exc)
        return total
