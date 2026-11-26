"""r156：token 用量采集与 TTFT 分位（零网络，出网层与聚合层分别钉住）。"""

from __future__ import annotations

import asyncio
from typing import Any

from app.core import repository
from app.core.config import AiRuntime
from app.routers.eval import get_token_usage
from app.schemas import TokenUsageSummary
from app.services.ai import ai as ai_module
from app.services.ai.ai import AIClient, _usage_of

RUNTIME = AiRuntime(
    provider="unit", base_url="http://ai.test/v1", model="unit-model", ready=True
)


class _Capture:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def insert(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


def test_usage_of_is_tolerant() -> None:
    assert _usage_of({"usage": {"prompt_tokens": 2, "completion_tokens": 3}}) == (2, 3, 5)
    assert _usage_of(
        b'{"usage":{"prompt_tokens":1,"completion_tokens":2,"total_tokens":9}}'
    ) == (1, 2, 9)
    assert _usage_of({"usage": {"prompt_tokens": "bad"}}) == (0, 0, 0)
    assert _usage_of("not-json") == (0, 0, 0)
    assert _usage_of(None) == (0, 0, 0)


def test_non_stream_usage_is_logged(monkeypatch) -> None:
    capture = _Capture()
    monkeypatch.setattr(repository, "insert_ai_call_log", capture.insert)

    class _Response:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "hi"}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16},
            }

    class _Client:
        async def post(self, *_args: Any, **_kwargs: Any) -> _Response:
            return _Response()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(ai_module, "_shared_client", lambda: _Client())

    out = asyncio.run(AIClient(runtime=RUNTIME)._request("system", "user"))
    assert out == "hi"
    log = capture.rows[-1]
    assert log["kind"] == "success"
    assert (log["prompt_tokens"], log["completion_tokens"], log["total_tokens"]) == (11, 5, 16)
    assert log["first_ms"] == -1  # 非流式整包没有首包概念


def test_stream_usage_and_ttft_are_logged(monkeypatch) -> None:
    capture = _Capture()
    monkeypatch.setattr(repository, "insert_ai_call_log", capture.insert)
    stream_payloads: list[dict[str, Any]] = []

    class _Response:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"你"}}]}'
            yield 'data: {"usage":{"prompt_tokens":7,"completion_tokens":3,"total_tokens":10}}'
            yield "data: [DONE]"

        async def aread(self) -> bytes:
            return b""

    class _StreamCM:
        async def __aenter__(self) -> _Response:
            return _Response()

        async def __aexit__(self, *_args: object) -> bool:
            return False

    class _Client:
        def stream(self, *_args: Any, **kwargs: Any) -> _StreamCM:
            stream_payloads.append(kwargs.get("json") or {})
            return _StreamCM()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(ai_module, "_shared_client", lambda: _Client())

    async def collect() -> list[dict[str, Any]]:
        client = AIClient(runtime=RUNTIME)
        return [
            event
            async for event in client.stream_chat("system", [{"role": "user", "content": "u"}])
        ]

    events = asyncio.run(collect())
    assert any(event["kind"] == "text" for event in events)
    assert events[-1]["kind"] == "done"
    assert stream_payloads[0]["stream_options"] == {"include_usage": True}

    log = capture.rows[-1]
    assert log["kind"] == "success"
    assert log["first_ms"] >= 0
    assert (log["prompt_tokens"], log["completion_tokens"], log["total_tokens"]) == (7, 3, 10)


def test_usage_summary_percentiles_and_endpoint(tmp_db: str) -> None:
    for first_ms, prompt, completion, kind in (
        (100, 10, 5, "success"),
        (300, 20, 10, "success"),
        (-1, 0, 0, "timeout"),
    ):
        repository.insert_ai_call_log(
            provider="unit",
            model="m",
            kind=kind,
            elapsed_ms=50,
            first_ms=first_ms,
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=prompt + completion,
        )

    summary = repository.ai_usage_summary(7)
    assert summary["total_calls"] == 3
    assert summary["success_calls"] == 2
    assert summary["prompt_tokens"] == 30
    assert summary["completion_tokens"] == 15
    assert summary["total_tokens"] == 45
    assert summary["avg_tokens_per_call"] == 15.0
    assert summary["ttft_samples"] == 2
    assert summary["ttft_p50_ms"] == 100
    assert summary["ttft_p95_ms"] == 300
    assert summary["by_model"]["m"]["calls"] == 3
    assert summary["by_model"]["m"]["total_tokens"] == 45
    assert summary["trend"][0]["calls"] == 3

    result = get_token_usage(7)
    assert isinstance(result, TokenUsageSummary)
    assert result.total_tokens == 45
    assert result.ttft_samples == 2


def test_empty_summary_has_notice(tmp_db: str) -> None:
    summary = repository.ai_usage_summary(7)
    assert summary["total_calls"] == 0
    assert summary["ttft_samples"] == 0
    assert summary["notice"] == "暂无模型调用记录"
