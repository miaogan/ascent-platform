from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

from psycopg import Error as PsycopgError
from psycopg_pool import PoolTimeout as PsycopgPoolTimeout

from nexusflow_agents.core.metrics import DB_ERRORS, DB_READY, DB_RECONNECTS

logger = logging.getLogger(__name__)

MIGRATION_LOCK_ID = 731_000
MIGRATIONS_PACKAGE = "nexusflow_agents.migrations"


class DatabaseError(RuntimeError):
    """Sanitized database failure safe to surface through logs and health."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class DatabaseConfigurationError(DatabaseError):
    pass


class DatabaseUnavailable(DatabaseError):
    pass


class MigrationError(DatabaseError):
    pass


@dataclass(frozen=True)
class DatabaseStatus:
    ready: bool
    code: str = ""
    migrations: tuple[str, ...] = ()

    def snapshot(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ready": self.ready}
        if self.code:
            payload["error_code"] = self.code
        if self.migrations:
            payload["migrations"] = list(self.migrations)
        return payload


def safe_error_code(exc: BaseException, fallback: str = "database_error") -> str:
    """Return a bounded error code without copying driver messages or DSNs."""
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate:
        return f"sqlstate_{str(sqlstate)[:8]}"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, DatabaseError):
        return exc.code
    name = exc.__class__.__name__.lower()
    if "timeout" in name:
        return "timeout"
    if "operational" in name or "connection" in name:
        return "connection_error"
    return fallback


def _migration_files() -> list[tuple[str, str]]:
    root = resources.files(MIGRATIONS_PACKAGE)
    files: list[tuple[str, str]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if not entry.name.endswith(".sql") or not entry.is_file():
            continue
        files.append((entry.name, entry.read_text(encoding="utf-8")))
    if not files:
        raise MigrationError("migration_missing", "no Agent Hub migrations are packaged")
    return files


class Database:
    """One pooled connection target with concurrency-safe versioned migrations."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 10,
        connect_timeout_seconds: float = 5.0,
    ) -> None:
        if not dsn:
            raise DatabaseConfigurationError(
                "missing_dsn", "PostgreSQL is configured without a database URL"
            )
        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError as exc:  # pragma: no cover - packaging failure
            raise DatabaseConfigurationError(
                "driver_missing", "PostgreSQL driver dependencies are unavailable"
            ) from exc

        self._migration_lock = threading.Lock()
        self._migrated = False
        self._last_ready: bool | None = None
        self._migrations = _migration_files()
        self._connect_timeout = max(0.1, float(connect_timeout_seconds))
        self._pool = ConnectionPool(
            dsn,
            min_size=max(0, min_size),
            max_size=max(1, max_size),
            timeout=self._connect_timeout,
            kwargs={
                "row_factory": dict_row,
                "connect_timeout": max(1, int(self._connect_timeout)),
                "application_name": "nexusflow-agent-hub",
            },
            open=False,
        )
        try:
            self._pool.open(wait=True, timeout=self._connect_timeout)
            self.migrate()
        except DatabaseError:
            self._pool.close()
            raise
        except Exception as exc:
            self._pool.close()
            code = safe_error_code(exc, "connection_error")
            DB_ERRORS.labels(
                backend="database", operation="connect", code=code
            ).inc()
            raise DatabaseUnavailable(
                code, "Agent Hub database connection failed"
            ) from exc

    @contextmanager
    def connection(self) -> Iterator[Any]:
        try:
            with self._pool.connection(timeout=self._connect_timeout) as conn:
                yield conn
        except DatabaseError:
            raise
        except (PsycopgError, PsycopgPoolTimeout, TimeoutError) as exc:
            code = safe_error_code(exc)
            DB_ERRORS.labels(
                backend="database", operation="query", code=code
            ).inc()
            raise DatabaseUnavailable(
                code, "Agent Hub database operation failed"
            ) from exc

    def migrate(self) -> None:
        if self._migrated:
            return
        with self._migration_lock:
            if self._migrated:
                return
            try:
                with self._pool.connection(timeout=self._connect_timeout) as conn:
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,)
                    )
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS agent_hub_schema_migrations (
                            version    VARCHAR(128) PRIMARY KEY,
                            checksum   VARCHAR(64) NOT NULL,
                            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    )
                    rows = conn.execute(
                        "SELECT version, checksum FROM agent_hub_schema_migrations"
                    ).fetchall()
                    applied = {
                        str(row["version"]): str(row["checksum"]) for row in rows
                    }
                    for name, sql in self._migrations:
                        checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
                        existing = applied.get(name)
                        if existing is not None:
                            if existing != checksum:
                                raise MigrationError(
                                    "migration_checksum_mismatch",
                                    f"Agent Hub migration {name} was modified after apply",
                                )
                            continue
                        conn.execute(sql)
                        conn.execute(
                            """
                            INSERT INTO agent_hub_schema_migrations (version, checksum)
                            VALUES (%s, %s)
                            """,
                            (name, checksum),
                        )
                    self._migrated = True
            except DatabaseError:
                raise
            except Exception as exc:
                code = safe_error_code(exc, "migration_error")
                DB_ERRORS.labels(
                    backend="database", operation="migrate", code=code
                ).inc()
                raise MigrationError(
                    code, "Agent Hub database migration failed"
                ) from exc

    def status(self, *, backend: str = "database") -> DatabaseStatus:
        try:
            with self.connection() as conn:
                conn.execute("SELECT 1").fetchone()
                rows = conn.execute(
                    "SELECT version FROM agent_hub_schema_migrations ORDER BY version"
                ).fetchall()
            versions = tuple(str(row["version"]) for row in rows)
            expected = {name for name, _ in self._migrations}
            if not expected.issubset(set(versions)):
                raise MigrationError(
                    "migration_incomplete", "Agent Hub database schema is incomplete"
                )
            DB_READY.labels(backend=backend).set(1)
            self._log_transition(True, "", backend)
            return DatabaseStatus(True, migrations=versions)
        except Exception as exc:  # noqa: BLE001 - readiness must stay bounded
            code = safe_error_code(exc)
            DB_READY.labels(backend=backend).set(0)
            DB_ERRORS.labels(
                backend=backend, operation="ready", code=code
            ).inc()
            self._log_transition(False, code, backend)
            return DatabaseStatus(False, code=code)

    def _log_transition(self, ready: bool, code: str, backend: str) -> None:
        if self._last_ready is ready:
            return
        if ready:
            if self._last_ready is False:
                DB_RECONNECTS.labels(backend=backend).inc()
            logger.info("database backend ready backend=%s", backend)
        else:
            logger.warning(
                "database backend unavailable backend=%s code=%s", backend, code
            )
        self._last_ready = ready

    def close(self) -> None:
        self._pool.close()


@lru_cache(maxsize=8)
def get_database(
    dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
    connect_timeout_seconds: float = 5.0,
) -> Database:
    return Database(
        dsn,
        min_size=min_size,
        max_size=max_size,
        connect_timeout_seconds=connect_timeout_seconds,
    )
