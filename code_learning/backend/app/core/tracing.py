"""OpenTelemetry 初始化（可选）。

默认关闭（`OTEL_ENABLED=false`），单机不引入任何网络依赖；融合部署开启后
FastAPI / HTTPX 自动埋点，trace 通过 OTLP 发往 otel-collector。
"""

from __future__ import annotations

import atexit
import logging

from app.core.config import Settings

logger = logging.getLogger("app.otel")


def setup_tracing(settings: Settings) -> None:
    if not settings.otel_enabled:
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError as exc:
        logger.warning("otel.deps_missing error=%s", type(exc).__name__)
        return

    provider = TracerProvider(
        resource=Resource.create({"service.name": settings.otel_service_name})
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(
                endpoint=settings.otel_exporter_otlp_endpoint,
                insecure=True,
            )
        )
    )
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()
    atexit.register(provider.shutdown)
    logger.info(
        "otel.enabled service=%s endpoint=%s",
        settings.otel_service_name,
        settings.otel_exporter_otlp_endpoint,
    )
