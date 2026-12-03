"""Prometheus 指标：HTTP 请求计数与耗时。

label 只使用 method / route / status：route 取 Starlette 注册的路由模板
（如 `/api/profiles/{user_id}`），不落原始路径，避免高基数。
"""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

HTTP_REQUESTS = Counter(
    "code_learning_http_requests_total",
    "HTTP requests by method, route and status.",
    ["method", "route", "status"],
)

HTTP_DURATION = Histogram(
    "code_learning_http_request_duration_seconds",
    "HTTP request duration by method and route.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)


def render() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
