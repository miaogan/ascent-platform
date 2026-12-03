"""r51 模型调用质量看板（只读聚合）：登录态 + 按 `user_id` 隔离，零 AI、零 Key 回传。

指标口径与分母写死在 `repository.ai_call_log_summary()`（见 r51 TECHNICAL §3.4）；
路由只做窗口参数校验与 pydantic 投影，不在这里另算一套指标。

融合态（`NEXUSFLOW_ENABLED=true`）下调用日志已搬到平台 `capability_calls`：
这里改为代理 `/v1/capability-calls` 并在路由层投影成同一份看板契约，
本地 `ai_call_logs` 不再写入，单机部署仍读本地表。
"""

from __future__ import annotations

import asyncio
import math
from typing import Any

from fastapi import APIRouter, Depends, Query

from app.core import repository
from app.core.config import get_settings
from app.core.context import get_access_token
from app.deps import current_user
from app.schemas import EvalSummary, TokenUsageSummary
from app.services import nexusflow

router = APIRouter(prefix="/api/eval", tags=["eval"], dependencies=[Depends(current_user)])

#: 平台单次最多返回 500 条；超过时看板按最近 500 条统计并提示。
_PLATFORM_CALL_LIMIT = 500


def _platform_enabled() -> bool:
    """融合态且有本次请求令牌时才走平台；否则保持本地聚合。"""
    return get_settings().nexusflow_enabled and bool(get_access_token())


def _percentile(values: list[int], p: float) -> int:
    """nearest-rank 分位，与 `repository._percentile()` 口径一致。"""
    if not values:
        return 0
    ordered = sorted(values)
    rank = math.ceil(p * len(ordered)) - 1
    return ordered[max(0, min(rank, len(ordered) - 1))]


def _ok(call: dict[str, Any]) -> bool:
    return str(call.get("status") or "") == "success"


def _model_of(call: dict[str, Any]) -> str:
    return str(call.get("model") or "nexusflow")


def _platform_notice(calls: list[dict[str, Any]]) -> str:
    if len(calls) >= _PLATFORM_CALL_LIMIT:
        return f"数据量较大，仅统计最近 {_PLATFORM_CALL_LIMIT} 条调用"
    return ""


def _summary_from_calls(calls: list[dict[str, Any]], days: int) -> dict[str, Any]:
    """把平台调用记录投影为 r51 的 EvalSummary。"""
    total = len(calls)
    if total == 0:
        return {
            "window_days": days,
            "total": 0,
            "success_rate": 0.0,
            "p50_ms": 0,
            "p95_ms": 0,
            "by_kind": {},
            "by_model": {},
            "trend": [],
            "notice": "暂无模型调用记录",
        }
    latencies: list[int] = []
    by_kind: dict[str, int] = {}
    by_model: dict[str, dict[str, Any]] = {}
    trend: dict[str, dict[str, int]] = {}
    for call in calls:
        latency = int(call.get("latency_ms") or 0)
        ok = _ok(call)
        latencies.append(latency)
        kind = str(call.get("capability") or "unknown")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        stat = by_model.setdefault(
            _model_of(call), {"total": 0, "success": 0, "latencies": []}
        )
        stat["total"] += 1
        stat["success"] += int(ok)
        stat["latencies"].append(latency)
        day = str(call.get("created_at") or "")[:10]
        bucket = trend.setdefault(day, {"total": 0, "success": 0})
        bucket["total"] += 1
        bucket["success"] += int(ok)
    return {
        "window_days": days,
        "total": total,
        "success_rate": round(sum(1 for call in calls if _ok(call)) / total, 4),
        "p50_ms": _percentile(latencies, 0.5),
        "p95_ms": _percentile(latencies, 0.95),
        "by_kind": by_kind,
        "by_model": {
            model: {
                "total": stat["total"],
                "success_rate": round(stat["success"] / stat["total"], 4),
                "p95_ms": _percentile(stat["latencies"], 0.95),
            }
            for model, stat in by_model.items()
        },
        "trend": [
            {
                "day": day,
                "total": bucket["total"],
                "success_rate": round(bucket["success"] / bucket["total"], 4),
            }
            for day, bucket in sorted(trend.items())
        ],
        "notice": _platform_notice(calls),
    }


