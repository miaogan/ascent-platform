#!/usr/bin/env python
"""Same-path capacity probe for 1-replica and 2-replica local HA runs."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from collections import Counter
from dataclasses import dataclass

import httpx


@dataclass
class Sample:
    status: int
    latency_ms: float
    replica: str
    error: str = ""


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[max(0, min(len(ordered) - 1, int(len(ordered) * q) - 1))], 2)


def summarize(name: str, samples: list[Sample], elapsed_s: float) -> dict[str, object]:
    statuses = Counter(sample.status for sample in samples)
    latencies = [sample.latency_ms for sample in samples]
    replicas = Counter(sample.replica for sample in samples if sample.replica)
    return {
        "name": name,
        "requests": len(samples),
        "throughput_rps": round(len(samples) / elapsed_s, 2) if elapsed_s else 0,
        "status_counts": {str(code): count for code, count in sorted(statuses.items())},
        "transport_errors": sum(1 for sample in samples if sample.error),
        "p50_ms": percentile(latencies, 0.50),
        "p95_ms": percentile(latencies, 0.95),
        "p99_ms": percentile(latencies, 0.99),
        "mean_ms": round(statistics.fmean(latencies), 2) if latencies else 0,
        "replica_distribution": dict(replicas),
    }


async def timed(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, object] | None = None,
) -> Sample:
    started = time.perf_counter()
    try:
        response = await client.request(
            method, path, headers=headers, json=json_body, timeout=60.0
        )
        return Sample(
            status=response.status_code,
            latency_ms=(time.perf_counter() - started) * 1000,
            replica=response.headers.get("x-replica-id", ""),
        )
    except Exception as exc:  # noqa: BLE001 - every transport failure is a sample
        return Sample(
            status=0,
            latency_ms=(time.perf_counter() - started) * 1000,
            replica="",
            error=type(exc).__name__,
        )


async def sustained(
    name: str,
    client: httpx.AsyncClient,
    concurrency: int,
    seconds: float,
    make_sample,
) -> tuple[str, list[Sample], float]:
    deadline = time.perf_counter() + max(1.0, seconds)
    samples: list[Sample] = []
    lock = asyncio.Lock()

    async def worker() -> None:
        while time.perf_counter() < deadline:
            sample = await make_sample()
            async with lock:
                samples.append(sample)

    started = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(max(1, concurrency))))
    return name, samples, time.perf_counter() - started


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18080")
    parser.add_argument("--password-env", default="SEED_ADMIN_PASSWORD")
    parser.add_argument("--replicas", type=int, required=True)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--seconds", type=float, default=10.0)
    args = parser.parse_args()

    password = os.environ.get(args.password_env, "")
    if not password:
        parser.error(f"{args.password_env} is empty")

    reports: list[dict[str, object]] = []
    async with httpx.AsyncClient(base_url=args.url.rstrip("/"), timeout=60.0) as client:
        login = await client.post(
            "/v1/auth/login",
            json={
                "tenant_id": "code_learning",
                "username": "admin",
                "password": password,
            },
        )
        if login.status_code != 200:
            print(
                json.dumps(
                    {"ok": False, "stage": "login", "status": login.status_code}
                )
            )
            return 2
        access = str(login.json()["access_token"])
        auth_headers = {"Authorization": f"Bearer {access}"}
        code_login = await client.post(
            "/api/auth/login",
            json={"email": "admin", "password": password},
        )
        if code_login.status_code != 200:
            print(
                json.dumps(
                    {"ok": False, "stage": "code_login", "status": code_login.status_code}
                )
            )
            return 2

        cases = [
            (
                "identity.login",
                lambda: timed(
                    client,
                    "POST",
                    "/v1/auth/login",
                    json_body={
                        "tenant_id": "code_learning",
                        "username": "admin",
                        "password": password,
                    },
                ),
            ),
            (
                "business.me",
                lambda: timed(client, "GET", "/api/me"),
            ),
            (
                "rag.search",
                lambda: timed(
                    client,
                    "POST",
                    "/api/rag/search",
                    json_body={
                        "query": "Redis 缓存故障降级",
                        "mode": "hybrid",
                        "limit": 5,
                    },
                ),
            ),
            (
                "gateway.me",
                lambda: timed(client, "GET", "/v1/me", headers=auth_headers),
            ),
        ]
        for name, make_sample in cases:
            measured, samples, elapsed = await sustained(
                name, client, args.concurrency, args.seconds, make_sample
            )
            reports.append(summarize(measured, samples, elapsed))

    print(
        json.dumps(
            {
                "ok": True,
                "topology": f"local HA, {args.replicas} replica per required service",
                "url": args.url,
                "concurrency": args.concurrency,
                "duration_s": args.seconds,
                "reports": reports,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
