from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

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
        def do_GET(self) -> None:
            handler(self)

        def do_POST(self) -> None:
            handler(self)

        def do_DELETE(self) -> None:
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
        knowledge_base_id="kb-test",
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
        seen["route"] = req.headers.get("X-NexusFlow-Route")
        length = int(req.headers.get("Content-Length", "0"))
        seen["body"] = json.loads(req.rfile.read(length))
        respond(req, 200, {
            "choices": [{"message": {"role": "assistant", "content": "你好"}}]
        })

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        with request_scope(account_id="user-1", trace_id="trace-123"):
            assert client.complete(
                [{"role": "user", "content": "hi"}], direct=True
            ) == "你好"

    assert seen["path"] == "/v1/openai/chat/completions"
    assert seen["authorization"] == "Bearer nf-sk-test"
    assert seen["tenant"] == "code_learning"
    assert seen["user"] == "user-1"
    assert seen["trace"] == "trace-123"
    assert seen["route"] == "llm"
    assert seen["body"]["model"] == "deepseek-chat"
    assert seen["body"]["kb_id"] == "kb-test"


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


def test_health_falls_back_to_gateway_healthz_and_still_authenticates() -> None:
    seen: list[str] = []

    def handler(req: BaseHTTPRequestHandler) -> None:
        seen.append(req.path)
        if req.path == "/health":
            respond(req, 404, {"error": "not found"})
        elif req.path == "/healthz":
            respond(req, 200, {"status": "ok"})
        else:
            assert req.path == "/v1/models"
            assert req.headers.get("Authorization") == "Bearer nf-sk-test"
            respond(req, 200, {"data": [{"id": "deepseek-chat"}]})

    with serve(handler) as url:
        health = NexusFlowClient(config(url)).health()

    assert seen == ["/health", "/healthz", "/v1/models"]
    assert health["reachable"] is True
    assert health["authenticated"] is True
    assert health["ready"] is True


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


def test_upload_text_and_scoped_search_use_nexusflow_contract() -> None:
    seen: dict[str, Any] = {}

    def handler(req: BaseHTTPRequestHandler) -> None:
        raw = req.rfile.read(int(req.headers.get("Content-Length", "0")))
        path = req.path.split("?", 1)[0]
        seen.setdefault("requests", []).append((req.path, raw))
        if path == "/v1/files":
            respond(req, 202, {"task_id": "task-1", "status": "PENDING"})
        elif path == "/v1/search":
            body = json.loads(raw)
            assert body["filters"] == {"task_id": "task-1"}
            respond(req, 200, {"results": [{
                "chunk_id": "c1",
                "content": "cited",
                "score": 0.9,
                "metadata": {"task_id": "task-1"},
            }]})
        else:
            assert path == "/v1/tasks/task-1"
            respond(req, 200, {"task_id": "task-1", "status": "COMPLETED"})

    with serve(handler) as url:
        client = NexusFlowClient(config(url))
        uploaded = client.upload_text(
            "persona.md",
            "I value honesty.",
            kb_id="kb-1",
            metadata={"source_type": "persona_evolution"},
        )
        hits = client.knowledge_search(
            "values", kb_id="kb-1", filters={"task_id": "task-1"}
        )
        status = client.task_status("task-1", kb_id="kb-1")

    assert uploaded["task_id"] == "task-1"
    assert hits[0]["chunk_id"] == "c1"
    assert status["status"] == "COMPLETED"
    upload_raw = seen["requests"][0][1]
    assert b'name="file"; filename="persona.md"' in upload_raw
    assert b"I value honesty." in upload_raw
    assert b'name="kb_id"' in upload_raw
    assert b"persona_evolution" in upload_raw


class _SearchClient:
    base_url = "http://nexusflow"
    config = NexusFlowConfig()

    def memory_search(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

    def memory_list(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return []


class _UUIDMemoryClient:
    base_url = "http://nexusflow"
    config = NexusFlowConfig()

    def memory_extract(self, _messages: list[dict[str, str]]) -> dict[str, Any]:
        return {"memories": [{"id": "a0fff556-ebf7-4298-b200-f3af91f17cd3"}]}

    def memory_delete(self, _memory_id: str) -> bool:
        return True


class _AuditLocal:
    def __init__(self) -> None:
        self.audits: list[tuple[Any, ...]] = []
        self.relational_calls: list[dict[str, Any]] = []
        self.narrative_calls: list[tuple[str, str]] = []

    def _audit(self, *args: Any) -> None:
        self.audits.append(args)

    def relational(self, **_kwargs: Any) -> dict[str, Any]:
        return {}

    def set_relational(self, **kwargs: Any) -> None:
        self.relational_calls.append(kwargs)

    def set_self_narrative(self, text: str, *, persona_id: str) -> None:
        self.narrative_calls.append((persona_id, text))

    def restore_all(self, _data: dict[str, Any]) -> None:
        raise AssertionError("fused restore must not truncate local text memory")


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


def test_memory_adapter_keeps_uuid_ids_out_of_local_bigint_audit() -> None:
    local = _AuditLocal()
    adapter = NexusFlowMemoryStore(_UUIDMemoryClient(), local)  # type: ignore[arg-type]
    result = adapter.add_fact("I", "am", "documented")
    assert result.status == "written"
    assert local.audits[0][2] is None
    assert "remote_id=a0fff556-ebf7-4298-b200-f3af91f17cd3" in local.audits[0][3]

    restored = adapter.restore_all({
        "relational": {
            "alt": {
                "intimacy": 0.2,
                "trust": 0.8,
                "open_questions": ["next step"],
                "self_narrative": "I remember the baseline.",
            }
        }
    })
    assert restored["relational"] == 1
    assert local.relational_calls[0]["persona_id"] == "alt"
    assert local.narrative_calls == [("alt", "I remember the baseline.")]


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
