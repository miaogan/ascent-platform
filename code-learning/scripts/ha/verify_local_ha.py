#!/usr/bin/env python
"""Functional checks for the isolated local HA topology.

The script talks only to the documented edge URL. It creates short-lived users
and API keys, crosses replicas via normal DNS load balancing, and removes its
test data where the public API allows it.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import time
import uuid
from collections import Counter
from typing import Any

import httpx


class Verifier:
    def __init__(self, base_url: str, admin_password: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_password = admin_password
        self.checks: list[dict[str, Any]] = []
        self.client = httpx.Client(base_url=self.base_url, timeout=60.0)

    def record(
        self,
        name: str,
        response: httpx.Response,
        *,
        expected: set[int] | None = None,
        detail: str = "",
    ) -> bool:
        wanted = expected or {200}
        ok = response.status_code in wanted
        self.checks.append(
            {
                "name": name,
                "ok": ok,
                "status": response.status_code,
                "replica": response.headers.get("x-replica-id", ""),
                "detail": detail,
            }
        )
        return ok

    def admin_login(self) -> dict[str, Any]:
        response = self.client.post(
            "/v1/auth/login",
            json={
                "tenant_id": "code_learning",
                "username": "admin",
                "password": self.admin_password,
            },
        )
        self.record("identity.admin_login", response)
        response.raise_for_status()
        return response.json()

    def run(self) -> dict[str, Any]:
        health = self.client.get("/health")
        self.record("edge.health", health)

        admin = self.admin_login()
        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}

        # Verify the code_learning cookie path and /api/me against both backend
        # replicas. This is also the browser login path.
        code_login = self.client.post(
            "/api/auth/login",
            json={"email": "admin", "password": self.admin_password},
        )
        self.record("code_learning.login", code_login)
        rag_query = self._seed_rag_document(admin)
        seeded_search = self.client.post(
            "/api/rag/search",
            json={"query": rag_query, "mode": "hybrid", "limit": 5},
        )
        self.record("rag.seeded_search", seeded_search)
        self.checks.append(
            {
                "name": "rag.search_has_nexusflow_hits",
                "ok": seeded_search.is_success
                and isinstance(seeded_search.json().get("items"), list)
                and bool(seeded_search.json().get("items")),
            }
        )
        business_replicas: Counter[str] = Counter()
        business_statuses: Counter[int] = Counter()
        for _ in range(24):
            response = self.client.get("/api/me")
            business_statuses[response.status_code] += 1
            business_replicas[response.headers.get("x-replica-id", "")] += 1
        self.checks.append(
            {
                "name": "business.me.cross_replica",
                "ok": business_statuses == {200: 24}
                and len({key for key in business_replicas if key}) >= 2,
                "status": dict(business_statuses),
                "replicas": dict(business_replicas),
            }
        )

        gateway_replicas: Counter[str] = Counter()
        gateway_statuses: Counter[int] = Counter()
        for _ in range(16):
            response = self.client.get("/v1/me", headers=admin_headers)
            gateway_statuses[response.status_code] += 1
            gateway_replicas[response.headers.get("x-replica-id", "")] += 1
        self.checks.append(
            {
                "name": "gateway.me.cross_replica",
                "ok": gateway_statuses == {200: 16}
                and len({key for key in gateway_replicas if key}) >= 2,
                "status": dict(gateway_statuses),
                "replicas": dict(gateway_replicas),
            }
        )

        rag = self.client.post(
            "/api/rag/search",
            json={"query": "Redis 缓存故障降级", "mode": "hybrid", "limit": 5},
        )
        self.record("rag.search", rag)
        if self._rag_task_id:
            removed = self.client.delete(
                f"/v1/tasks/{self._rag_task_id}?kb_id=kb_sys_tutorials",
                headers={"Authorization": f"Bearer {admin['access_token']}"},
            )
            self.record("rag.seed_cleanup", removed)
        local_index = self.client.post("/api/rag/rebuild")
        self.record(
            "rag.local_index_disabled",
            local_index,
            expected={503},
            detail=str(local_index.json().get("error", {}).get("code", "")),
        )
        memories = self.client.get("/api/taifu/memories")
        self.record("memory.list_via_nexusflow", memories)

        sandbox = self.client.post(
            "/api/sandbox/execute",
            json={"runtime": "python", "code": "print(6 * 7)\n", "timeout_s": 10},
        )
        self.record("sandbox.execute", sandbox)

        workflow = self.client.post(
            "/v1/workflows/run",
            headers=admin_headers,
            json={
                "dag": {
                    "name": "local-ha-smoke",
                    "nodes": [{"id": "start", "type": "noop"}],
                    "edges": [],
                }
            },
        )
        self.record("workflow.noop", workflow)

        upload = self.client.post(
            "/api/resumes",
            files={
                "file": (
                    "local-ha-smoke.txt",
                    "本地多副本验证简历\n技能：Python、Redis、PostgreSQL\n".encode(),
                    "text/plain",
                )
            },
        )
        self.record("resume.upload_parse", upload)
        resume_id = str(upload.json().get("resume_id") or "") if upload.is_success else ""
        if resume_id:
            detail = self.client.get(f"/api/resumes/{resume_id}")
            self.record("resume.read_after_upload", detail)
            removed = self.client.delete(f"/api/resumes/{resume_id}")
            self.record("resume.cleanup", removed, expected={204})

        # A deliberately tiny API-key bucket must remain tiny even though the
        # edge spreads reservations across two Gateway replicas.
        key_resp = self.client.post(
            "/v1/api-keys",
            headers=admin_headers,
            json={
                "name": f"ha-verify-{uuid.uuid4().hex[:8]}",
                "rate_limit_rpm": 6,
                "scopes": ["search:use"],
                "allowed_kb_ids": [],
                "expires_in_days": 1,
            },
        )
        self.record("api_key.create", key_resp, expected={201})
        key_body = key_resp.json() if key_resp.is_success else {}
        plain_key = str(key_body.get("key") or "")
        key_id = str((key_body.get("api_key") or {}).get("id") or "")
        if plain_key:
            api_headers = {"Authorization": f"Bearer {plain_key}"}
            statuses: list[int] = []
            seen_gateways: set[str] = set()
            for _ in range(8):
                response = self.client.get("/v1/me", headers=api_headers)
                statuses.append(response.status_code)
                replica = response.headers.get("x-replica-id", "")
                if replica:
                    seen_gateways.add(replica)
            self.checks.append(
                {
                    "name": "rate_limit.api_key_shared",
                    "ok": statuses.count(200) <= 1
                    and statuses.count(429) >= 6
                    and len(seen_gateways) >= 2,
                    "statuses": statuses,
                    "replicas": sorted(seen_gateways),
                }
            )
        if key_id:
            revoked = self.client.delete(f"/v1/api-keys/{key_id}", headers=admin_headers)
            self.record("api_key.cleanup", revoked, expected={200})

        self._identity_cross_replica(admin)
        self._memory_roundtrip(admin)
        self._webhook_roundtrip(admin)
        self._edge_console()
        return {
            "ok": all(item["ok"] for item in self.checks),
            "base_url": self.base_url,
            "checks": self.checks,
        }

    _rag_task_id = ""

    def _seed_rag_document(self, admin: dict[str, Any]) -> str:
        marker = f"ascent-rag-hit-{uuid.uuid4().hex[:12]}"
        content = (
            "# Ascent RAG marker\n\n"
            f"{marker} 表示融合学习平台通过 NexusFlow、LlamaIndex 和 Qdrant "
            "提供统一检索能力。"
        ).encode()
        uploaded = self.client.post(
            "/v1/files",
            headers={"Authorization": f"Bearer {admin['access_token']}"},
            data={
                "kb_id": "kb_sys_tutorials",
                "source_type": "tutorial",
                "chapter_id": "ha-rag",
                "section_id": marker,
                "title": "Ascent RAG marker",
            },
            files={"file": ("ha-rag-marker.md", content, "text/markdown")},
        )
        self.record("rag.seed_upload", uploaded, expected={202})
        if not uploaded.is_success:
            return marker
        task_id = str(uploaded.json().get("task_id") or "")
        self._rag_task_id = task_id
        if not task_id:
            return marker
        deadline = time.perf_counter() + 90
        final_status = ""
        while time.perf_counter() < deadline:
            task = self.client.get(
                f"/v1/tasks/{task_id}?kb_id=kb_sys_tutorials",
                headers={"Authorization": f"Bearer {admin['access_token']}"},
            )
            final_status = str(task.json().get("status") or "") if task.is_success else ""
            if final_status.upper() in {"INDEXED", "COMPLETED", "FAILED"}:
                break
            time.sleep(1)
        self.checks.append(
            {
                "name": "rag.seed_indexed",
                "ok": final_status.upper() in {"INDEXED", "COMPLETED"},
                "status": final_status,
            }
        )
        return marker

    def _identity_cross_replica(self, admin: dict[str, Any]) -> None:
        suffix = uuid.uuid4().hex[:8]
        username = f"ha-{suffix}"
        password = f"Ha-{suffix}-Pass9!"
        new_password = f"Ha-{suffix}-New9!"
        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
        created = self.client.post(
            "/v1/users",
            headers=admin_headers,
            json={
                "username": username,
                "password": password,
                "roles": ["student"],
            },
        )
        self.record("identity.user_create", created)
        user_id = ""
        if created.is_success:
            user_id = str((created.json().get("user") or {}).get("id") or "")

        first = self.client.post(
            "/v1/auth/login",
            json={
                "tenant_id": "code_learning",
                "username": username,
                "password": password,
            },
        )
        self.record("identity.temp_user_login", first)
        first_body = first.json() if first.is_success else {}
        first_token = str(first_body.get("access_token") or "")
        if first_token:
            across = Counter()
            for _ in range(8):
                response = self.client.get(
                    "/v1/me",
                    headers={"Authorization": f"Bearer {first_token}"},
                )
                across[response.headers.get("x-replica-id", "")] += 1
            self.checks.append(
                {
                    "name": "identity.token_across_gateways",
                    "ok": len({key for key in across if key}) >= 2,
                    "replicas": dict(across),
                }
            )

            logout = self.client.post(
                "/v1/auth/logout",
                headers={"Authorization": f"Bearer {first_token}"},
                json={},
            )
            self.record("identity.logout", logout, expected={200})
            stale = [
                self.client.get(
                    "/v1/me", headers={"Authorization": f"Bearer {first_token}"}
                ).status_code
                for _ in range(2)
            ]
            self.checks.append(
                {
                    "name": "identity.logout_immediate_cross_replica",
                    "ok": stale == [401, 401],
                    "statuses": stale,
                }
            )

        second = self.client.post(
            "/v1/auth/login",
            json={
                "tenant_id": "code_learning",
                "username": username,
                "password": password,
            },
        )
        self.record("identity.login_before_password_change", second)
        second_body = second.json() if second.is_success else {}
        old_access = str(second_body.get("access_token") or "")
        old_refresh = str(second_body.get("refresh_token") or "")
        if old_access:
            changed = self.client.post(
                "/v1/auth/change-password",
                headers={"Authorization": f"Bearer {old_access}"},
                json={"old_password": password, "new_password": new_password},
            )
            self.record("identity.change_password", changed, expected={204})
            stale_access = self.client.get(
                "/v1/me", headers={"Authorization": f"Bearer {old_access}"}
            )
            self.record(
                "identity.password_invalidates_access",
                stale_access,
                expected={401},
            )
            stale_refresh = self.client.post(
                "/v1/auth/refresh", json={"refresh_token": old_refresh}
            )
            self.record(
                "identity.password_invalidates_refresh",
                stale_refresh,
                expected={401},
            )

        relogin = self.client.post(
            "/v1/auth/login",
            json={
                "tenant_id": "code_learning",
                "username": username,
                "password": new_password,
            },
        )
        self.record("identity.login_after_password_change", relogin)

        if user_id:
            deleted = self.client.delete(
                f"/v1/users/{user_id}", headers=admin_headers
            )
            self.record("identity.user_cleanup", deleted)

    def _memory_roundtrip(self, admin: dict[str, Any]) -> None:
        headers = {"Authorization": f"Bearer {admin['access_token']}"}
        marker = f"ha-memory-{uuid.uuid4().hex[:10]}"
        extracted = self.client.post(
            "/v1/memories/extract",
            headers=headers,
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": f"请记住 {marker} 是我偏好的学习主题",
                    }
                ]
            },
        )
        self.record("memory.extract_via_nexusflow", extracted)
        memory_ids = [
            str(item.get("id") or "")
            for item in (
                extracted.json().get("memories", []) if extracted.is_success else []
            )
            if item.get("id")
        ]
        listed = self.client.get("/api/taifu/memories")
        self.record("memory.list_after_extract", listed)
        if listed.is_success:
            visible = {
                str(item.get("id") or "")
                for item in listed.json().get("items", [])
                if item.get("id")
            }
            self.checks.append(
                {
                    "name": "memory.content_visible_to_owner",
                    "ok": any(memory_id in visible for memory_id in memory_ids),
                }
            )
        for memory_id in memory_ids:
            removed = self.client.delete(f"/v1/memories/{memory_id}", headers=headers)
            self.record("memory.cleanup", removed)

    def _edge_console(self) -> None:
        console = self.client.get("/admin/engine/")
        self.record("edge.embedded_console", console)

    def _webhook_roundtrip(self, admin: dict[str, Any]) -> None:
        secret = os.environ.get("NEXUSFLOW_WEBHOOK_SECRET", "").strip()
        events_token = os.environ.get("WEBHOOK_EVENTS_TOKEN", "").strip()
        if not secret or not events_token:
            self.checks.append(
                {
                    "name": "webhook.task_completed",
                    "ok": False,
                    "detail": "NEXUSFLOW_WEBHOOK_SECRET or WEBHOOK_EVENTS_TOKEN is empty",
                }
            )
            return
        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
        created = self.client.post(
            "/v1/webhooks",
            headers=admin_headers,
            json={
                "name": f"ha-webhook-{uuid.uuid4().hex[:8]}",
                "target_url": "http://backend:8000/api/webhooks/nexusflow/task-completed",
                "events": ["task.completed"],
                "secret": secret,
                "is_active": True,
            },
        )
        self.record("webhook.subscription_create", created, expected={201})
        if not created.is_success:
            return
        subscription_id = str((created.json().get("webhook") or {}).get("id") or "")
        task_id = f"ha-webhook-{uuid.uuid4().hex}"
        event = {
            "id": str(uuid.uuid4()),
            "type": "task.completed",
            "tenant_id": "code_learning",
            "payload": {
                "task_id": task_id,
                "status": "succeeded",
                "file_name": "ha-webhook.txt",
                "kb_id": "default",
            },
        }
        delivered = 0
        for _ in range(2):
            response = self.client.post(
                "/v1/internal/events",
                headers={"X-Webhook-Token": events_token},
                json=event,
            )
            if self.record("webhook.event_ingest", response, expected={202}):
                delivered += 1
        deadline = time.perf_counter() + 15
        successful_deliveries = 0
        while time.perf_counter() < deadline:
            time.sleep(0.5)
            rows = self.client.get(
                f"/v1/webhooks/{subscription_id}/deliveries",
                headers=admin_headers,
            )
            if rows.is_success:
                items = rows.json().get("deliveries") or []
                successful_deliveries = sum(
                    1 for item in items if str(item.get("status")) == "SUCCESS"
                )
                if successful_deliveries >= 2:
                    break
        self.checks.append(
            {
                "name": "webhook.delivery_success",
                "ok": successful_deliveries >= 2,
                "successful_deliveries": successful_deliveries,
            }
        )
        count = self._db_event_count(task_id)
        self.checks.append(
            {
                "name": "webhook.duplicate_idempotent",
                "ok": delivered == 2 and count == 1,
                "delivered": delivered,
                "stored_rows": count,
            }
        )
        self._docker_sql(
            "DELETE FROM nf_task_events WHERE task_id = '"
            + task_id.replace("'", "''")
            + "'"
        )
        if subscription_id:
            removed = self.client.delete(
                f"/v1/webhooks/{subscription_id}", headers=admin_headers
            )
            self.record("webhook.subscription_cleanup", removed, expected={200})

    def _db_event_count(self, task_id: str) -> int:
        output = self._docker_sql(
            "SELECT count(*) FROM nf_task_events WHERE task_id = '"
            + task_id.replace("'", "''")
            + "'"
        )
        try:
            return int(output.strip())
        except ValueError:
            return -1

    @staticmethod
    def _docker_sql(sql: str) -> str:
        result = subprocess.run(
            [
                "docker",
                "exec",
                "epic-blend-ha-postgres-1",
                "psql",
                "-U",
                "nexusflow",
                "-d",
                "sc_app",
                "-Atc",
                sql,
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        return result.stdout if result.returncode == 0 else ""


async def _concurrent_tenant_limit(
    base_url: str, access_token: str, requests: int = 140
) -> dict[str, Any]:
    limits = asyncio.Semaphore(70)
    headers = {"Authorization": f"Bearer {access_token}"}

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        async def one() -> tuple[int, str]:
            async with limits:
                response = await client.get("/v1/me", headers=headers)
                return response.status_code, response.headers.get("x-replica-id", "")

        results = await asyncio.gather(*(one() for _ in range(requests)))
    statuses = Counter(status for status, _ in results)
    replicas = Counter(replica for _, replica in results if replica)
    return {
        "ok": statuses.get(429, 0) > 0 and len(replicas) >= 2,
        "statuses": dict(statuses),
        "replicas": dict(replicas),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18080")
    parser.add_argument("--password-env", default="SEED_ADMIN_PASSWORD")
    parser.add_argument("--skip-tenant-limit", action="store_true")
    args = parser.parse_args()

    password = os.environ.get(args.password_env, "")
    if not password:
        parser.error(f"{args.password_env} is empty")

    started = time.perf_counter()
    verifier = Verifier(args.url, password)
    try:
        report = verifier.run()
        admin = verifier.admin_login()
        if not args.skip_tenant_limit:
            report["checks"].append(
                {
                    "name": "rate_limit.tenant_shared",
                    **asyncio.run(
                        _concurrent_tenant_limit(
                            verifier.base_url, str(admin["access_token"])
                        )
                    ),
                }
            )
    finally:
        verifier.client.close()
    report["ok"] = all(item["ok"] for item in report["checks"])
    report["elapsed_s"] = round(time.perf_counter() - started, 2)
    import json

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