def _token_usage_from_calls(calls: list[dict[str, Any]], days: int) -> dict[str, Any]:
    """把平台调用记录投影为 r156 的 TokenUsageSummary。"""
    total_calls = len(calls)
    if total_calls == 0:
        return {
            "window_days": days,
            "total_calls": 0,
            "success_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "avg_tokens_per_call": 0.0,
            "ttft_samples": 0,
            "ttft_p50_ms": 0,
            "ttft_p95_ms": 0,
            "ttft_p99_ms": 0,
            "by_model": {},
            "trend": [],
            "notice": "暂无模型调用记录",
        }
    prompt_total = 0
    completion_total = 0
    token_total = 0
    success_calls = 0
    ttft: list[int] = []
    by_model: dict[str, dict[str, Any]] = {}
    trend: dict[str, dict[str, Any]] = {}
    for call in calls:
        model = _model_of(call)
        prompt = int(call.get("prompt_tokens") or 0)
        completion = int(call.get("completion_tokens") or 0)
        tokens = int(call.get("total_tokens") or 0)
        first = int(call.get("first_token_ms") or 0)
        ok = _ok(call)
        prompt_total += prompt
        completion_total += completion
        token_total += tokens
        success_calls += int(ok)
        stat = by_model.setdefault(
            model,
            {
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "ttft": [],
            },
        )
        stat["calls"] += 1
        stat["prompt_tokens"] += prompt
        stat["completion_tokens"] += completion
        stat["total_tokens"] += tokens
        if first > 0:
            ttft.append(first)
            stat["ttft"].append(first)
        day = str(call.get("created_at") or "")[:10]
        bucket = trend.setdefault(day, {"calls": 0, "total_tokens": 0, "ttft": []})
        bucket["calls"] += 1
        bucket["total_tokens"] += tokens
        if first > 0:
            bucket["ttft"].append(first)
    return {
        "window_days": days,
        "total_calls": total_calls,
        "success_calls": success_calls,
        "prompt_tokens": prompt_total,
        "completion_tokens": completion_total,
        "total_tokens": token_total,
        "avg_tokens_per_call": round(token_total / total_calls, 2),
        "ttft_samples": len(ttft),
        "ttft_p50_ms": _percentile(ttft, 0.5),
        "ttft_p95_ms": _percentile(ttft, 0.95),
        "ttft_p99_ms": _percentile(ttft, 0.99),
        "by_model": {
            model: {
                "calls": stat["calls"],
                "prompt_tokens": stat["prompt_tokens"],
                "completion_tokens": stat["completion_tokens"],
                "total_tokens": stat["total_tokens"],
                "ttft_samples": len(stat["ttft"]),
                "ttft_p50_ms": _percentile(stat["ttft"], 0.5),
                "ttft_p95_ms": _percentile(stat["ttft"], 0.95),
            }
            for model, stat in by_model.items()
        },
        "trend": [
            {
                "day": day,
                "calls": bucket["calls"],
                "total_tokens": bucket["total_tokens"],
                "ttft_samples": len(bucket["ttft"]),
                "ttft_p50_ms": _percentile(bucket["ttft"], 0.5),
            }
            for day, bucket in sorted(trend.items())
        ],
        "notice": _platform_notice(calls),
    }


def _platform_calls(days: int) -> list[dict[str, Any]]:
    """同步端点里跑一次异步平台调用：FastAPI 已把它放在线程池，无运行中的 loop。"""
    return asyncio.run(
        nexusflow.capability_calls(
            get_access_token(), days=days, limit=_PLATFORM_CALL_LIMIT
        )
    )


@router.get("/summary", response_model=EvalSummary, summary="模型调用质量摘要（成功率和延迟分位）")
def get_summary(days: int = Query(default=7, ge=1, le=90)) -> EvalSummary:
    if _platform_enabled():
        return EvalSummary(**_summary_from_calls(_platform_calls(days), days))
    return EvalSummary(**repository.ai_call_log_summary(days))


@router.get(
    "/token-usage",
    response_model=TokenUsageSummary,
    summary="token 用量与首包延迟分位",
)
def get_token_usage(days: int = Query(default=7, ge=1, le=90)) -> TokenUsageSummary:
    """r156：独立契约，不改 r51 `/summary` 的字段集合；口径见 `ai_usage_summary()`。"""
    if _platform_enabled():
        return TokenUsageSummary(**_token_usage_from_calls(_platform_calls(days), days))
    return TokenUsageSummary(**repository.ai_usage_summary(days))
