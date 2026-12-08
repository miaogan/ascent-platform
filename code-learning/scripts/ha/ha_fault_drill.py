#!/usr/bin/env python
"""Rolling replacement and Redis-outage drills for the local HA stack."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def wait_healthy(container: str, timeout_s: float = 60.0) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        result = docker(
            "inspect",
            "--format",
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
            container,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip() in {"healthy", "running"}:
            return True
        time.sleep(1)
    return False


def restore_container(container: str) -> bool:
    """Ask the owning Compose project to reconcile an explicitly killed task.

    Docker's restart policy restores a failed daemon child, but `docker kill`
    is an explicit operator action and Compose remains the desired-state
    controller. Running `up` for one service is the local equivalent of a pod
    controller creating a replacement after termination.
    """
    code_root = Path(__file__).resolve().parents[2]
    workspace = code_root.parent
    nexus_deploy = workspace / "nexus-flow" / "deploy"
    if container.startswith("epic-blend-ha-apps-"):
        service = container.removeprefix("epic-blend-ha-apps-").rsplit("-", 1)[0]
        command = [
            "compose",
            "-f",
            "docker-compose.yml",
            "-f",
            "docker-compose.fusion.yml",
            "-f",
            "docker-compose.ha.yml",
            "--project-name",
            "epic-blend-ha-apps",
            "--env-file",
            str(nexus_deploy / ".env"),
            "up",
            "-d",
            "--no-build",
            "--no-deps",
            service,
        ]
        cwd = code_root
    else:
        service = container.removeprefix("epic-blend-ha-").rsplit("-", 1)[0]
        command = [
            "compose",
            "-f",
            "docker-compose.yml",
            "-f",
            "docker-compose.ha.yml",
            "--project-name",
            "epic-blend-ha",
            "--env-file",
            ".env",
            "up",
            "-d",
            "--no-build",
            "--no-deps",
            service,
        ]
        cwd = nexus_deploy
    result = subprocess.run(
        ["docker", *command],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        return False
    return wait_healthy(container)


async def hit(
    client: httpx.AsyncClient,
    path: str,
    headers: dict[str, str] | None = None,
    *,
    method: str = "GET",
    json_body: dict[str, object] | None = None,
):
    started = time.perf_counter()
    try:
        response = await client.request(
            method, path, headers=headers, json=json_body, timeout=15.0
        )
        return {
            "status": response.status_code,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "replica": response.headers.get("x-replica-id", ""),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "status": 0,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "replica": "",
            "error": type(exc).__name__,
        }


async def load_for(
    client: httpx.AsyncClient,
    path: str,
    headers: dict[str, str] | None,
    seconds: float,
    concurrency: int = 2,
    method: str = "GET",
    json_body: dict[str, object] | None = None,
) -> list[dict[str, Any]]:
    deadline = time.perf_counter() + seconds
    results: list[dict[str, Any]] = []
    lock = asyncio.Lock()

    async def worker() -> None:
        while time.perf_counter() < deadline:
            item = await hit(
                client, path, headers, method=method, json_body=json_body
            )
            async with lock:
                results.append(item)
            # The business endpoint revalidates through the Gateway. Keep this
            # drill below the tenant token bucket so a deliberate replica kill
            # is not conflated with a self-induced 429/503 chain.
            await asyncio.sleep(0.2)

    await asyncio.gather(*(worker() for _ in range(concurrency)))
    return results


async def wait_for_status(
    client: httpx.AsyncClient,
    path: str,
    headers: dict[str, str] | None,
    expected: int,
    timeout_s: float = 75.0,
) -> dict[str, Any]:
    deadline = time.perf_counter() + timeout_s
    last = await hit(client, path, headers)
    while last["status"] != expected and time.perf_counter() < deadline:
        await asyncio.sleep(5)
        last = await hit(client, path, headers)
    return last


async def rolling(url: str, password: str, targets: list[str]) -> dict[str, Any]:
    drills: list[dict[str, Any]] = []
    async with httpx.AsyncClient(base_url=url) as client:
        login = await client.post(
            "/v1/auth/login",
            json={
                "tenant_id": "code_learning",
                "username": "admin",
                "password": password,
            },
        )
        if login.status_code != 200:
            return {"ok": False, "stage": "login", "status": login.status_code}
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        await client.post(
            "/api/auth/login", json={"email": "admin", "password": password}
        )
        ready = await wait_for_status(client, "/api/me", None, 200)
        if ready["status"] != 200:
            return {"ok": False, "stage": "business_ready", "last": ready}

        for target in targets:
            if "processing-worker" in target:
                path = "/health"
                method = "GET"
                body = None
            elif "query-service" in target:
                # Use the platform search route for a replica-resilience probe.
                # The learner RAG route intentionally fails closed when its
                # temporary evidence fixture has been cleaned, which would make
                # an empty-but-healthy Query Service look like a replica outage.
                path = "/v1/search"
                method = "POST"
                body = {
                    "query": "redis replica health probe",
                    "routes": [
                        {"type": "vector", "top_k": 5},
                        {"type": "bm25", "top_k": 5},
                    ],
                    "final_top_n": 5,
                }
            elif "backend" in target:
                path = "/api/me"
                method = "GET"
                body = None
            else:
                path = "/v1/me"
                method = "GET"
                body = None
            task = asyncio.create_task(
                load_for(
                    client,
                    path,
                    headers,
                    seconds=12,
                    method=method,
                    json_body=body,
                )
            )
            await asyncio.sleep(2)
            kill = docker("kill", target, check=False)
            recovered = restore_container(target)
            results = await task
            statuses = Counter(int(item["status"]) for item in results)
            drills.append(
                {
                    "target": target,
                    "kill_ok": kill.returncode == 0,
                    "recovered": recovered,
                    "requests": len(results),
                    "status_counts": dict(statuses),
                    "unhandled_5xx": sum(
                        count
                        for status, count in statuses.items()
                        if 500 <= status < 600
                    ),
                    "replicas": sorted(
                        {str(item["replica"]) for item in results if item["replica"]}
                    ),
                }
            )
    return {
        "ok": all(
            item["kill_ok"]
            and item["recovered"]
            and item["unhandled_5xx"] == 0
            and item["requests"] > 0
            and all(status in {200, 429} for status in item["status_counts"])
            for item in drills
        ),
        "drills": drills,
    }


async def redis_outage(url: str, password: str, container: str) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=url, timeout=10.0) as client:
        login = await client.post(
            "/v1/auth/login",
            json={
                "tenant_id": "code_learning",
                "username": "admin",
                "password": password,
            },
        )
        if login.status_code != 200:
            return {"ok": False, "stage": "login", "status": login.status_code}
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        await client.post(
            "/api/auth/login", json={"email": "admin", "password": password}
        )
        before_business = await wait_for_status(client, "/api/me", None, 200)
        before_gateway = await hit(client, "/v1/me", headers)
        paused = docker("pause", container, check=False)
        during_business: list[dict[str, Any]] = []
        during_gateway: list[dict[str, Any]] = []
        try:
            await asyncio.sleep(1)
            during_business = await asyncio.gather(
                *(hit(client, "/api/me") for _ in range(2))
            )
            during_gateway = await asyncio.gather(
                *(hit(client, "/v1/me", headers) for _ in range(2))
            )
        finally:
            unpaused = docker("unpause", container, check=False)
        await asyncio.sleep(2)
        after_business = await hit(client, "/api/me")
        after_gateway = await hit(client, "/v1/me", headers)
    during = [*during_business, *during_gateway]
    return {
        "ok": paused.returncode == 0
        and unpaused.returncode == 0
        and before_business["status"] == 200
        and before_gateway["status"] == 200
        and all(item["status"] == 503 for item in during)
        and after_business["status"] == 200
        and after_gateway["status"] == 200,
        "before": {"business": before_business, "gateway": before_gateway},
        "during": {"business": during_business, "gateway": during_gateway},
        "after": {"business": after_business, "gateway": after_gateway},
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18080")
    parser.add_argument("--password-env", default="SEED_ADMIN_PASSWORD")
    parser.add_argument("--action", choices=("rolling", "redis"), required=True)
    parser.add_argument(
        "--targets",
        nargs="+",
        default=[
            "epic-blend-ha-gateway-1",
            "epic-blend-ha-gateway-2",
            "epic-blend-ha-auth-service-1",
            "epic-blend-ha-auth-service-2",
            "epic-blend-ha-user-service-1",
            "epic-blend-ha-user-service-2",
            "epic-blend-ha-query-service-1",
            "epic-blend-ha-query-service-2",
            "epic-blend-ha-processing-worker-1",
            "epic-blend-ha-processing-worker-2",
            "epic-blend-ha-apps-backend-1",
            "epic-blend-ha-apps-backend-2",
        ],
    )
    args = parser.parse_args()
    password = os.environ.get(args.password_env, "")
    if not password:
        parser.error(f"{args.password_env} is empty")

    if args.action == "rolling":
        report = asyncio.run(rolling(args.url, password, args.targets))
    else:
        report = asyncio.run(
            redis_outage(args.url, password, "epic-blend-ha-redis-1")
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
