"""身份与会话路由（9 端点，从 main.py 拆出）。

单机回环 + 轻量令牌（无密码、不设防——只听回环）。v2.0 账号角色地基。
- /auth/session|guest  发访客令牌（只读）
- /auth/login|logout|register|password  口令与会话
- /auth/whoami|users|set_role  身份回显 / 账号管理

_allow_self_register helper 只在本域用，随路由搬。共享符号（_accounts /
_current_identity / _is_local / require_role / ROLE_* / LOCAL_ACCOUNT /
_GUEST_TTL_MS / DEFAULT_SESSION_TTL_MS / _now_ms）走 api. 前缀保住 monkeypatch。
"""
from __future__ import annotations

import os
import secrets
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from services.api import _app_ctx as api

router = APIRouter()


class AuthSessionRequest(BaseModel):
    label: str = ""            # 人类可读的来源标签（浏览器 / 设备名），仅作展示
    account_id: str = ""       # 可选：显式指定账户；缺省由服务端生成


class SetRoleRequest(BaseModel):
    account_id: str
    role: str                      # guest | user | admin


class LoginRequest(BaseModel):
    account_id: str
    password: str = ""


class RegisterRequest(BaseModel):
    account_id: str
    password: str = ""
    role: str = api.ROLE_USER
    label: str = ""


class PasswordRequest(BaseModel):
    old_password: str = ""
    new_password: str


def _allow_self_register() -> bool:
    """开放自注册的开关。默认关：账号只能由管理员创建（局域网暴露前必须如此）。"""
    return os.environ.get("LDT_ALLOW_REGISTRATION", "").strip().lower() in (
        "1", "true", "yes", "on")


@router.post("/auth/session")
def auth_session(req: AuthSessionRequest | None = None) -> dict[str, Any]:
    """发访客会话令牌（无密码，只用于来源分桶与只读体验）。拿到的角色恒为 guest。"""
    label = (req.label.strip() if req and req.label else "")
    account = (req.account_id.strip() if req and req.account_id else "")
    if not account:
        account = f"acc-{secrets.token_hex(4)}"
    if account == api.LOCAL_ACCOUNT:
        raise HTTPException(status_code=400, detail="local 是本机保留账户，不能领取令牌")
    store = api._accounts()
    if store.get(account) is None:
        store.create(account, role=api.ROLE_GUEST, label=label)
    if store.has_password(account):
        raise HTTPException(status_code=403, detail="该账号已设口令，请改用 /auth/login")
    token = store.open_session(account, ttl_ms=api._GUEST_TTL_MS)
    return {"ok": True, "token": token, "account_id": account,
            "role": store.get_role(account), "label": label,
            "issued_ms": api._now_ms(), "expires_ms": api._now_ms() + api._GUEST_TTL_MS,
            "note": "访客令牌，只读；要 user/admin 权限请登录。会话落库，登出即吊销"}


@router.get("/auth/whoami")
def auth_whoami(request: Request) -> dict[str, Any]:
    """回显当前请求的来源身份（账户 + 角色），带不带令牌都合法。公开端点。"""
    token = request.headers.get("X-Session-Token", "").strip()
    account, role = api._current_identity(request)
    return {"account_id": account, "role": role,
            "source": "local" if api._is_local(request) else "remote",
            "authenticated": token != "" and account not in (api.LOCAL_ACCOUNT, "unknown"),
            "has_token": token != "",
            "token_valid": token != "" and account != "unknown"}


@router.get("/auth/users")
def auth_users(request: Request) -> dict[str, Any]:
    """列出全部账号（admin）。"""
    api.require_role(request, api.ROLE_ADMIN)
    accs = api._accounts().list_accounts()
    return {"users": accs, "count": len(accs)}


