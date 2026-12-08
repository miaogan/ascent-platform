from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VALID_ROLES = {"all", "rag", "intent", "summary", "memory"}
VALID_MODES = {"local", "remote", "hybrid"}


class HubSettings(BaseSettings):
    """Settings for the star-topology scheduler around the local agents."""

    model_config = SettingsConfigDict(
        env_prefix="AGENT_HUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: Literal["dev", "test", "prod", "production"] = Field(
        default="dev",
        validation_alias=AliasChoices("APP_ENV", "AGENT_HUB_APP_ENV"),
    )
    role: Literal["all", "rag", "intent", "summary", "memory"] = "all"
    mode: Literal["local", "remote", "hybrid"] = "local"
    prefer: Literal["local", "remote"] = "local"
    port: int = 8001
    health_interval_seconds: float = 10.0
    health_timeout_seconds: float = 2.0
    registry_ttl_seconds: int = 30
    fail_threshold: int = 3
    max_attempts: int = 2
    dynamic_registration: bool = False
    admin_token: str = ""
    # Custom SubAgent registry: memory for dev, postgres for durable multi-replica.
    registry_driver: Literal["memory", "postgres"] = "memory"
    registry_database_url: str = ""
    # Every process shares one bounded pool per DSN. Connections are never
    # created per request; all enabled backends on the same DSN share the pool.
    database_pool_min_size: int = Field(default=1, ge=0)
    database_pool_max_size: int = Field(default=10, ge=1)
    database_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    registry_reconcile_seconds: float = Field(default=2.0, ge=0.1, le=60)
    # Durable HITL approvals and compliance audit trail. Postgres keeps
    # decisions shared across replicas; state_database_url is required for it.
    approval_driver: Literal["memory", "postgres"] = "memory"
    audit_driver: Literal["memory", "postgres"] = "memory"
    # Whole months older than this are dropped from partitioned audit_logs;
    # 0 keeps everything. Defaults to the 6-month compliance baseline.
    audit_retention_days: int = 180
    state_database_url: str = ""
    background_workers: int = 8
    # P0/P2–P5 capability switches. All default off for safe rollout.
    tools_enabled: bool = False
    reasoning_enabled: bool = False
    mcp_enabled: bool = False
    hitl_enabled: bool = False
    workflow_enabled: bool = False
    workflow_url: str = "http://127.0.0.1:8081"
    workflow_service_token: str = ""
    workflow_timeout_seconds: float = 15.0
    reasoning_max_turns: int = 6
    reasoning_timeout_seconds: float = 60.0
    reasoning_tool_budget: int = 12
    reasoning_token_budget: int = 20000
    # Per-tool timeout and progress heartbeat for the streaming loop.
    reasoning_tool_timeout_seconds: float = 30.0
    reasoning_tool_progress_seconds: float = 2.0
    mcp_servers: str = ""
    mcp_timeout_seconds: float = 10.0
    mcp_max_bytes: int = 1 << 20
    mcp_allow_sandbox: bool = False
    # Session metadata for streamable HTTP. postgres shares sessions and
    # subscriptions across replicas (uses state_database_url).
    mcp_session_driver: Literal["memory", "postgres"] = "memory"
    mcp_session_ttl_seconds: int = 86400

    @model_validator(mode="after")
    def validate_persistence_mode(self) -> HubSettings:
        registry_dsn = self.registry_database_url.strip()
        state_dsn = self.state_database_url.strip()
        if self.registry_driver == "postgres" and not registry_dsn:
            raise ValueError(
                "AGENT_HUB_REGISTRY_DATABASE_URL is required when "
                "AGENT_HUB_REGISTRY_DRIVER=postgres"
            )
        if (
            self.approval_driver == "postgres" or self.audit_driver == "postgres"
        ) and not state_dsn:
            raise ValueError(
                "AGENT_HUB_STATE_DATABASE_URL is required when approval or "
                "audit persistence uses postgres"
            )
        if self.mcp_session_driver == "postgres" and not state_dsn:
            raise ValueError(
                "AGENT_HUB_STATE_DATABASE_URL is required when "
                "AGENT_HUB_MCP_SESSION_DRIVER=postgres"
            )
        if self.app_env in {"prod", "production"}:
            memory_backends = [
                name
                for name, driver in {
                    "registry": self.registry_driver,
                    "approval": self.approval_driver,
                    "audit": self.audit_driver,
                    "mcp_session": self.mcp_session_driver,
                }.items()
                if driver != "postgres"
            ]
            if memory_backends:
                raise ValueError(
                    "APP_ENV=prod requires PostgreSQL for Agent Hub backends: "
                    + ", ".join(memory_backends)
                )
        if self.database_pool_min_size > self.database_pool_max_size:
            raise ValueError(
                "AGENT_HUB_DATABASE_POOL_MIN_SIZE cannot exceed "
                "AGENT_HUB_DATABASE_POOL_MAX_SIZE"
            )
        return self


@lru_cache
def get_hub_settings() -> HubSettings:
    return HubSettings()
