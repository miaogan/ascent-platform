"""epic/blend 阶段 5：NexusFlow `task.completed` 接收端（验签 / 时间窗 / 幂等）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Iterator

import pytest

from app.core import repository
from app.core.config import get_settings

SECRET = "webhook-test-secret"
PATH = "/api/webhooks/nexusflow/task-completed"


@pytest.fixture(autouse=True)
def _webhook_secret(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NEXUSFLOW_WEBHOOK_SECRET", SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _headers(body: bytes, *, timestamp: int | None = None, secret: str = SECRET) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-NexusFlow-Event": "task.completed",
        "X-NexusFlow-Timestamp": str(timestamp if timestamp is not None else int(time.time())),
        "X-NexusFlow-Signature": "sha256="
        + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
    }


def _payload(task_id: str = "task-1", status: str = "succeeded") -> dict[str, object]:
    return {
        "event": "task.completed",
        "task_id": task_id,
        "kb_id": "kb_user_u-1",
        "doc_id": "doc-1",
        "file_name": "resume.pdf",
        "status": status,
        "metadata": {"source_type": "resume", "resume_id": "r-1"},
        "error": "",
        "completed_at": "2026-12-01T10:00:00Z",
    }


def test_signed_event_is_stored_once(client) -> None:
    body = json.dumps(_payload()).encode()
    first = client.post(PATH, content=body, headers=_headers(body))
    assert first.status_code == 204, first.text

    stored = repository.get_nf_task_event("task-1")
    assert stored is not None
    assert stored["status"] == "succeeded"
    assert stored["metadata"] == {"source_type": "resume", "resume_id": "r-1"}

    # Webhook 重试 / 死信重放：仍返回 204，但不会产生第二份记录或副作用。
    second = client.post(PATH, content=body, headers=_headers(body))
    assert second.status_code == 204
    assert repository.get_nf_task_event("task-1") is not None


def test_envelope_payload_is_unwrapped(client) -> None:
    """NexusFlow 实际投递的是 {type, data} 事件包，业务字段在 data 里。"""
    envelope = {
        "id": "evt-1",
        "type": "task.completed",
        "tenant_id": "code_learning",
        "created_at": "2026-12-01T10:00:00Z",
        "data": _payload(task_id="task-env"),
    }
    body = json.dumps(envelope).encode()
    response = client.post(PATH, content=body, headers=_headers(body))
    assert response.status_code == 204, response.text
    stored = repository.get_nf_task_event("task-env")
    assert stored is not None
    assert stored["status"] == "succeeded"
    assert stored["event"] == "task.completed"


def test_webhook_test_event_is_acked(client) -> None:
    """控制台「测试投递」不应被当成业务事件，也不应 400。"""
    envelope = {
        "id": "evt-test",
        "type": "webhook.test",
        "tenant_id": "code_learning",
        "created_at": "2026-12-01T10:00:00Z",
        "data": {},
    }
    body = json.dumps(envelope).encode()
    response = client.post(PATH, content=body, headers=_headers(body))
    assert response.status_code == 204


def test_task_failed_event_derives_failed_status(client) -> None:
    """task.failed does not repeat a status field in the NexusFlow payload."""
    envelope = {
        "id": "evt-failed",
        "type": "task.failed",
        "tenant_id": "code_learning",
        "created_at": "2026-12-01T10:00:00Z",
        "data": {
            "task_id": "task-retry",
            "kb_id": "kb_user_u-1",
            "file_name": "resume.pdf",
            "error": "parse failed",
        },
    }
    body = json.dumps(envelope).encode()
    response = client.post(PATH, content=body, headers=_headers(body))
    assert response.status_code == 204, response.text
    stored = repository.get_nf_task_event("task-retry")
    assert stored is not None
    assert stored["event"] == "task.failed"
    assert stored["status"] == "failed"


def test_later_success_promotes_failed_task_and_is_idempotent(client) -> None:
    """A retry can turn a terminal failure into success, but cannot regress."""
    failed = {
        "id": "evt-failed",
        "type": "task.failed",
        "tenant_id": "code_learning",
        "created_at": "2026-12-01T10:00:00Z",
        "data": {
            "task_id": "task-retried",
            "kb_id": "kb_user_u-1",
            "file_name": "resume.pdf",
            "error": "temporary embedding outage",
        },
    }
    body = json.dumps(failed).encode()
    assert client.post(PATH, content=body, headers=_headers(body)).status_code == 204

    succeeded = {
        "id": "evt-succeeded",
        "type": "task.completed",
        "tenant_id": "code_learning",
        "created_at": "2026-12-01T10:01:00Z",
        "data": _payload(task_id="task-retried"),
    }
    body = json.dumps(succeeded).encode()
    assert client.post(PATH, content=body, headers=_headers(body)).status_code == 204
    stored = repository.get_nf_task_event("task-retried")
    assert stored is not None
    assert stored["event"] == "task.completed"
    assert stored["status"] == "succeeded"

    # A duplicate success remains idempotent.
    assert client.post(PATH, content=body, headers=_headers(body)).status_code == 204
    # A delayed failure must not regress a success.
    failed_body = json.dumps(failed).encode()
    assert client.post(PATH, content=failed_body, headers=_headers(failed_body)).status_code == 204
    stored = repository.get_nf_task_event("task-retried")
    assert stored is not None
    assert stored["status"] == "succeeded"


def test_invalid_signature_is_rejected(client) -> None:
    body = json.dumps(_payload()).encode()
    headers = _headers(body)
    headers["X-NexusFlow-Signature"] = "sha256=deadbeef"
    response = client.post(PATH, content=body, headers=headers)
    assert response.status_code == 403


def test_stale_timestamp_is_rejected(client) -> None:
    body = json.dumps(_payload()).encode()
    stale = int(time.time()) - 3600
    response = client.post(PATH, content=body, headers=_headers(body, timestamp=stale))
    assert response.status_code == 403


def test_missing_secret_hides_endpoint(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUSFLOW_WEBHOOK_SECRET", "")
    get_settings.cache_clear()
    body = json.dumps(_payload()).encode()
    response = client.post(PATH, content=body, headers=_headers(body))
    assert response.status_code == 404


def test_invalid_status_is_rejected(client) -> None:
    body = json.dumps(_payload(status="done")).encode()
    response = client.post(PATH, content=body, headers=_headers(body))
    assert response.status_code == 400
