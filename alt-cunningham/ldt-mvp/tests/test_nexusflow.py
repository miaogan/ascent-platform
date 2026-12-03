from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from libs.config import NexusFlowConfig
from libs.cortex import LLMReasoner
from libs.memory import MemoryStore
from libs.nexusflow import (
    CapabilityUnavailable,
    NexusFlowClient,
    NexusFlowError,
    request_scope,
)
from libs.nexusflow_memory import NexusFlowMemoryStore
from services.api import main as api_main


@contextmanager
def serve(handler: Callable[[BaseHTTPRequestHandler], None]) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            handler(self)

        def do_POST(self) -> None:  # noqa: N802
            handler(self)

        def do_DELETE(self) -> None:  # noqa: N802
            handler(self)

        def log_message(self, *_args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def respond(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def config(base_url: str) -> NexusFlowConfig:
    return NexusFlowConfig(
        enabled=True,
        base_url=base_url,
        account_id="user-1",
        tenant_id="code_learning",
        api_key="nf-sk-test",
        max_retries=0,
        timeout_s=1.0,
        stream_timeout_s=1.0,
    )


def test_chat_sends_auth_tenant_trace_and_delegated_user() -> None:
    seen: dict[str, Any] = {}

    def handler(req: BaseHTTPRequestHandler) -> None:
        seen["path"] = req.path
        seen["authorization"] = req.headers.get("Authorization")
        seen["tenant"] = req.headers.get("X-Tenant-ID")
        seen["user"] = req.headers.get("X-User-ID")
        seen["trace"] = req.headers.get("X-Trace-ID")
        length = int(req.headers.get("Content-Length", "0"))
        seen["body"] = json.loads(req.rfile.read(length))
        respond(req, 200, {
            "choices": [{"message": {"role": "assistant", "content": "你好"}}]
        })

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        with request_scope(account_id="user-1", trace_id="trace-123"):
            assert client.complete([{"role": "user", "content": "hi"}]) == "你好"

    assert seen["path"] == "/v1/openai/chat/completions"
    assert seen["authorization"] == "Bearer nf-sk-test"
    assert seen["tenant"] == "code_learning"
    assert seen["user"] == "user-1"
    assert seen["trace"] == "trace-123"
    assert seen["body"]["model"] == "deepseek-chat"


@pytest.mark.parametrize(
    ("status", "code", "expected_status"),
    [
        (401, "AUTH_REQUIRED", 401),
        (403, "CAPABILITY_FORBIDDEN", 403),
        (429, "CAPABILITY_THROTTLED", 429),
        (500, "CAPABILITY_UNAVAILABLE", 503),
    ],
)
def test_structured_http_errors(status: int, code: str, expected_status: int) -> None:
    def handler(req: BaseHTTPRequestHandler) -> None:
        req.rfile.read(int(req.headers.get("Content-Length", "0")))
        respond(req, status, {"error": {"message": "upstream detail"}})

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        with pytest.raises(NexusFlowError) as caught:
            client.complete([{"role": "user", "content": "hi"}])
    assert caught.value.code == code
    assert caught.value.status == expected_status


def test_malformed_chat_response_is_unavailable() -> None:
    def handler(req: BaseHTTPRequestHandler) -> None:
        req.rfile.read(int(req.headers.get("Content-Length", "0")))
        respond(req, 200, {"choices": []})

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        with pytest.raises(CapabilityUnavailable):
            client.complete([{"role": "user", "content": "hi"}])


def test_non_json_response_is_unavailable() -> None:
    def handler(req: BaseHTTPRequestHandler) -> None:
        req.rfile.read(int(req.headers.get("Content-Length", "0")))
        raw = b"not-json"
        req.send_response(200)
        req.send_header("Content-Type", "application/json")
        req.send_header("Content-Length", str(len(raw)))
        req.end_headers()
        req.wfile.write(raw)

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        with pytest.raises(CapabilityUnavailable):
            client.complete([{"role": "user", "content": "hi"}])


def test_connection_failure_is_unavailable() -> None:
    client = NexusFlowClient(config("http://127.0.0.1:1"))
    with pytest.raises(CapabilityUnavailable):
        client.complete([{"role": "user", "content": "hi"}])
    health = client.health()
    assert health["ready"] is False
    assert health["reachable"] is False
    assert health["last_failure"]


def test_stream_requires_content_and_termination() -> None:
    calls = {"count": 0}

    def handler(req: BaseHTTPRequestHandler) -> None:
        calls["count"] += 1
        req.rfile.read(int(req.headers.get("Content-Length", "0")))
        if calls["count"] == 1:
            body = (
                'data: {"choices":[{"delta":{"content":"你"},"finish_reason":null}]}\n\n'
                "data: [DONE]\n\n"
            ).encode()
        else:
            body = b'data: {"choices":[{"delta":{"content":"you"}}]}\n\n'
        req.send_response(200)
        req.send_header("Content-Type", "text/event-stream")
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        req.wfile.write(body)

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        assert "".join(client.stream([{"role": "user", "content": "hi"}])) == "你"
        with pytest.raises(CapabilityUnavailable):
            list(client.stream([{"role": "user", "content": "hi"}]))


def test_memory_search_and_extract_carry_full_scope() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(req: BaseHTTPRequestHandler) -> None:
        body = json.loads(req.rfile.read(int(req.headers.get("Content-Length", "0"))))
        bodies.append(body)
        if req.path.endswith("/search"):
            respond(req, 200, {"memories": [], "source": "empty"})
        else:
            respond(req, 200, {"created": 1, "merged": 0, "memories": []})

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        with request_scope(
            account_id="user-1",
            persona_id="persona-a",
            team_id="team-a",
            profile="private",
            shareable=False,
        ):
            client.memory_search("hello", top_k=3)
            client.memory_extract([{"role": "user", "content": "remember me"}])

    expected = {
        "account_id": "user-1",
        "persona_id": "persona-a",
        "team_id": "team-a",
        "profile": "private",
        "shareable": False,
    }
    assert bodies[0]["scope"] == expected
    assert bodies[1]["scope"] == expected


class _SearchClient:
    base_url = "http://nexusflow"
    config = NexusFlowConfig()

    def memory_search(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

    def memory_list(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return []


def test_memory_adapter_never_reads_local_text_as_fallback() -> None:
    local = MemoryStore(":memory:")
    local.write_episode(
        session_id="s",
        user_text="本地敏感旧记忆",
        reply_text="不应被读出",
    )
    adapter = NexusFlowMemoryStore(_SearchClient(), local)  # type: ignore[arg-type]
    result = adapter.recall("旧记忆", top_k=5)
    assert "本地敏感旧记忆" not in result.text
    assert "不应被读出" not in result.text
    assert result.episodes == ()
    assert result.facts == ()


def test_llm_reasoner_does_not_call_heuristic_in_fail_closed_mode() -> None:
    class BrokenChain:
        def invoke_stream(self, *_args: Any, **_kwargs: Any):
            raise CapabilityUnavailable()

    class ForbiddenFallback:
        called = False

        def reason(self, _ctx: Any):
            self.called = True
            raise AssertionError("heuristic fallback must not run")

    fallback = ForbiddenFallback()
    reasoner = LLMReasoner(
        llm_base_url="",
        llm_model="nexusflow",
        chat_chain=BrokenChain(),
        fail_closed=True,
    )
    reasoner._fallback = fallback
    with pytest.raises(CapabilityUnavailable):
        reasoner.reason(type("Ctx", (), {
            "goal": "hello",
            "user_input": "hello",
            "messages": [],
            "persona_id": None,
        })())
    assert fallback.called is False


def test_chat_returns_stable_503_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenCortex:
        def run(self, *_args: Any, **_kwargs: Any):
            raise CapabilityUnavailable()

    api_main._state.clear()
    api_main._state.update({
        "config": SimpleNamespace(
            dialogue=SimpleNamespace(history_turns=6, profile="private"),
            nexusflow=SimpleNamespace(enabled=True),
        ),
        "cortex": BrokenCortex(),
        "memory_path": ":memory:",
        "_archive_checked": True,
        "startup_ts": 1,
    })
    monkeypatch.setattr(api_main, "_load_state", lambda: None)
    monkeypatch.setattr(api_main, "_active_scope", lambda: ("alpha", "team-a"))
    monkeypatch.setattr(
        api_main, "require_role", lambda _request, _role: ("user-1", api_main.ROLE_USER)
    )
    monkeypatch.setattr(api_main, "_archive_due_check", lambda: None)

    with TestClient(api_main.app) as client:
        response = client.post("/chat", json={"user_input": "hello"})

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "CAPABILITY_UNAVAILABLE",
            "message": "该能力当前不可用，请稍后重试",
            "retryable": True,
        }
    }
