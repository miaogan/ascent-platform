"""内置体验数据：随仓库携带的示例简历 + 画像可幂等写入指定账号。

覆盖三点：写入成功后文档/画像可读、重复执行不覆盖、账号不存在时明确失败。
"""

from __future__ import annotations

from typing import Any

import pytest

from app import admin_cli
from app.core import repository
from app.core.auth import hash_password
from app.core.context import reset_current_user_id, set_current_user_id


@pytest.fixture()
def cli(tmp_db: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """进程内调用 CLI：跳过独立进程的建库与副本同步（测试库已由 `tmp_db` 备好）。"""
    monkeypatch.setattr(admin_cli, "_prepare_database", lambda: None)
    monkeypatch.setattr(admin_cli, "_sync_replica", lambda: None)
    yield admin_cli
    reset_current_user_id()


def _create_user() -> str:
    repository.create_user(
        user_id="u-demo",
        email="demo@example.com",
        password_hash=hash_password("demo-password-123"),
        display_name="体验账号",
    )
    return "u-demo"


def test_seed_demo_resume_writes_document_and_profile(
    cli: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    user_id = _create_user()

    assert cli.main(["seed-demo-resume", "--email", "demo@example.com"]) == 0
    assert "新增" in capsys.readouterr().out

    set_current_user_id(user_id)
    document = repository.get_document(cli.DEMO_RESUME_ID)
    profile = repository.get_profile(cli.DEMO_PROFILE_ID)
    assert document is not None
    assert document["file_name"] == cli.DEMO_RESUME_FILE
    assert "RAG 全链路" in document["text"]
    # 体验数据不带真实联系方式。
    assert "13101751036" not in document["text"]
    assert profile is not None
    assert profile.target_role == "AI 工程师"
    assert len(profile.skills) == 9
    assert len(profile.projects) == 5
    # 每条证据都能在正文里逐字命中。
    for entry in [*profile.skills, *profile.projects]:
        assert entry.source_quote in document["text"]


def test_seed_demo_resume_is_idempotent(
    cli: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _create_user()

    assert cli.main(["seed-demo-resume", "--email", "demo@example.com"]) == 0
    capsys.readouterr()
    assert cli.main(["seed-demo-resume", "--email", "demo@example.com"]) == 0
    assert "无需重复写入" in capsys.readouterr().out


def test_seed_demo_resume_rejects_unknown_user(
    cli: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["seed-demo-resume", "--email", "nobody@example.com"]) == 1
    assert "用户不存在" in capsys.readouterr().err
