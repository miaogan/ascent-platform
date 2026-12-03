from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MemoryKind = Literal["profile", "preference", "fact"]
MemoryProfile = Literal["private", "public"]


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(default="", max_length=8000)


class MemoryScope(BaseModel):
    """Caller-visible isolation metadata enforced by the memory service.

    ``tenant_id`` and ``user_id`` stay outside this object because the gateway
    derives them from the authenticated principal. The fields here are domain
    scopes that must be validated and filtered before ranking.
    """

    account_id: str = Field(default="", max_length=128)
    persona_id: str = Field(default="_default", max_length=128)
    team_id: str = Field(default="_default", max_length=128)
    profile: MemoryProfile = "private"
    shareable: bool = False


class MemoryItem(BaseModel):
    id: str = ""
    content: str
    kind: MemoryKind = "fact"
    expires_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    account_id: str = ""
    persona_id: str = "_default"
    team_id: str = "_default"
    profile: MemoryProfile = "private"
    shareable: bool = False
    score: float = 0.0


class UpdateMemoryRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1, max_length=128)
    content: str | None = Field(default=None, max_length=8000)
    kind: MemoryKind | None = None
    expires_at: str | None = None
    clear_expiry: bool = False


class SearchRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1, max_length=8000)
    top_k: int | None = Field(default=None, ge=1, le=20)
    scope: MemoryScope = Field(default_factory=MemoryScope)


class SearchResponse(BaseModel):
    memories: list[MemoryItem] = Field(default_factory=list)
    source: Literal["semantic", "lexical", "empty"] = "empty"


class ExtractRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1, max_length=128)
    messages: list[HistoryMessage] = Field(default_factory=list)
    scope: MemoryScope = Field(default_factory=MemoryScope)


class ExtractResponse(BaseModel):
    created: int = 0
    merged: int = 0
    memories: list[MemoryItem] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str
    llm_enabled: bool
    embedding_enabled: bool
    store: str
    vector_index: str = "none"
