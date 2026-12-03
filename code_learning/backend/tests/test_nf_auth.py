"""epic/blend 阶段 2：NexusFlow JWT 验签 / claims 校验 / 吊销查询。

不依赖 conftest（沙箱里没有 PostgreSQL）：只测 `app.core.nf_auth` 的纯函数口径。
"""

import asyncio
import base64
import hashlib
import hmac
import json
import time
from collections.abc import Iterator

import httpx
import pytest

from app.core import nf_auth
from app.core.config import get_settings

SECRET = "test-secret"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sign(claims: dict[str, object]) -> str:
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64(json.dumps(claims).encode())
    signature = hmac.new(
        SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256
    ).digest()
    return f"{header}.{payload}.{_b64(signature)}"


def make_token(**overrides: object) -> str:
    claims: dict[str, object] = {
        "tenant_id": "code_learning",
        "user_id": "u-1",
        "roles": ["student"],
        "permissions": ["search:use", "kb:read", "usage:read"],
        "jti": "jti-1",
        "exp": int(time.time()) + 300,
        "pwd_v": 1,
        "must_change_password": False,
        "email": "student@example.com",
        "token_type": "access",
    }
    claims.update(overrides)
    return _sign(claims)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("JWT_SECRET", SECRET)
    monkeypatch.setenv("AUTH_MODE", "local")
    monkeypatch.setenv("REDIS_URL", "")
    get_settings.cache_clear()
    nf_auth.reset_revocation_client()
    yield
    nf_auth.reset_revocation_client()
    get_settings.cache_clear()


def test_verify_token_returns_principal() -> None:
    principal = nf_auth.verify_token(make_token())
    assert principal.user_id == "u-1"
    assert principal.tenant_id == "code_learning"
    assert principal.jti == "jti-1"
    assert principal.pwd_v == 1
    assert principal.email == "student@example.com"
    assert principal.has_permission("search:use")
    assert not principal.has_permission("sandbox:execute")


def test_wildcard_permission_satisfies_everything() -> None:
    principal = nf_auth.verify_token(make_token(permissions=["*"], roles=["admin"]))
    assert principal.has_permission("sandbox:execute")


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": int(time.time()) - 120},
        {"tenant_id": "other"},
        {"permissions": "search:use"},
        {"jti": ""},
        {"user_id": ""},
        {"token_type": "refresh"},
    ],
)
def test_invalid_claims_are_rejected(claims: dict[str, object]) -> None:
    with pytest.raises(nf_auth.TokenError):
        nf_auth.verify_token(make_token(**claims))


def test_tampered_signature_is_rejected() -> None:
    token = make_token()
    head, payload, signature = token.split(".")
    tampered = f"{head}.{payload}.{signature[:-2]}AA"
    with pytest.raises(nf_auth.TokenError):
        nf_auth.verify_token(tampered)


def test_must_change_password_flag_is_parsed() -> None:
    principal = nf_auth.verify_token(make_token(must_change_password=True))
    assert principal.must_change_password is True


def test_missing_permissions_claim_is_rejected() -> None:
    claims: dict[str, object] = {
        "tenant_id": "code_learning",
        "user_id": "u-1",
        "roles": ["student"],
        "jti": "jti-1",
        "exp": int(time.time()) + 300,
    }
    with pytest.raises(nf_auth.TokenError):
        nf_auth.verify_token(_sign(claims))


def test_revocation_lookup_without_redis_is_unknown() -> None:
    # REDIS_URL 为空：不产生网络行为，返回 None（由调用方按降级口径处理）。
    assert nf_auth.is_revoked("jti-1") is None
    # 空 jti 一定是无效令牌。
    assert nf_auth.is_revoked("") is True


def test_revocation_client_forces_db0(monkeypatch: pytest.MonkeyPatch) -> None:
    """业务连接串是 DB1 时，吊销查询仍必须落到 DB0（不能靠 from_url(db=0)）。"""
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6380/1")
    get_settings.cache_clear()
    nf_auth.reset_revocation_client()
    client = nf_auth._revocation_client()
    assert client is not None
    assert client.connection_pool.connection_kwargs["db"] == 0


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (200, True),
        (401, False),
        (403, False),
    ],
)
def test_identity_validation_status_mapping(
    monkeypatch: pytest.MonkeyPatch, status: int, expected: bool
) -> None:
    async def fake_request(
        method: str, path: str, **_kwargs: object
    ) -> httpx.Response:
        assert method == "GET"
        assert path == "/v1/me"
        return httpx.Response(status, request=httpx.Request(method, "http://test"))

    monkeypatch.setattr(nf_auth, "_request", fake_request)
    assert asyncio.run(nf_auth.validate_access_token("token")) is expected
