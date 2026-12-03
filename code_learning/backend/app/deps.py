"""FastAPI 依赖：登录态解析与当前用户注入。

`current_user` **必须是 async**：sync 依赖跑在线程池，`ContextVar` 的写入不会回传到端点
所在的上下文，仓储层就拿不到当前用户 id 了。

认证按 `AUTH_MODE` 分三档（epic/blend 阶段 2）：

- `local`：只认本地 `sc_session`（现状，测试与单机行为零变化）；
- `jwt`：只认 NexusFlow 签发的 `nf_at` Cookie / Bearer；
- `dual`：JWT 优先，验签失败或无凭据时回退本地会话（仅迁移窗口）。
"""

import logging
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, Request

from app.core import nf_auth, repository
from app.core.auth import COOKIE_NAME, normalize_email, token_digest
from app.core.config import get_settings
from app.core.context import set_access_token, set_current_user_id
from app.core.errors import (
    AUTH_DISABLED,
    AUTH_REQUIRED,
    AUTH_UNAVAILABLE,
    PASSWORD_CHANGE_REQUIRED,
    AppError,
)

logger = logging.getLogger("app.auth")

#: 未改密时仍可访问的「方法 + 精确路径」白名单（其余一律 403）。
_PASSWORD_CHANGE_ALLOWED: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/auth/change-password"),
        # 设置页的改密表单走这个接口（统一身份下由后端代理到 NexusFlow）。
        ("PATCH", "/api/me/password"),
        ("POST", "/api/auth/logout"),
        ("GET", "/api/me"),
    }
)


def password_change_allowed(method: str, path: str) -> bool:
    return (method.upper(), path) in _PASSWORD_CHANGE_ALLOWED


def degraded_revocation_allowed(method: str, path: str) -> bool:
    """Read-only grace while the shared revocation store is unavailable.

    Logout stays reachable so an outage cannot trap a browser in a session it
    is trying to discard. Mutating business and credential endpoints fail
    closed; administrators never receive the grace path.
    """
    if method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return True
    return method.upper() == "POST" and path == "/api/auth/logout"


def synthetic_profile(principal: nf_auth.Principal) -> dict[str, Any]:
    """本地尚无对应资料时，用 JWT claims 拼一份满足 `MeResponse` 的最小档案。

    `id` 用 NexusFlow 的 user_id（身份收口后的权威 id）；AI Key 相关字段留空，
    用户首次保存自己的 Key 时由现有设置接口补齐。
    """
    email = principal.email
    display_name = email.split("@", 1)[0] if email else "学员"
    role = "admin" if principal.has_permission("*") else "member"
    return {
        "id": principal.user_id,
        "email": email,
        "password_hash": "",
        "display_name": display_name,
        "role": role,
        "permissions": list(principal.permissions),
        "key_mode": "own",
        "ai_base_url": "",
        "ai_model": "",
        "ai_api_key_enc": "",
        "ai_json_mode": "json_object",
        "ai_updated_at": "",
        "disabled": False,
        "created_at": "",
    }


def profile_for_principal(principal: nf_auth.Principal) -> dict[str, Any]:
    """按邮箱复用本地资料（显示名 / AI 设置 / 业务归属），否则回退合成档案。

    迁移窗口内本地 `users.id` 可能还是旧的 legacy id：只要邮箱能对上就继续用本地行，
    业务数据不会因为切换认证而「消失」；完成 3.4 的 id 重写后两边自然合一。
    """
    profile = None
    if principal.email:
        profile = repository.get_user_by_email(normalize_email(principal.email))
    if profile is None and principal.email:
        # 统一身份里新建、尚未跑本地迁移的账号：首次请求就地补一行本地档案，
        # 否则 AI Key / 设置这类写接口会因为「本地用户不存在」而 401。
        email = normalize_email(principal.email)
        repository.ensure_user(
            user_id=principal.user_id,
            email=email,
            password_hash="",
            display_name=email.split("@", 1)[0] if email else "学员",
            role="admin" if principal.has_permission("*") else "member",
            key_mode="own",
        )
        profile = repository.get_user_by_id(principal.user_id)
    if profile is None:
        return synthetic_profile(principal)
    if profile["disabled"]:
        raise AppError(AUTH_DISABLED, "账号已被停用，请联系管理员", status=403)
    # Authorization follows the current JWT, not the stale migration-era role
    # stored in the local profile row.
    current = dict(profile)
    current["role"] = "admin" if principal.has_permission("*") else "member"
    current["permissions"] = list(principal.permissions)
    return current


async def current_user(request: Request) -> dict[str, Any]:
    settings = get_settings()
    if settings.auth_mode in ("jwt", "dual"):
        raw = nf_auth.token_from_request(request)
        if raw:
            try:
                principal = nf_auth.verify_token(raw)
            except nf_auth.TokenError:
                if settings.auth_mode == "jwt":
                    raise AppError(
                        AUTH_REQUIRED, "登录已失效，请重新登录", status=401
                    ) from None
            else:
                if not await nf_auth.validate_access_token(raw):
                    raise AppError(
                        AUTH_REQUIRED, "登录已失效，请重新登录", status=401
                    )
                # 融合模式下模型调用复用本次请求的令牌（见 `user_ai.client_for`）。
                set_access_token(raw)
                return _principal_user(request, principal)
        elif settings.auth_mode == "jwt":
            raise AppError(AUTH_REQUIRED, "请先登录后再使用", status=401)
    return _local_user(request)


def _principal_user(request: Request, principal: nf_auth.Principal) -> dict[str, Any]:
    revoked = nf_auth.is_revoked(principal.jti)
    if revoked:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    if revoked is None:
        # 第 6 节降级口径：管理员与敏感入口 fail-closed，普通学员只读给予宽限。
        if principal.has_permission("*") or not degraded_revocation_allowed(
            request.method, request.url.path
        ):
            raise AppError(
                AUTH_UNAVAILABLE,
                "统一身份服务暂时不可用，请稍后重试",
                status=503,
                retryable=True,
            )
        logger.warning("auth.revocation_unknown user_id=%s", principal.user_id)
    if principal.must_change_password and not password_change_allowed(
        request.method, request.url.path
    ):
        raise AppError(
            PASSWORD_CHANGE_REQUIRED,
            "请先修改初始密码后再使用",
            status=403,
        )
    user = profile_for_principal(principal)
    set_current_user_id(str(user["id"]))
    return user


def _local_user(request: Request) -> dict[str, Any]:
    raw = request.cookies.get(COOKIE_NAME, "")
    if not raw:
        raise AppError(AUTH_REQUIRED, "请先登录后再使用", status=401)
    session = repository.get_session(token_digest(raw))
    if session is None:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    if session["expires_at"] <= datetime.now(UTC).isoformat():
        repository.delete_session(session["token_hash"])
        raise AppError(AUTH_REQUIRED, "登录已过期，请重新登录", status=401)
    user = repository.get_user_by_id(session["user_id"])
    if user is None:
        repository.delete_session(session["token_hash"])
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    if user["disabled"]:
        raise AppError(AUTH_DISABLED, "账号已被停用，请联系管理员", status=403)
    set_current_user_id(user["id"])
    return user


#: 路由签名统一写法：`user: CurrentUser`（避免 `Depends(...)` 出现在参数默认值里，ruff B008）。
CurrentUser = Annotated[dict[str, Any], Depends(current_user)]
