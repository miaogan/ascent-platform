# Capacity evidence and limits

These measurements describe one local Docker Desktop machine and the checked-in
topology. They are relative regression data, not production service-level objectives.

## Single-node baseline

Measured on 2026-12-03 with the final RS256 images:

| Path | Concurrency | Successful requests | Throughput | p95 |
| --- | ---: | ---: | ---: | ---: |
| Login | 4 | 12/12 | 72.12 req/s | 56.43 ms |
| Refresh | 4 | 12/12 | 492.04 req/s | 8.25 ms |
| `/api/me` | 8 | 24/24 | 123.77 req/s | 71.65 ms |
| RAG search | 4 | 16/16 | 48.38 req/s | 91.74 ms |
| RAG search | 8 | 17/24 | 49.76 req/s | 186.57 ms |
| Sandbox | 2 | 2/4 | 19.01 req/s | 177.45 ms |
| Leap workflow | 1 | 1/1 | 0.30 req/s | 3347.26 ms |

The 8-concurrency RAG run produced four `429`s and three `503`s. The sandbox run
produced two `503`s. Those failures are capacity signals, not successful throughput.

A sustained `/api/me` run at four concurrent clients completed 11,501 attempts in 15
seconds, but only 18 returned `200`; 11,483 returned `429`. The first observable limit
was the default 120 requests/minute/IP application bucket, not CPU saturation.

## One versus two replicas

The HA run used four concurrent clients for ten seconds per path:

| Path | One replica | Two replicas | Interpretation |
| --- | --- | --- | --- |
| Login | 696 × `200`, 69.52 req/s | 708 × `200`, 70.76 req/s | No material gain; password hashing/auth remains the bottleneck. |
| `/api/me` | 91 × `200`, 8,963 × `429` | 10,822 × `429` | The prior request exhausted the same shared IP bucket. |
| RAG | 7,296 × `429` | 9,994 × `429` | Shared limiter already exhausted; not a valid throughput comparison. |
| Gateway `/v1/me` | 599 × `200`, 9,907 × `429` | 599 × `200`, 9,418 × `429` | Identical success count confirms the Redis bucket did not scale with replicas. |

At the end of the capacity run, learner backend used roughly 113–124 MiB RSS per
replica, gateway 15–16 MiB, auth 10–12 MiB, query 4–8 MiB, and worker 7–8 MiB.
PostgreSQL had 43 connections and Redis 44 connected clients.

## Conclusions

- Multiple gateway replicas preserve the declared shared limit; they do not multiply
  it.
- Two application replicas did not prove linear scale-out. The first visible limits
  were the shared IP bucket, gateway tenant bucket, and password hashing/auth path.
- Sandbox concurrency must be quota- and queue-protected; the local run already
  produced bounded upstream `503`s.
- Production sizing must use production IP trust, real model services, independent
  middleware, and a representative data volume.

## Capacity rerun

Run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action capacity
```

For single-node capacity, use the script documented by its `--help` and record the
exact commit, image digests, hardware, dataset size, model mode, concurrency, and
failure counts. Never report only the aggregate request count while omitting `429` and
`503` responses.
