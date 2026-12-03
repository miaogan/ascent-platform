"""epic/blend 阶段 2：NexusFlow 统一身份验签、吊销查询与登录代理。

生产使用 Auth Service 签发的 RS256 令牌，业务侧只加载公钥；HS256 仅保留给非生产测试。
口径与 NexusFlow `internal/tenant/jwt.go` / `internal/revocation/redis.go` 逐字对齐：

- claims 至少含 `tenant_id` / `user_id` / `permissions` / `jti` / `exp`；
- 吊销 key 为 **Redis DB 0** 的 `auth:revoked:<jti>`（业务缓存用 DB 1，
  这里单独建客户端并显式 `db=0`，不依赖连接串里的库号）。
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import redis
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.core.config import get_settings
from app.core.errors import (
    AUTH_DISABLED,
    AUTH_INVALID,
    AUTH_RATE_LIMITED,
    AUTH_REQUIRED,
    AUTH_UNAVAILABLE,
    PASSWORD_INVALID,
    AppError,
)
from app.core.observability import REQUEST_ID_HEADER, get_request_id

logger = logging.getLogger("app.nf_auth")

#: 固定租户（与 NexusFlow 侧 seed 口径一致）。
TENANT_ID = "code_learning"
#: 浏览器只读 HttpOnly Cookie，JS 永远拿不到 access / refresh 令牌。
ACCESS_COOKIE = "nf_at"
REFRESH_COOKIE = "nf_rt"
#: 与 NexusFlow 默认 refresh TTL（7 天）对齐；真正的有效期以服务端为准。
REFRESH_MAX_AGE_S = 7 * 86400
#: 单次登录 / 刷新 / 改密的超时（秒）；按契约「不重试」。
UPSTREAM_TIMEOUT_S = 10.0

_REVOKED_KEY = "auth:revoked:"


class TokenError(Exception):
    """验签失败（格式 / 签名 / 过期 / 租户 / claims 缺失）。"""


@dataclass(frozen=True)
class Principal:
    """验签后的统一身份；业务层只依赖这个结构，不再解析 JWT。"""

    user_id: str
    tenant_id: str
    roles: tuple[str, ...]
    permissions: tuple[str, ...]
    jti: str
    pwd_v: int
    must_change_password: bool
    email: str
    exp: int

    def has_permission(self, permission: str) -> bool:
        return "*" in self.permissions or permission in self.permissions


# --- 验签 ---------------------------------------------------------------------


def _b64decode(segment: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (binascii.Error, ValueError) as exc:
        raise TokenError("base64 解码失败") from exc


def _json_object(raw: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise TokenError(f"{label} 不是合法 JSON") from exc
    if not isinstance(value, dict):
        raise TokenError(f"{label} 必须是 JSON 对象")
    return value


def _str_list(claims: dict[str, Any], name: str) -> tuple[str, ...]:
    value = claims.get(name, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TokenError(f"claims.{name} 必须是字符串数组")
    return tuple(value)


def verify_token(raw: str) -> Principal:
    """校验 RS256 公钥签名（非生产可显式 HS256）与关键 claims。"""
    settings = get_settings()
    parts = (raw or "").split(".")
    if len(parts) != 3:
        raise TokenError("令牌格式不正确")

    header = _json_object(_b64decode(parts[0]), "header")
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    algorithm = header.get("alg")
    if algorithm == "RS256":
        if settings.jwt_alg.strip().upper() != "RS256":
            raise TokenError("JWT_ALG 未启用 RS256")
        key_path = settings.jwt_public_keys_file.strip()
        if not key_path:
            raise TokenError("JWT_PUBLIC_KEYS_FILE 未配置")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise TokenError("RS256 令牌缺少 kid")
        public_key = _public_key_set(key_path).get(kid)
        if public_key is None:
            raise TokenError("未知的签名 kid")
        try:
            public_key.verify(
                _b64decode(parts[2]),
                signing_input,
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        except InvalidSignature as exc:
            raise TokenError("签名不匹配") from exc
    elif algorithm == "HS256":
        # Shared HMAC is development-only. Any public-key rollout or production
        # environment disables it completely.
        if settings.is_production or settings.jwt_public_keys_file.strip():
            raise TokenError("生产态或公钥模式下禁止 HS256")
        secret = settings.jwt_secret.strip()
        if not secret:
            raise TokenError("JWT_SECRET 未配置")
        expected = hmac.new(
            secret.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, _b64decode(parts[2])):
            raise TokenError("签名不匹配")
    else:
        raise TokenError("签名算法不受支持")

    claims = _json_object(_b64decode(parts[1]), "payload")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        raise TokenError("缺少 exp")
    now = time.time()
    leeway = max(0, settings.jwt_leeway_s)
    if now > float(exp) + leeway:
        raise TokenError("令牌已过期")
    not_before = claims.get("nbf")
    if isinstance(not_before, (int, float)) and now + leeway < float(not_before):
        raise TokenError("令牌尚未生效")
    token_type = claims.get("token_type")
    if token_type and token_type != "access":
        raise TokenError("不是访问令牌")
    if claims.get("tenant_id") != TENANT_ID:
        raise TokenError("租户不匹配")

    user_id = claims.get("user_id") or claims.get("sub")
    if not isinstance(user_id, str) or not user_id:
        raise TokenError("缺少 user_id")
    jti = claims.get("jti")
    if not isinstance(jti, str) or not jti:
        raise TokenError("缺少 jti")
    # permissions 必须是数组：空数组是合法身份（只是什么都做不了），
    # 缺失或类型错误则说明令牌不是本系统签发的。
    if "permissions" not in claims:
        raise TokenError("缺少 permissions")
    permissions = _str_list(claims, "permissions")
    roles = _str_list(claims, "roles")
    pwd_v = claims.get("pwd_v", 0)
    if not isinstance(pwd_v, int):
        raise TokenError("pwd_v 必须是整数")
    must_change = claims.get("must_change_password", False)
    if not isinstance(must_change, bool):
        raise TokenError("must_change_password 必须是布尔值")
    email = claims.get("email", "")
    if not isinstance(email, str):
        raise TokenError("email 必须是字符串")

    return Principal(
        user_id=user_id,
        tenant_id=TENANT_ID,
        roles=roles,
        permissions=permissions,
        jti=jti,
        pwd_v=pwd_v,
        must_change_password=must_change,
        email=email,
        exp=int(exp),
    )


def _public_key_set(path: str) -> dict[str, rsa.RSAPublicKey]:
    """Load and cache the public-only key set for this process."""
    global _public_keys, _public_keys_path
    if _public_keys is not None and _public_keys_path == path:
        return _public_keys
    with _public_keys_lock:
        if _public_keys is not None and _public_keys_path == path:
            return _public_keys
        try:
            body = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TokenError("JWT 公钥集不可读取") from exc
        items = body.get("keys") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items:
            raise TokenError("JWT 公钥集为空")
        loaded: dict[str, rsa.RSAPublicKey] = {}
        for item in items:
            if not isinstance(item, dict):
                raise TokenError("JWT 公钥项格式错误")
            kid = item.get("kid")
            pem = item.get("pem")
            if not isinstance(kid, str) or not kid or not isinstance(pem, str):
                raise TokenError("JWT 公钥项缺少 kid/pem")
            if kid in loaded:
                raise TokenError("JWT 公钥 kid 重复")
            try:
                key = serialization.load_pem_public_key(pem.encode("utf-8"))
            except (TypeError, ValueError) as exc:
                raise TokenError("JWT 公钥 PEM 无效") from exc
            if not isinstance(key, rsa.RSAPublicKey):
                raise TokenError("JWT 公钥必须为 RSA")
            loaded[kid] = key
        _public_keys = loaded
        _public_keys_path = path
        return loaded


# --- jti 吊销（Redis DB 0）----------------------------------------------------

_client: redis.Redis | None = None
_client_lock = threading.Lock()
_public_keys: dict[str, rsa.RSAPublicKey] | None = None
_public_keys_path = ""
_public_keys_lock = threading.Lock()


def _revocation_url(url: str) -> str:
    """把连接串的库号强制改成 DB 0。

    redis-py 的 `from_url(url, db=0)` 会被 URL 路径里的 `/1` 覆盖（实测
    connection_kwargs["db"] == 1），不能靠 `db=` 参数表达「吊销固定 DB0」。
    这里直接重写路径；host / 端口 / 用户名 / TLS 参数原样保留。
    """
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/0", parts.query, parts.fragment))


def _revocation_client() -> redis.Redis | None:
    """吊销查询专用客户端：显式 DB 0，未配置 / memory 模式返回 None。"""
    global _client
    url = (get_settings().redis_url or "").strip()
    if not url or url == "memory://":
        return None
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = redis.Redis.from_url(
                    _revocation_url(url),
                    decode_responses=True,
                    socket_connect_timeout=1.0,
                    socket_timeout=1.0,
                    retry=Retry(NoBackoff(), 0),
                )
    return _client


def reset_revocation_client() -> None:
    """丢弃客户端（测试 / 切换 Redis 实例）。"""
    global _client, _public_keys, _public_keys_path
    with _client_lock:
        client, _client = _client, None
    with _public_keys_lock:
        _public_keys = None
        _public_keys_path = ""
    if client is not None:
        with contextlib.suppress(Exception):
            client.close()


def is_revoked(jti: str) -> bool | None:
    """`True` 已吊销 / `False` 未吊销 / `None` 无法判断（Redis 未配置或不可达）。"""
    if not jti:
        return True
    client = _revocation_client()
    if client is None:
        return None
    try:
        return bool(client.exists(_REVOKED_KEY + jti))
    except Exception as exc:  # noqa: BLE001 - 查询失败必须可降级
        logger.warning("nf_auth.revoke_lookup_failed error=%s", type(exc).__name__)
        return None


# --- Cookie / 凭据提取 --------------------------------------------------------


def token_from_request(request: Any) -> str:
    """优先 `nf_at` Cookie，其次 `Authorization: Bearer`（服务端内部调用）。"""
    raw = request.cookies.get(ACCESS_COOKIE, "")
    if raw:
        return raw
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def set_access_cookie(response: Any, token: str, max_age: int) -> None:
    settings = get_settings()
    response.set_cookie(
        key=ACCESS_COOKIE,
        value=token,
        max_age=max(1, max_age),
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def set_refresh_cookie(response: Any, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=token,
        max_age=REFRESH_MAX_AGE_S,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def clear_auth_cookies(response: Any) -> None:
    settings = get_settings()
    for key in (ACCESS_COOKIE, REFRESH_COOKIE):
        response.delete_cookie(
            key=key,
            path="/",
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
        )


# --- NexusFlow 登录 / 刷新 / 登出 / 改密 --------------------------------------


def _upstream_headers(access_token: str = "") -> dict[str, str]:
    headers = {"Accept": "application/json"}
    request_id = get_request_id()
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return headers


def _unavailable() -> AppError:
    return AppError(
        AUTH_UNAVAILABLE,
        "统一身份服务暂时不可用，请稍后重试",
        status=503,
        retryable=True,
    )


async def _request(
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    access_token: str = "",
) -> httpx.Response:
    settings = get_settings()
    if not settings.nexusflow_enabled:
        raise AppError(
            AUTH_UNAVAILABLE,
            "统一身份服务未启用，请联系管理员",
            status=503,
            retryable=True,
        )
    base = settings.nexusflow_base_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT_S) as client:
            return await client.request(
                method,
                base + path,
                json=payload,
                headers=_upstream_headers(access_token),
            )
    except httpx.HTTPError as exc:
        logger.warning("nf_auth.upstream_failed path=%s error=%s", path, type(exc).__name__)
        raise _unavailable() from exc


async def validate_access_token(raw: str) -> bool:
    """Re-check an access token against the unified identity service.

    Local signature verification cannot observe password-version changes or
    account disabling. ``GET /v1/me`` runs the same gateway checks (active
    account + current ``pwd_v``) and keeps the identity source authoritative.
    """
    response = await _request("GET", "/v1/me", access_token=raw)
    if response.status_code == 200:
        return True
    if response.status_code in (401, 403):
        return False
    raise _unavailable()


async def login(email: str, password: str) -> dict[str, Any]:
    """邮箱登录：NexusFlow 的 username 命中 `lower(username)`，导入时以邮箱为用户名。"""
    response = await _request(
        "POST",
        "/v1/auth/login",
        payload={"tenant_id": TENANT_ID, "username": email, "password": password},
    )
    if response.status_code == 401:
        raise AppError(AUTH_INVALID, "邮箱或密码不正确", status=401)
    if response.status_code == 403:
        raise AppError(AUTH_DISABLED, "账号已被停用，请联系管理员", status=403)
    if response.status_code == 429:
        raise AppError(
            AUTH_RATE_LIMITED,
            "登录尝试过于频繁，请稍后再试",
            status=429,
            retryable=True,
        )
    if response.status_code >= 400:
        raise _unavailable()
    return _json_body(response)


async def refresh(refresh_token: str) -> dict[str, Any]:
    response = await _request(
        "POST", "/v1/auth/refresh", payload={"refresh_token": refresh_token}
    )
    if response.status_code in (401, 403):
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    if response.status_code >= 400:
        raise _unavailable()
    return _json_body(response)


async def logout(access_token: str, refresh_token: str = "") -> None:
    """登出：吊销 access（网关按 Bearer 拉黑），并把 refresh 一并交给上游吊销。"""
    payload = {"refresh_token": refresh_token} if refresh_token else {}
    response = await _request("POST", "/v1/auth/logout", payload=payload, access_token=access_token)
    if response.status_code >= 400:
        raise _unavailable()


async def change_password(access_token: str, old_password: str, new_password: str) -> None:
    response = await _request(
        "POST",
        "/v1/auth/change-password",
        payload={"old_password": old_password, "new_password": new_password},
        access_token=access_token,
    )
    if response.status_code == 400:
        raise AppError(
            PASSWORD_INVALID,
            "当前密码不正确，或新密码不符合要求",
            status=400,
        )
    if response.status_code == 401:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    if response.status_code == 403:
        raise AppError(AUTH_DISABLED, "账号已被停用，请联系管理员", status=403)
    if response.status_code >= 400:
        raise _unavailable()


def _json_body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as exc:
        raise _unavailable() from exc
    if not isinstance(body, dict):
        raise _unavailable()
    return body
