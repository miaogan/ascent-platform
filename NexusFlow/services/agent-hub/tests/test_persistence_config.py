from __future__ import annotations

import pytest

from nexusflow_agents.core.config import HubSettings


def test_production_rejects_memory_persistence() -> None:
    with pytest.raises(ValueError, match="APP_ENV=prod requires PostgreSQL"):
        HubSettings(
            _env_file=None,
            app_env="prod",
            registry_driver="memory",
            registry_database_url="postgresql://example",
            approval_driver="postgres",
            audit_driver="postgres",
            mcp_session_driver="postgres",
            state_database_url="postgresql://example",
        )


def test_postgres_driver_requires_dsn() -> None:
    with pytest.raises(ValueError, match="REGISTRY_DATABASE_URL"):
        HubSettings(
            _env_file=None,
            registry_driver="postgres",
            registry_database_url="",
        )


def test_production_accepts_shared_postgres_backends() -> None:
    settings = HubSettings(
        _env_file=None,
        app_env="prod",
        registry_driver="postgres",
        registry_database_url="postgresql://example",
        approval_driver="postgres",
        audit_driver="postgres",
        mcp_session_driver="postgres",
        state_database_url="postgresql://example",
    )

    assert settings.registry_driver == "postgres"
    assert settings.database_pool_max_size >= settings.database_pool_min_size


def test_app_env_is_read_from_the_shared_environment_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    settings = HubSettings(
        _env_file=None,
        registry_driver="postgres",
        registry_database_url="postgresql://example",
        approval_driver="postgres",
        audit_driver="postgres",
        mcp_session_driver="postgres",
        state_database_url="postgresql://example",
    )

    assert settings.app_env == "prod"
