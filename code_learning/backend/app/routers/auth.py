"""r23 认证与用户设置路由：登录 / 登出 / 当前用户 / AI Key / 改密。

`AUTH_MODE != local` 时登录 / 刷新 / 登出 / 改密代理到 NexusFlow，浏览器只持有
HttpOnly Cookie（`nf_at` / `nf_rt`）；本地 `sc_session` 仅在 local 档或 dual 回退时使用。
"""

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response

from app.core import nf_auth, repository
from app.core.auth import (
    COOKIE_NAME,
    clear_session_cookie,
    hash_password,
    new_session_token,
    normalize_email,
    password_error,
    session_expiry,
    set_session_cookie,
    token_digest,
    verify_password,
)
from app.core.config import get_settings
from app.core.errors import (
    AUTH_DISABLED,
    AUTH_INVALID,
    AUTH_RATE_LIMITED,
    AUTH_REQUIRED,
    AUTH_UNAVAILABLE,
    FORBIDDEN,
    NOT_IMPLEMENTED,
    PASSWORD_INVALID,
    VALIDATION_ERROR,
    AppError,
)
from app.deps import CurrentUser, profile_for_principal
from app.schemas import (
    AiSettingsRequest,
    AiTestRequest,
    AiTestResult,
    LoginRequest,
    MeResponse,
    PasswordChangeRequest,
)
from app.services import login_guard
from app.services.ai import user_ai

logger = logging.getLogger("app.auth")

router = APIRouter(prefix="/api", tags=["auth"])


def _me(user: dict[str, object]) -> MeResponse:
    used, limit = user_ai.quota_of(user)
    role = str(user["role"])
    raw_permissions = user.get("permissions")
    permissions = (
        [str(item) for item in raw_permissions]
        if isinstance(raw_permissions, list)
        else []
    )
    if role == "admin" and "*" not in permissions:
        permissions = ["*"]
    is_admin = "*" in permissions or role == "admin"
    return MeResponse(
        id=str(user["id"]),
        email=str(user["email"]),
        display_name=str(user["display_name"]),
        role=role,
        permissions=permissions,
        is_admin=is_admin,
        key_mode=str(user["key_mode"]),  # type: ignore[arg-type]
        ai_capability=user_ai.capability_of(user),
        ai_base_url=str(user.get("ai_base_url") or ""),
        ai_model=str(user.get("ai_model") or ""),
        ai_json_mode=str(user.get("ai_json_mode") or "json_object"),
        ai_masked_key=user_ai.masked_key(str(user.get("ai_api_key_enc") or "")),
        ai_updated_at=str(user.get("ai_updated_at") or ""),
        ai_quota_used=used,
        ai_quota_limit=limit,
        nexusflow_enabled=get_settings().nexusflow_enabled,
    )


def _local_login(email: str, payload: LoginRequest, response: Response) -> MeResponse:
    user = repository.get_user_by_email(email)
    if user is None or not verify_password(payload.password, str(user["password_hash"])):
        login_guard.register_failure(email)
        raise AppError(AUTH_INVALID, "邮箱或密码不正确", status=401)
    if user["disabled"]:
        raise AppError(AUTH_DISABLED, "账号已被停用，请联系管理员", status=403)
    login_guard.clear(email)
    raw, digest = new_session_token()
    repository.create_session(
        token_hash=digest, user_id=str(user["id"]), expires_at=session_expiry()
    )
    set_session_cookie(response, raw)
    return _me(user)


def _jwt_login_response(data: dict[str, object], response: Response) -> MeResponse:
    """把 NexusFlow 的令牌对落成 HttpOnly Cookie，并回填现有 `MeResponse`。"""
    access = str(data.get("access_token") or "")
    refresh = str(data.get("refresh_token") or "")
    if not access:
        raise AppError(
            AUTH_UNAVAILABLE, "统一身份服务返回异常，请稍后重试", status=503, retryable=True
        )
    try:
        # 自校验一次：JWT_SECRET / 租户 / claims 任一对不上都要在登录时就暴露。
        principal = nf_auth.verify_token(access)
    except nf_auth.TokenError as exc:
        logger.error("auth.jwt_self_check_failed error=%s", type(exc).__name__)
        raise AppError(
            AUTH_UNAVAILABLE, "统一身份配置不一致，请联系管理员", status=503, retryable=True
        ) from exc
    expires_in = data.get("expires_in")
    max_age = int(expires_in) if isinstance(expires_in, (int, float)) else 900
    nf_auth.set_access_cookie(response, access, max_age)
    if refresh:
        nf_auth.set_refresh_cookie(response, refresh)
    return _me(profile_for_principal(principal))


