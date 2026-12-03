"""图片简历与 NexusFlow 个人知识库：同步正文、后台任务不再被本地视觉配置卡住。"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from typing import Any

import pytest

from app.core import repository
from app.core.config import get_settings
from app.routers import resume as resume_router
from app.services.resume import image_resume
from app.services.resume.parser import build_parsed

#: 1x1 PNG：只用于通过 `sniff_or_raise` 的格式嗅探。
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
TEXT = "识别出的简历正文。" * 20


@pytest.fixture()
def fusion_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("NEXUSFLOW_BASE_URL", "http://nexusflow-gateway:8080")
    monkeypatch.setenv("JWT_SECRET", "x" * 64)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _install_extract(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_extract(*_args: Any, **_kwargs: Any) -> Any:
        return build_parsed(TEXT)

    monkeypatch.setattr(image_resume, "extract_resume_text", fake_extract)


def test_image_upload_syncs_extracted_text_to_personal_kb(
    client: Any,
    tmp_db: str,
    fusion_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_extract(monkeypatch)
    seen: dict[str, Any] = {}

    async def fake_index(
        access_token: str,
        file_name: str,
        raw: bytes,
        meta: Any,
        content_type: str,
    ) -> tuple[str, str]:
        seen.update(
            token=access_token,
            file_name=file_name,
            raw=raw,
            resume_id=meta.resume_id,
            content_type=content_type,
        )
        return "task-1", "kb-1"

    monkeypatch.setattr(resume_router, "_index_resume_to_nexusflow", fake_index)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/resumes/images",
        files={"files": ("shot.png", PNG, "image/png")},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert seen["token"] == "user-jwt"
    assert seen["file_name"] == "shot.txt"
    assert seen["raw"] == TEXT.encode("utf-8")
    assert seen["content_type"] == "text/plain"
    assert seen["resume_id"] == body["resume_id"]
    mapping = repository.get_nf_resume_task(body["resume_id"])
    assert mapping is not None and mapping["task_id"] == "task-1"


def test_async_image_upload_accepts_fusion_vision(
    client: Any,
    tmp_db: str,
    fusion_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本地 AI_VISION_* 为空时，融合令牌仍可受理后台识别任务。"""

    async def fake_job(*_args: Any) -> None:
        return None

    monkeypatch.setattr(resume_router, "_run_resume_job", fake_job)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/resumes/images/async",
        files={"files": ("shot.png", PNG, "image/png")},
    )

    assert response.status_code == 200, response.text
    assert response.json()["job_id"]
