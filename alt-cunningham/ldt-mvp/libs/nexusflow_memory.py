"""NexusFlow-backed long-term memory with local domain-state delegation."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from libs.memory import (
    DEFAULT_ENV,
    DEFAULT_PERSONA,
    DEFAULT_TEAM,
    DEFAULT_TOKEN_BUDGET,
    LOCAL_ACCOUNT,
    RecallItem,
    RecallResult,
    SensitiveFilter,
    WriteResult,
    _render,
)
from libs.nexusflow import NexusFlowClient, current_scope, request_scope


def _timestamp(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    if not value:
        return int(time.time() * 1000)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return int(time.time() * 1000)


class NexusFlowMemoryStore:
    """Memory adapter whose text/vector recall is owned by NexusFlow.

    Relationship values, persona configuration and local audit records remain
    in the digital-human database. Episodic/semantic text and vectors are never
    read from that database in fused mode.
    """

    def __init__(self, client: NexusFlowClient, local_store: Any, *, persona=None) -> None:
        self.client = client
        self.local = local_store
        self._lock = getattr(local_store, "_lock", None)
        self._filter = (
            getattr(local_store, "_sensitive", None)
            or getattr(local_store, "_filter", None)
            or SensitiveFilter.from_persona(persona)
        )
        self._path = f"nexusflow://{client.base_url}"

    def close(self) -> None:
        close = getattr(self.local, "close", None)
        if callable(close):
            close()

    def __enter__(self) -> "NexusFlowMemoryStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _audit(
        self,
        action: str,
        table: str | None,
        row_id: int | str | None,
        reason: str,
        actor: str,
        ts: int,
    ) -> None:
        audit = getattr(self.local, "_audit", None)
        if callable(audit):
            local_row_id: int | None
            try:
                local_row_id = int(row_id) if row_id is not None else None
            except (TypeError, ValueError):
                local_row_id = None
                reason = f"{reason}:remote_id={row_id}"
            audit(action, table, local_row_id, reason, actor, ts)

    def audit_event(self, action: str, reason: str, actor: str, ts: int | None = None) -> None:
        self._audit(action, None, None, reason, actor, int(ts or time.time() * 1000))

    def _scope_context(
        self,
        *,
        account_id: str | None = None,
        persona_id: str | None = None,
        team_id: str | None = None,
        profile: str | None = None,
        shareable: bool | None = None,
    ):
        base = current_scope(self.client.config)
        resolved_account = (
            base.account_id
            if account_id in (None, "", LOCAL_ACCOUNT) and base.account_id
            else account_id
        )
        resolved_persona = (
            base.persona_id
            if persona_id in (None, "", DEFAULT_PERSONA) and base.persona_id
            else persona_id
        )
        resolved_team = (
            base.team_id
            if team_id in (None, "", DEFAULT_TEAM) and base.team_id
            else team_id
        )
        return request_scope(
            account_id=str(resolved_account or LOCAL_ACCOUNT),
            persona_id=str(resolved_persona or DEFAULT_PERSONA),
            team_id=str(resolved_team or DEFAULT_TEAM),
            profile=str(profile or base.profile),
            shareable=base.shareable if shareable is None else bool(shareable),
        )

    def write_episode(
        self,
        *,
        session_id: str,
        profile: str = "private",
        user_text: str = "",
        reply_text: str = "",
        emotion: str | None = None,
        salience: float = 0.5,
        shareable: bool = False,
        ts: int | None = None,
        account_id: str = LOCAL_ACCOUNT,
        persona_id: str = DEFAULT_PERSONA,
        team_id: str = DEFAULT_TEAM,
        env: str = DEFAULT_ENV,
        **_: Any,
    ) -> WriteResult:
        combined = f"{user_text} {reply_text}".strip()
        if not combined:
            return WriteResult("rejected", "empty")
        hit = self._filter.check(combined)
        if hit.blocked:
            self._audit("reject", "episodic", None, f"sensitive_blocked:{hit.kind}",
                        "filter", int(ts or time.time() * 1000))
            return WriteResult("rejected", f"sensitive_blocked:{hit.kind}", None,
                               tuple(hit.soft))
        with self._scope_context(
            account_id=account_id,
            persona_id=persona_id,
            team_id=team_id,
            profile=profile,
            shareable=shareable,
        ):
            data = self.client.memory_extract([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": reply_text},
            ])
        memories = data.get("memories") if isinstance(data, dict) else []
        row_id = str(memories[0].get("id") or "") if memories else None
        self._audit("write", "episodic", row_id, "nexusflow_extract", "dialogue",
                    int(ts or time.time() * 1000))
        return WriteResult("written", "", row_id, tuple(hit.soft))

    def add_fact(
        self,
        subject: str,
        predicate: str,
        obj: str,
        *,
        confidence: float = 0.6,
        evidence: str = "",
        shareable: bool = False,
        ts: int | None = None,
        actor: str = "dialogue",
        account_id: str = LOCAL_ACCOUNT,
        persona_id: str = DEFAULT_PERSONA,
        team_id: str = DEFAULT_TEAM,
        env: str = DEFAULT_ENV,
        **_: Any,
    ) -> WriteResult:
        text = f"{subject} {predicate} {obj}".strip()
        if not (subject and predicate and obj):
            return WriteResult("rejected", "incomplete_spo")
        hit = self._filter.check(text + " " + evidence)
        if hit.blocked:
            self._audit("reject", "semantic", None, f"sensitive_blocked:{hit.kind}",
                        actor, int(ts or time.time() * 1000))
            return WriteResult("rejected", f"sensitive_blocked:{hit.kind}", None,
                               tuple(hit.soft))
        with self._scope_context(
            account_id=account_id,
            persona_id=persona_id,
            team_id=team_id,
            shareable=shareable,
        ):
            data = self.client.memory_extract([
                {
                    "role": "user",
                    "content": f"请记住这条事实：{text}",
                }
            ])
        memories = data.get("memories") if isinstance(data, dict) else []
        row_id = str(memories[0].get("id") or "") if memories else None
        self._audit("write", "semantic", row_id, "nexusflow_extract", actor,
                    int(ts or time.time() * 1000))
        return WriteResult("written", "", row_id, tuple(hit.soft))

    def recall(
        self,
        query: str,
        *,
        profile: str = "private",
        now: int | None = None,
        top_k: int = 5,
        token_budget: int = DEFAULT_TOKEN_BUDGET,
        recent_days: int = 3,
        persona_id: str | None = None,
        team_id: str | None = None,
        env: str | None = None,
    ) -> RecallResult:
        started = time.perf_counter()
        with self._scope_context(
            persona_id=persona_id,
            team_id=team_id,
            profile=profile,
        ):
            memories = self.client.memory_search(query, top_k=top_k)
        items: list[RecallItem] = []
        for row in memories:
            kind = "semantic" if row.get("kind") == "fact" else "episodic"
            score = float(row.get("score") or 0.0)
            items.append(
                RecallItem(
                    kind=kind,
                    row_id=str(row.get("id") or ""),
                    ts=_timestamp(row.get("updated_at") or row.get("created_at")),
                    text=str(row.get("content") or ""),
                    score=score,
                    salience=max(0.0, min(1.0, score or float(row.get("kind") == "profile"))),
                    confidence=max(0.0, min(1.0, score or 0.5)),
                    reasons=("NexusFlow 语义检索",),
                )
            )
        episodes = tuple(item for item in items if item.kind == "episodic")
        facts = tuple(item for item in items if item.kind == "semantic")
        rel = {} if profile == "public" else dict(
            self.local.relational(persona_id=persona_id)
        )
        text, truncated = _render(episodes, facts, rel, token_budget)
        return RecallResult(
            episodes=episodes,
            facts=facts,
            relational=rel,
            text=text,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            truncated=truncated,
        )

    def list_memories(
        self,
        *,
        kind: str = "all",
        limit: int = 50,
        account_id: str | None = None,
        persona_id: str | None = None,
        team_id: str | None = None,
        **_: Any,
    ) -> list[dict[str, Any]]:
        with self._scope_context(
            account_id=account_id,
            persona_id=persona_id,
            team_id=team_id,
        ):
            rows = self.client.memory_list(limit=limit)
        out: list[dict[str, Any]] = []
        for row in rows:
            mapped_kind = "semantic" if row.get("kind") == "fact" else "episodic"
            if kind not in ("all", mapped_kind):
                continue
            out.append({
                "kind": mapped_kind,
                "id": str(row.get("id") or ""),
                "ts": _timestamp(row.get("updated_at") or row.get("created_at")),
                "profile": str(row.get("profile") or ""),
                "text": str(row.get("content") or ""),
                "emotion": "",
                "salience": float(row.get("score") or 0.0),
                "confidence": float(row.get("score") or 0.0),
                "shareable": bool(row.get("shareable")),
                "archived": False,
                "account_id": str(row.get("account_id") or ""),
                "persona_id": str(row.get("persona_id") or "_default"),
                "team_id": str(row.get("team_id") or "_default"),
                "env": DEFAULT_ENV,
            })
        return out[: max(1, int(limit))]

    def delete(
        self,
        table: str,
        row_id: int | str,
        *,
        actor: str = "user",
        ts: int | None = None,
    ) -> bool:
        if table not in ("episodic", "semantic"):
            raise ValueError(f"不可删除的表: {table!r}")
        gone = self.client.memory_delete(str(row_id))
        if gone:
            self._audit("delete", table, str(row_id), "user_request", actor,
                        int(ts or time.time() * 1000))
        return gone

    def stats(self) -> dict[str, Any]:
        rows = self.client.memory_list(limit=100)
        episodic = sum(1 for row in rows if row.get("kind") != "fact")
        semantic = sum(1 for row in rows if row.get("kind") == "fact")
        by_account = {"episodic": {}, "semantic": {}}
        by_persona = {"episodic": {}, "semantic": {}}
        by_team = {"episodic": {}, "semantic": {}}
        for row in rows:
            kind = "semantic" if row.get("kind") == "fact" else "episodic"
            for bucket, key in (
                (by_account, "account_id"),
                (by_persona, "persona_id"),
                (by_team, "team_id"),
            ):
                value = str(row.get(key) or "")
                bucket[kind][value] = bucket[kind].get(value, 0) + 1
        return {
            "episodic": episodic,
            "archived": 0,
            "semantic": semantic,
            "rejected_writes": 0,
            "path": self._path,
            "never_remember": list(self._filter.extra_keywords),
            "by_account": by_account,
            "by_persona": by_persona,
            "by_team": by_team,
            "by_env": {"episodic": {DEFAULT_ENV: episodic},
                       "semantic": {DEFAULT_ENV: semantic}},
            "provider": "nexusflow",
        }

    def relational(self, persona_id: str | None = None) -> dict[str, Any]:
        return self.local.relational(persona_id=persona_id)

    def set_relational(self, **kwargs: Any) -> None:
        self.local.set_relational(**kwargs)

    def set_self_narrative(self, text: str, ts: int | None = None,
                           persona_id: str | None = None) -> WriteResult:
        return self.local.set_self_narrative(text, ts=ts, persona_id=persona_id)

    def episodes_since(
        self,
        now: int | None = None,
        *,
        hours: int = 24,
        limit: int = 50,
        persona_id: str | None = None,
    ) -> list[dict[str, Any]]:
        cutoff = int(now or time.time() * 1000) - int(hours) * 3_600_000
        rows = self.list_memories(kind="episodic", limit=100, persona_id=persona_id)
        return [row for row in reversed(rows) if row["ts"] >= cutoff][-max(1, limit):]

    def _recent_episodes(
        self,
        now: int,
        days: int,
        public: bool,
        limit: int,
        persona_id: str | None = None,
        team_id: str | None = None,
        env: str | None = None,
    ) -> list[RecallItem]:
        rows = self.episodes_since(
            now=now, hours=days * 24, limit=limit, persona_id=persona_id
        )
        return [
            RecallItem(
                "episodic", str(row["id"]), int(row["ts"]), str(row["text"]),
                0.0, float(row.get("salience") or 0.0), reasons=("NexusFlow 近期记忆",)
            )
            for row in rows
            if public is False or row.get("shareable")
        ]

    def get_memory(self, kind: str, row_id: int | str) -> dict[str, Any] | None:
        for row in self.list_memories(kind=kind, limit=100):
            if str(row.get("id")) == str(row_id):
                return row
        return None

    def export_all(self) -> dict[str, Any]:
        rows = self.client.memory_list(limit=100)
        return {
            "episodic": [
                {
                    "ts": _timestamp(row.get("updated_at") or row.get("created_at")),
                    "session_id": "nexusflow",
                    "profile": row.get("profile") or "private",
                    "summary": row.get("content") or "",
                    "detail": "",
                    "emotion": "",
                    "salience": float(row.get("score") or 0.0),
                    "shareable": bool(row.get("shareable")),
                    "sensitive": False,
                    "archived": False,
                    "account_id": row.get("account_id") or "",
                    "persona_id": row.get("persona_id") or "_default",
                    "team_id": row.get("team_id") or "_default",
                    "env": DEFAULT_ENV,
                }
                for row in rows
                if row.get("kind") != "fact"
            ],
            "semantic": [
                {
                    "subject": "",
                    "predicate": "nexusflow_memory",
                    "object": row.get("content") or "",
                    "confidence": float(row.get("score") or 0.0),
                    "first_seen": _timestamp(row.get("created_at")),
                    "last_seen": _timestamp(row.get("updated_at")),
                    "evidence": "",
                    "shareable": bool(row.get("shareable")),
                    "account_id": row.get("account_id") or "",
                    "persona_id": row.get("persona_id") or "_default",
                    "team_id": row.get("team_id") or "_default",
                    "env": DEFAULT_ENV,
                }
                for row in rows
                if row.get("kind") == "fact"
            ],
            "relational": self.local.export_all().get("relational", {}),
            "provider": "nexusflow",
        }

    def restore_all(self, data: dict[str, Any]) -> dict[str, int]:
        # NexusFlow owns remote text/vector memory restore and retention. The
        # local database only replays persona-scoped relationship state, without
        # truncating its legacy text tables or creating a competing text store.
        relational = data.get("relational")
        restored = 0
        if isinstance(relational, dict):
            if "intimacy" in relational:
                relational = {"_default": relational}       # legacy flat snapshot
            for persona_id, state in relational.items():
                if not isinstance(state, dict):
                    continue
                self.local.set_relational(
                    intimacy=float(state.get("intimacy") or 0.1),
                    trust=float(state.get("trust") or 0.5),
                    open_questions=list(state.get("open_questions") or []),
                    persona_id=str(persona_id),
                )
                narrative = str(state.get("self_narrative") or "")
                if narrative:
                    self.local.set_self_narrative(
                        narrative, persona_id=str(persona_id))
                restored += 1
        return {"episodic": 0, "semantic": 0, "relational": restored}

    def archive_today_to_yesterday(self, now: int | None = None) -> dict[str, int]:
        return {"episodic": 0, "semantic": 0, "provider_managed": 1}

    def apply_decay(self, now: int | None = None, factor: float = 0.998) -> int:
        return 0

    def expire_sensitive(self, now: int | None = None, days: int | None = None) -> int:
        return 0

    def enforce_capacity(self, cap: int | None = None) -> int:
        return 0

    def audit_log(self, limit: int = 50, since: int | None = None) -> list[dict[str, Any]]:
        audit = getattr(self.local, "audit_log", None)
        return audit(limit=limit, since=since) if callable(audit) else []