@router.post("/auth/login", response_model=MeResponse, summary="登录")
async def login(payload: LoginRequest, response: Response) -> MeResponse:
    email = normalize_email(payload.email)
    wait_seconds = login_guard.retry_after(email)
    if wait_seconds > 0:
        minutes = (wait_seconds + 59) // 60
        raise AppError(
            AUTH_RATE_LIMITED,
            f"登录尝试过于频繁，请约 {minutes} 分钟后再试",
            status=429,
            retryable=True,
        )
    settings = get_settings()
    if settings.auth_mode != "local" and settings.nexusflow_enabled:
        try:
            data = await nf_auth.login(email, payload.password)
        except AppError as exc:
            # dual 仅用于迁移窗口：统一身份不认这个账号时，仍允许本地会话登录。
            if settings.auth_mode == "dual" and exc.code in (AUTH_INVALID, AUTH_DISABLED):
                return _local_login(email, payload, response)
            if exc.code == AUTH_INVALID:
                login_guard.register_failure(email)
            raise
        login_guard.clear(email)
        return _jwt_login_response(data, response)
    if settings.auth_mode == "jwt":
        raise AppError(
            AUTH_UNAVAILABLE, "统一身份服务未启用，请联系管理员", status=503, retryable=True
        )
    return _local_login(email, payload, response)


@router.post("/auth/refresh", response_model=MeResponse, summary="刷新登录态")
async def refresh(request: Request, response: Response) -> MeResponse:
    settings = get_settings()
    if settings.auth_mode == "local" or not settings.nexusflow_enabled:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    raw = request.cookies.get(nf_auth.REFRESH_COOKIE, "")
    if not raw:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    try:
        data = await nf_auth.refresh(raw)
    except AppError:
        nf_auth.clear_auth_cookies(response)
        raise
    return _jwt_login_response(data, response)


@router.post("/auth/logout", status_code=204, summary="退出登录")
async def logout(request: Request, response: Response) -> Response:
    settings = get_settings()
    access = nf_auth.token_from_request(request)
    if access and settings.auth_mode != "local":
        try:
            await nf_auth.logout(access, request.cookies.get(nf_auth.REFRESH_COOKIE, ""))
        except AppError as exc:
            # 登出必须幂等：上游不可达也要清掉本地 Cookie，避免会话卡死。
            logger.warning("auth.logout_upstream_failed code=%s", exc.code)
    raw = request.cookies.get(COOKIE_NAME, "")
    if raw:
        repository.delete_session(token_digest(raw))
    nf_auth.clear_auth_cookies(response)
    clear_session_cookie(response)
    response.status_code = 204
    return response


@router.post("/auth/change-password", status_code=204, summary="修改密码（统一身份）")
async def change_password_nexusflow(
    payload: PasswordChangeRequest,
    request: Request,
    response: Response,
    _user: CurrentUser,
) -> Response:
    """代理 NexusFlow 改密；成功后清 Cookie 强制重新登录（旧令牌已全部失效）。"""
    settings = get_settings()
    if settings.auth_mode == "local" or not settings.nexusflow_enabled:
        raise AppError(NOT_IMPLEMENTED, "统一身份未启用，请使用本地改密接口", status=501)
    access = nf_auth.token_from_request(request)
    if not access:
        raise AppError(AUTH_REQUIRED, "请先登录后再使用", status=401)
    await nf_auth.change_password(access, payload.old_password, payload.new_password)
    nf_auth.clear_auth_cookies(response)
    response.status_code = 204
    return response


@router.api_route(
    "/internal/admin-gate",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    status_code=204,
    include_in_schema=False,
)
def admin_gate(request: Request) -> Response:
    """Nginx `auth_request` 专用：仅 `*` 权限返回 204，其余一律 403。

    Nginx 的鉴权子请求会保留原始方法（控制台的 POST/PATCH 也需要通过），
    所以这里不限定 GET —— 它只检查身份，不读取请求体。

    失败返回 403 而不是 404：`auth_request` 只把 401/403 当作「拒绝」并交给
    `error_page` 处理，其它状态码（含 404）会被 Nginx 直接改写成 500。
    入口隐藏由前端 Nginx 的 `error_page 403 =404` 完成，对外仍是 404。
    """
    def deny() -> AppError:
        return AppError(FORBIDDEN, "请求的资源不存在", status=403)

    settings = get_settings()
    if settings.auth_mode == "local" or not settings.nexusflow_enabled:
        raise deny()
    raw = nf_auth.token_from_request(request)
    if not raw:
        raise deny()
    try:
        principal = nf_auth.verify_token(raw)
    except nf_auth.TokenError:
        raise deny() from None
    if nf_auth.is_revoked(principal.jti) is not False:
        raise deny()
    if not principal.has_permission("*"):
        raise deny()
    return Response(status_code=204)


