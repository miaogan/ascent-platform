#!/usr/bin/env python
"""Repeatable HTTP capacity probe for the single-node epic/blend topology.

Runs from either the host or the backend container. It distinguishes the
gateway identity path, business reads, RAG retrieval, sandbox, and the optional
Leap workflow; the report keeps expected HTTP status codes instead of treating
the configured rate limiter as a transport failure.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx


@dataclass
class Sample:
    name: str
    status: int
    latency_ms: float
    error: str = ""


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[max(0, int(len(ordered) * q) - 1)], 2)


def _summary(name: str, samples: list[Sample], elapsed_s: float) -> dict[str, object]:
    latencies = [sample.latency_ms for sample in samples]
    counts = Counter(sample.status for sample in samples)
    errors = sum(1 for sample in samples if sample.error)
    successful = sum(count for code, count in counts.items() if 200 <= code < 300)
    return {
        "name": name,
        "requests": len(samples),
        "throughput_rps": round(len(samples) / elapsed_s, 2) if elapsed_s else 0,
        "success": successful,
        "status_counts": {str(code): count for code, count in sorted(counts.items())},
        "transport_errors": errors,
        "p50_ms": _percentile(latencies, 0.50),
        "p95_ms": _percentile(latencies, 0.95),
        "p99_ms": _percentile(latencies, 0.99),
        "mean_ms": round(statistics.fmean(latencies), 2) if latencies else 0,
    }


async def _timed(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    name: str,
    headers: dict[str, str] | None = None,
    payload: dict[str, object] | None = None,
) -> tuple[Sample, httpx.Response | None]:
    started = time.perf_counter()
    try:
        response = await client.request(
            method,
            path,
            headers=headers,
            json=payload,
            timeout=60.0,
        )
        return (
            Sample(
                name=name,
                status=response.status_code,
                latency_ms=(time.perf_counter() - started) * 1000,
            ),
            response,
        )
    except Exception as exc:  # noqa: BLE001 - any transport failure is a sample
        return (
            Sample(
                name=name,
                status=0,
                latency_ms=(time.perf_counter() - started) * 1000,
                error=type(exc).__name__,
            ),
            None,
        )


async def _run_batch(
    name: str,
    concurrency: int,
    count: int,
    call: Callable[[], Awaitable[Sample]],
) -> tuple[list[Sample], float]:
    queue: asyncio.Queue[int] = asyncio.Queue()
    for index in range(count):
        queue.put_nowait(index)
    results: list[Sample] = []
    lock = asyncio.Lock()

    async def worker() -> None:
        while not queue.empty():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            result = await call()
            sample = result[0] if isinstance(result, tuple) else result
            async with lock:
                results.append(sample)

    started = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(min(concurrency, count))))
    return results, time.perf_counter() - started


async def _login(
    client: httpx.AsyncClient,
    tenant: str,
    username: str,
    password: str,
) -> tuple[Sample, httpx.Response | None]:
    return await _timed(
        client,
        "POST",
        "/v1/auth/login",
        name="identity.login",
        payload={"tenant_id": tenant, "username": username, "password": password},
    )


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gateway-url", default="http://nexusflow-gateway:8080")
    parser.add_argument("--backend-url", default="http://127.0.0.1:8000")
    parser.add_argument("--tenant", default="code_learning")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password-env", default="CAPACITY_PASSWORD")
    parser.add_argument("--sustained-seconds", type=float, default=15.0)
    parser.add_argument("--skip-sandbox", action="store_true")
    parser.add_argument("--skip-workflow", action="store_true")
    args = parser.parse_args()

    password = os.environ.get(args.password_env, "")
    if not password:
        parser.error(f"{args.password_env} is empty")

    reports: list[dict[str, object]] = []
    async with (
        httpx.AsyncClient(base_url=args.gateway_url.rstrip("/"), verify=False) as gateway,
        httpx.AsyncClient(base_url=args.backend_url.rstrip("/"), verify=False) as backend,
    ):
        # Warm-up separates process/JIT effects from the measured baseline.
        warm, response = await _login(gateway, args.tenant, args.username, password)
        if response is None or response.status_code != 200:
            reports.append(_summary("identity.login.warmup", [warm], warm.latency_ms / 1000))
            print(json.dumps({"reports": reports}, indent=2))
            return 2
        token = str(response.json().get("access_token") or "")
        headers = {"Authorization": f"Bearer {token}"}

        login_samples: list[Sample] = []
        refresh_samples: list[Sample] = []
        for concurrency, count in ((1, 5), (2, 8), (4, 12)):
            samples, elapsed = await _run_batch(
                "identity.login",
                concurrency,
                count,
                lambda: _login(gateway, args.tenant, args.username, password),
            )
            login_samples.extend(samples)
            reports.append(_summary(f"identity.login.c{concurrency}", samples, elapsed))

            pairs: list[dict[str, str]] = []
            for _ in range(count):
                _, login_response = await _login(
                    gateway, args.tenant, args.username, password
                )
                if login_response is not None and login_response.status_code == 200:
                    pairs.append(login_response.json())

            def make_refresh(pending: list[dict[str, str]]) -> Callable[[], Awaitable[Sample]]:
                async def refresh_one() -> Sample:
                    pair = pending.pop() if pending else {}
                    sample, _ = await _timed(
                        gateway,
                        "POST",
                        "/v1/auth/refresh",
                        name="identity.refresh",
                        payload={"refresh_token": pair.get("refresh_token", "")},
                    )
                    return sample

                return refresh_one

            samples, elapsed = await _run_batch(
                "identity.refresh",
                concurrency,
                len(pairs),
                make_refresh(pairs),
            )
            refresh_samples.extend(samples)
            reports.append(_summary(f"identity.refresh.c{concurrency}", samples, elapsed))

        async def business_read() -> Sample:
            sample, _ = await _timed(
                backend, "GET", "/api/me", name="business.me", headers=headers
            )
            return sample

        async def rag_search() -> Sample:
            sample, _ = await _timed(
                backend,
                "POST",
                "/api/rag/search",
                name="rag.search",
                headers=headers,
                payload={"query": "Redis 缓存故障降级", "mode": "hybrid", "limit": 5},
            )
            return sample

        for concurrency, count in ((1, 8), (4, 16), (8, 24)):
            samples, elapsed = await _run_batch(
                "business.me", concurrency, count, business_read
            )
            reports.append(_summary(f"business.me.c{concurrency}", samples, elapsed))
            samples, elapsed = await _run_batch(
                "rag.search", concurrency, count, rag_search
            )
            reports.append(_summary(f"rag.search.c{concurrency}", samples, elapsed))

        if not args.skip_sandbox:
            async def sandbox_execute() -> Sample:
                sample, _ = await _timed(
                    backend,
                    "POST",
                    "/api/sandbox/execute",
                    name="sandbox.execute",
                    headers=headers,
                    payload={
                        "runtime": "python",
                        "code": "print(6 * 7)\n",
                        "timeout_s": 10,
                    },
                )
                return sample

            samples, elapsed = await _run_batch(
                "sandbox.execute", 2, 4, sandbox_execute
            )
            reports.append(_summary("sandbox.execute.c2", samples, elapsed))

        if not args.skip_workflow:
            workflow_sample, _ = await _timed(
                backend,
                "POST",
                "/api/leap-archive/diagnose",
                name="workflow.leap",
                headers=headers,
            )
            reports.append(
                _summary(
                    "workflow.leap.c1",
                    [workflow_sample],
                    workflow_sample.latency_ms / 1000,
                )
            )

        # Sustained probe intentionally records the configured throttling point.
        deadline = time.perf_counter() + max(1.0, args.sustained_seconds)
        sustained: list[Sample] = []

        async def sustained_worker() -> None:
            while time.perf_counter() < deadline:
                sustained.append(await business_read())

        started = time.perf_counter()
        await asyncio.gather(*(sustained_worker() for _ in range(4)))
        elapsed = time.perf_counter() - started
        reports.append(_summary("business.me.sustained.c4", sustained, elapsed))

    print(
        json.dumps(
            {
                "topology": "single-node compose; FakeAI/local retrieval unless noted",
                "gateway_url": args.gateway_url,
                "backend_url": args.backend_url,
                "reports": reports,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
