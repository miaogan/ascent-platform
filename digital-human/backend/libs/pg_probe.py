"""PG 端口预检。

端口没人监听时，Windows 上 connect 并不会立刻 ECONNREFUSED，而是一路等到
超时；``localhost`` 还会按 IPv6/IPv4 各试一遍——``connect_timeout=2`` 实测
一次要 4.0s。所有 ``*_pg`` 模块在真连之前先过这一关：不通就立刻判离线，
根本不用惊动 psycopg2。

探测结果带 TTL 缓存（成功 30s / 失败 60s）：失败缓存要比「一次冷启动」长，
启动时预热探过一次后，首批请求不该再探第二次。
"""
from __future__ import annotations

import os
import socket
import time

_TTL_OK_S = 30.0
_TTL_FAIL_S = 60.0
_TIMEOUT_S = 0.3

# 按 (host, port) 缓存，允许显式 cfg 与 env 默认目标并存
_cache: dict[tuple[str, int], tuple[bool, float]] = {}


def _probe_once(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=_TIMEOUT_S):
            return True
    except OSError:
        return False


def tcp_reachable(host: str | None = None, port: int | None = None) -> bool:
    """PG 端口是否有 TCP 监听（默认取 LDT_PG_HOST/PORT，最多耗时 2 × 0.3s）。"""
    host = host or os.getenv("LDT_PG_HOST", "localhost")
    port = port or int(os.getenv("LDT_PG_PORT", "5432"))
    key = (host, port)
    now = time.monotonic()
    entry = _cache.get(key)
    if entry is not None:
        ok, ts = entry
        ttl = _TTL_OK_S if ok else _TTL_FAIL_S
        if now - ts < ttl:
            return ok
    ok = _probe_once(host, port)
    # 时间戳取探测「结束时」：冷探测本身要几百毫秒，用开始时间会让缓存
    # TTL 凭空少算这段时间，刚好在启动后就过期。
    _cache[key] = (ok, time.monotonic())
    return ok


def reset_cache() -> None:
    """强制重探（测试或 PG 恢复后手动刷新）。"""
    _cache.clear()