@router.get("/me", response_model=MeResponse, summary="当前用户")
def me(user: CurrentUser) -> MeResponse:
    return _me(user)


@router.put("/me/ai", response_model=MeResponse, summary="保存自带 AI Key")
def save_ai_settings(payload: AiSettingsRequest, user: CurrentUser) -> MeResponse:
    base_url, model, json_mode = user_ai.normalize_ai_settings(
        base_url=payload.base_url,
        model=payload.model,
        api_key=payload.api_key,
        json_mode=payload.json_mode,
    )
    api_key = payload.api_key.strip()
    if api_key:
        encrypted = user_ai.encrypt_key(api_key)
        #: 填了自己的 Key 即自动切到 `own`：自己的 Key 不受内置 Key 的能力分级限制。
        repository.update_user_key_mode(str(user["id"]), user_ai.KEY_MODE_OWN)
    else:
        encrypted = str(user.get("ai_api_key_enc") or "")
        if not encrypted:
            raise AppError(VALIDATION_ERROR, "请填写 API Key", status=422)
    repository.update_user_ai(
        str(user["id"]),
        base_url=base_url,
        model=model,
        api_key_enc=encrypted,
        json_mode=json_mode,
        updated_at=datetime.now(UTC).isoformat(),
    )
    refreshed = repository.get_user_by_id(str(user["id"]))
    if refreshed is None:
        raise AppError(AUTH_INVALID, "用户不存在，请重新登录", status=401)
    return _me(refreshed)


@router.delete("/me/ai", response_model=MeResponse, summary="清除自带 AI Key")
def clear_ai_settings(user: CurrentUser) -> MeResponse:
    """清除已保存的 Key（保留 Base URL / 模型）：能力降为 `none`，高消耗场景随即不可用。"""
    repository.clear_user_ai_key(str(user["id"]))
    refreshed = repository.get_user_by_id(str(user["id"]))
    if refreshed is None:
        raise AppError(AUTH_INVALID, "用户不存在，请重新登录", status=401)
    return _me(refreshed)


@router.post("/me/ai/test", response_model=AiTestResult, summary="测试 AI 连接")
async def test_ai(payload: AiTestRequest, user: CurrentUser) -> AiTestResult:
    base_url = payload.base_url.strip() or str(user.get("ai_base_url") or "")
    model = payload.model.strip() or str(user.get("ai_model") or "")
    json_mode = payload.json_mode or str(user.get("ai_json_mode") or "json_object")
    ok, message = await user_ai.test_connection(
        base_url=base_url,
        model=model,
        api_key=payload.api_key,
        json_mode=json_mode,
        stored_key=str(user.get("ai_api_key_enc") or ""),
    )
    return AiTestResult(ok=ok, message=message)


@router.patch("/me/password", status_code=204, summary="修改密码")
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    response: Response,
    user: CurrentUser,
) -> Response:
    reason = password_error(payload.new_password)
    if reason:
        raise AppError(VALIDATION_ERROR, reason, status=422)
    settings = get_settings()
    if settings.auth_mode != "local" and settings.nexusflow_enabled:
        # 统一身份下密码由 NexusFlow 权威管理：设置页的改密表单也走这里，
        # 后端代理上游并清 Cookie —— 旧令牌因 pwd_v 变化立即失效，必须重新登录。
        access = nf_auth.token_from_request(request)
        if not access:
            raise AppError(AUTH_REQUIRED, "请先登录后再使用", status=401)
        await nf_auth.change_password(access, payload.old_password, payload.new_password)
        nf_auth.clear_auth_cookies(response)
        response.status_code = 204
        return response
    if not verify_password(payload.old_password, str(user["password_hash"])):
        raise AppError(PASSWORD_INVALID, "当前密码不正确", status=400)
    repository.update_user_password(str(user["id"]), hash_password(payload.new_password))
    # 当前这台设备保持登录，其他设备上已发出的会话立即失效。
    raw = request.cookies.get(COOKIE_NAME, "")
    if raw:
        repository.delete_other_sessions(str(user["id"]), token_digest(raw))
    response.status_code = 204
    return response
