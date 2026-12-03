"""epic/blend 阶段 1：NexusFlow 融合开关的配置契约。

口径：
- 默认 `NEXUSFLOW_ENABLED=false`：不新增任何启动阻断，单机 / CI 零网络路径零变化；
- 只有显式开启才校验 `JWT_SECRET` 与 `NEXUSFLOW_BASE_URL`；
- 测试与运行环境无关：`_env_file=None` 关掉 backend/.env，参与判定的字段全部显式传入。
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "nexusflow_enabled": False,
        "jwt_secret": "",
        "nexusflow_base_url": "http://nexusflow-gateway:8080",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_fusion_defaults_are_off_and_local() -> None:
    """默认关闭 + 本地认证：未配置任何 NEXUSFLOW_* 时与单机现状逐字一致。"""
    settings = _settings()

    assert settings.nexusflow_enabled is False
    assert settings.auth_mode == "local"
    assert settings.jwt_alg == "HS256"
    assert settings.jwt_leeway_s == 30
    assert settings.nexusflow_timeout_s == 30.0
    assert settings.nexusflow_stream_timeout_s == 1300.0


def test_disabled_switch_never_blocks_startup() -> None:
    """关闭时密钥为空 / 地址非法都不该拦住单机启动（阶段 1 的硬门禁）。"""
    settings = _settings(nexusflow_enabled=False, jwt_secret="", nexusflow_base_url="not-a-url")

    assert settings.nexusflow_blockers() == []


def test_enabled_requires_jwt_secret() -> None:
    problems = _settings(nexusflow_enabled=True, jwt_secret="   ").nexusflow_blockers()

    assert any("JWT_SECRET" in item for item in problems)


def test_enabled_requires_valid_base_url() -> None:
    problems = _settings(
        nexusflow_enabled=True,
        jwt_secret="s" * 32,
        nexusflow_base_url="nexusflow-gateway:8080",
    ).nexusflow_blockers()

    assert any("NEXUSFLOW_BASE_URL" in item for item in problems)


def test_enabled_with_complete_config_has_no_blockers() -> None:
    settings = _settings(
        nexusflow_enabled=True,
        jwt_secret="s" * 32,
        nexusflow_base_url="http://nexusflow-gateway:8080",
    )

    assert settings.nexusflow_blockers() == []


def test_auth_mode_is_closed_set_with_whitespace_tolerance() -> None:
    """`AUTH_MODE= jwt ` 是复制带空白的常见形态；闭集外的值必须当场报错。"""
    assert _settings(auth_mode=" jwt ").auth_mode == "jwt"

    with pytest.raises(ValidationError):
        _settings(auth_mode="session")
