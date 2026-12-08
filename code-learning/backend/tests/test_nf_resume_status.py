"""epic/blend P0：简历解析状态闭环（webhook 优先 / 轮询兜底 / 归属校验）。"""

from __future__ import annotations

from typing import Any

import pytest
from tests.conftest import TEST_USER_ID

from app.core import repository
from app.schemas import ResumeMeta

RESUME_ID = "resume-nf-status-1"
TASK_ID = "task-nf-status-1"


def _insert_resume(resume_id: str = RESUME_ID) -> None:
    repository.insert_document(
        ResumeMeta(resume_id=resume_id, file_name="resume.txt", chars=3, sections=1),
        "简历正文",
        mime="text/plain",
    )


def test_status_hidden_for_other_user(client: Any) -> None:
    repository.save_nf_resume_task(RESUME_ID, "someone-else", TASK_ID, "kb-user")
    response = client.get(f"/api/resumes/{RESUME_ID}/index-status")
    assert response.status_code == 404


def test_not_synced_when_no_mapping(client: Any) -> None:
    _insert_resume()
    body = client.get(f"/api/resumes/{RESUME_ID}/index-status").json()
    assert body["synced"] is False
    assert body["status"] == "not_synced"
    assert body["status_source"] == "none"


def test_unknown_resume_is_404(client: Any) -> None:
    response = client.get("/api/resumes/unknown-resume/index-status")
    assert response.status_code == 404


def test_webhook_event_wins_over_polling(client: Any) -> None:
    repository.save_nf_resume_task(RESUME_ID, TEST_USER_ID, TASK_ID, "kb-user")
    repository.insert_nf_task_event(
        task_id=TASK_ID,
        event="task.completed",
        status="succeeded",
        kb_id="kb-user",
        file_name="resume.pdf",
        completed_at="2026-12-02T00:00:00+00:00",
    )

    body = client.get(f"/api/resumes/{RESUME_ID}/index-status").json()

    assert body["synced"] is True
    assert body["task_id"] == TASK_ID
    assert body["status"] == "succeeded"
    assert body["status_source"] == "webhook"
    assert body["updated_at"] == "2026-12-02T00:00:00+00:00"


def test_polling_fallback_maps_backend_states(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import get_settings
    from app.routers import resume as resume_router

    repository.save_nf_resume_task(RESUME_ID, TEST_USER_ID, TASK_ID, "kb-user")
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(resume_router.nf_auth, "token_from_request", lambda _request: "jwt")
    seen: dict[str, str] = {}

    async def fake_task(token: str, task_id: str, *, kb_id: str = "") -> dict[str, Any]:
        seen["token"] = token
        seen["kb_id"] = kb_id
        return {"status": "PARSING", "error_msg": "", "created_at": "2026-12-02T00:00:00Z"}

    monkeypatch.setattr(resume_router.nexusflow, "get_task", fake_task)

    body = client.get(f"/api/resumes/{RESUME_ID}/index-status").json()

    assert seen == {"token": "jwt", "kb_id": "kb-user"}
    assert body["status"] == "processing"
    assert body["status_source"] == "poll"
    assert body["synced"] is True


def test_polling_failure_fails_closed(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import get_settings
    from app.core.errors import NEXUSFLOW_UNAVAILABLE, AppError
    from app.routers import resume as resume_router

    repository.save_nf_resume_task(RESUME_ID, TEST_USER_ID, TASK_ID, "kb-user")
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(resume_router.nf_auth, "token_from_request", lambda _request: "jwt")

    async def broken(_token: str, _task_id: str, *, kb_id: str = "") -> dict[str, Any]:
        raise AppError(NEXUSFLOW_UNAVAILABLE, "检索与知识库服务暂时不可用", status=503)

    monkeypatch.setattr(resume_router.nexusflow, "get_task", broken)

    response = client.get(f"/api/resumes/{RESUME_ID}/index-status")

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "CAPABILITY_UNAVAILABLE"
    body = {"error": body["error"]["message"]}
    assert "暂时不可用" in body["error"]