@router.post("/auth/set_role")
def auth_set_role(req: SetRoleRequest, request: Request) -> dict[str, Any]:
    """分配角色（admin）。local 不能降权（防自锁）。"""
    operator, _ = api.require_role(request, api.ROLE_ADMIN)
    account_id = (req.account_id or "").strip()
    if not account_id:
        raise HTTPException(status_code=400, detail="account_id 不能为空")
    try:
        role = req.role.strip().lower()
        store = api._accounts()
        if store.get(account_id) is None:
            store.create(account_id, role=role)
        else:
            store.set_role(account_id, role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    out = api._accounts().get(account_id)
    return {"ok": True, "operator": operator, "account": out}


@router.post("/auth/login")
def auth_login(req: LoginRequest) -> dict[str, Any]:
    """账号 + 口令 → 会话令牌（落库，默认 7 天）。公开端点，失败文案统一。"""
    account = (req.account_id or "").strip()
    store = api._accounts()
    if not account or not req.password:
        raise HTTPException(status_code=400, detail="account_id 与 password 必填")
    if not store.check_password(account, req.password):
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    token = store.open_session(account, ttl_ms=api.DEFAULT_SESSION_TTL_MS)
    return {"ok": True, "token": token, "account_id": account,
            "role": store.get_role(account), "issued_ms": api._now_ms(),
            "expires_ms": api._now_ms() + api.DEFAULT_SESSION_TTL_MS}


@router.post("/auth/guest")
def auth_guest(req: AuthSessionRequest | None = None) -> dict[str, Any]:
    """发访客令牌（无口令，12 小时有效）：能看能听，不能写。每次全新 guest 账号。"""
    label = (req.label.strip() if req and req.label else "")
    account = f"guest-{secrets.token_hex(4)}"
    store = api._accounts()
    store.create(account, role=api.ROLE_GUEST, label=label)
    token = store.open_session(account, ttl_ms=api._GUEST_TTL_MS)
    return {"ok": True, "token": token, "account_id": account, "role": api.ROLE_GUEST,
            "label": label, "issued_ms": api._now_ms(),
            "expires_ms": api._now_ms() + api._GUEST_TTL_MS}


@router.post("/auth/logout")
def auth_logout(request: Request) -> dict[str, Any]:
    """登出：吊销当前令牌（落库，重启不掉）。重复调用幂等。"""
    token = request.headers.get("X-Session-Token", "").strip()
    revoked = api._accounts().revoke_session(token) if token else False
    return {"ok": True, "revoked": revoked}


@router.post("/auth/register")
def auth_register(req: RegisterRequest, request: Request) -> dict[str, Any]:
    """注册账号。默认只有管理员能建；LDT_ALLOW_REGISTRATION=1 时允许自注册（强制 user）。"""
    store = api._accounts()
    if _allow_self_register():
        operator, role = "self", api.ROLE_USER
    else:
        operator, _ = api.require_role(request, api.ROLE_ADMIN)
        role = (req.role or api.ROLE_USER).strip().lower()
    account = (req.account_id or "").strip()
    if not account:
        raise HTTPException(status_code=400, detail="account_id 不能为空")
    if account == api.LOCAL_ACCOUNT or account.startswith("guest-"):
        raise HTTPException(status_code=400, detail="该前缀为系统保留，不能注册")
    if len(req.password or "") < 6:
        raise HTTPException(status_code=400, detail="口令至少 6 位")
    if store.get(account) is not None:
        raise HTTPException(status_code=409, detail="账号已存在")
    try:
        store.create(account, role=role, label=req.label, password=req.password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "operator": operator, "account": store.get(account)}


@router.post("/auth/password")
def auth_password(req: PasswordRequest, request: Request) -> dict[str, Any]:
    """改自己的口令。成功后吊销该账号全部会话（当前令牌也失效，需重新登录）。"""
    account, _role = api._current_identity(request)
    if account in (api.LOCAL_ACCOUNT, "unknown"):
        raise HTTPException(status_code=401,
                            detail="需要已登录的账号（local 无口令，访客无账号）")
    if len(req.new_password or "") < 6:
        raise HTTPException(status_code=400, detail="新口令至少 6 位")
    store = api._accounts()
    if not store.check_password(account, req.old_password):
        raise HTTPException(status_code=403, detail="原口令不正确")
    store.set_password(account, req.new_password)
    killed = store.revoke_all_sessions(account)
    return {"ok": True, "account_id": account, "revoked_sessions": killed,
            "note": "口令已更新，本令牌同时失效；请用新口令重新登录"}
