"""IP 集团队流水线路由（14 端点，从 main.py 拆出）。

「IP 工厂」流程：新建 IP 集 → 添加角色 → 逐角色补六段 → dry-run 校验
  → 一键灌库（persona.yaml + facts + 团队经历 + 挂团队） → 版本调整重灌 → 归档

RBAC：
  admin  全量 CRUD + validate + apply（灌库写全局共享人格，属系统侧）+ archive/delete
  user   CRUD 自己的 IP 集 + 加角色 + 补六段 + dry-run 校验（不能 apply）
  guest  完全不可见（一律 403；灌库后的成品人格走 /persona/list 脱敏公开）

拆分约定见 routers/__init__.py：共享符号一律走 ``api.`` 前缀以保住 monkeypatch。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from services.api import _app_ctx as api

router = APIRouter()


class IpProjectCreateRequest(BaseModel):
    name: str
    slug: str                       # 英文 slug，作 team_id/persona_id 前缀
    description: str = ""
    team_name: str = ""


class IpCharacterAddRequest(BaseModel):
    persona_id: str
    name: str
    role_desc: str = ""


class IpCharacterDraftRequest(BaseModel):
    identity: dict
    voice: dict
    values: list = []
    boundaries: dict
    profile_private: dict = {}
    profile_public: dict = {}
    facts: list[dict] = []


class IpCharacterLinkVoiceRequest(BaseModel):
    voice_model_id: str | None = None   # None 解除关联


class IpCharacterLinkAppearanceRequest(BaseModel):
    portrait_path: str | None = None    # None 解除关联


def _ip_project_dict(p) -> dict[str, Any]:
    return {
        "project_id": p.project_id, "account_id": p.account_id,
        "name": p.name, "slug": p.slug, "description": p.description,
        "state": p.state, "team_name": p.team_name,
        "shared_facts": p.shared_facts,
        "applied_at": p.applied_at.isoformat() if p.applied_at else None,
        "applied_by": p.applied_by, "apply_count": p.apply_count,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


def _ip_char_dict(c) -> dict[str, Any]:
    return {
        "char_id": c.char_id, "project_id": c.project_id,
        "persona_id": c.persona_id, "name": c.name, "role_desc": c.role_desc,
        "state": c.state,
        "identity": c.identity, "voice": c.voice, "values": c.values,
        "boundaries": c.boundaries,
        "profile_private": c.profile_private, "profile_public": c.profile_public,
        "facts": c.facts, "validation": c.validation,
        # 外在维度
        "voice_model_id": c.voice_model_id, "portrait_path": c.portrait_path,
        "readiness": api.ip_project_pg.readiness(c),
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


def _ip_get_visible(project_id: str, request: Request):
    """取 IP 集并做可见性校验。返回 (project, account, role)。

    - admin：任意
    - user：仅自己的
    - guest：一律 403
    """
    account, role = api.require_role(request, api.ROLE_USER)  # guest 直接 403
    p = api.ip_project_pg.get_project(project_id)
    if p is None:
        raise HTTPException(status_code=404, detail=f"IP 集 {project_id} 不存在")
    if role != api.ROLE_ADMIN and p.account_id != account:
        raise HTTPException(status_code=403, detail="只能看自己的 IP 集")
    return p, account, role


@router.post("/ip/project")
def ip_project_create(req: IpProjectCreateRequest, request: Request) -> dict[str, Any]:
    """新建 IP 集（壳）。user+（guest 不能建）。"""
    api._load_state()
    account, _role = api.require_role(request, api.ROLE_USER)
    try:
        p = api.ip_project_pg.create_project(account, req.name, req.slug,
                                             req.description, req.team_name)
    except api.ip_project_pg.IpProjectError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "project": _ip_project_dict(p)}


@router.get("/ip/project/list")
def ip_project_list(request: Request, state: str | None = None) -> dict[str, Any]:
    """列 IP 集。admin 全部；user 仅自己；guest 403。"""
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    try:
        projects = api.ip_project_pg.list_projects(
            account_id=None if role == api.ROLE_ADMIN else account, state=state)
    except Exception as e:                     # noqa: BLE001
        api.log.warning("IP 集列表读取失败（存储不可用）: %s", e)
        raise HTTPException(
            status_code=503,
            detail="存储暂不可用：PostgreSQL 未连接，请稍后重试")
    return {"ok": True, "projects": [_ip_project_dict(p) for p in projects],
            "role": role, "account_id": account}


@router.get("/ip/project/{project_id}")
def ip_project_get(project_id: str, request: Request) -> dict[str, Any]:
    """IP 集详情（含角色清单）。"""
    api._load_state()
    p, _account, _role = _ip_get_visible(project_id, request)
    chars = api.ip_project_pg.list_characters(project_id)
    return {"ok": True, "project": _ip_project_dict(p),
            "characters": [_ip_char_dict(c) for c in chars]}


@router.post("/ip/project/{project_id}/character")
def ip_character_add(project_id: str, req: IpCharacterAddRequest,
                     request: Request) -> dict[str, Any]:
    """往 IP 集加角色（名字+定位）。属主或 admin。"""
    api._load_state()
    p, _account, _role = _ip_get_visible(project_id, request)
    try:
        c = api.ip_project_pg.add_character(project_id, req.persona_id, req.name,
                                            req.role_desc, actor=_account)
    except api.ip_project_pg.IpProjectError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "character": _ip_char_dict(c),
            "project_state": api.ip_project_pg.get_project(project_id).state}


@router.post("/ip/character/{char_id}/draft")
def ip_character_draft(char_id: str, req: IpCharacterDraftRequest,
                       request: Request) -> dict[str, Any]:
    """补全角色六段草稿。属主或 admin。"""
    api._load_state()
    c = api.ip_project_pg.get_character(char_id)
    if c is None:
        raise HTTPException(status_code=404, detail=f"角色 {char_id} 不存在")
    _p, account, _role = _ip_get_visible(c.project_id, request)
    try:
        c2 = api.ip_project_pg.draft_character(
            char_id, account,
            identity=req.identity, voice=req.voice, values=req.values,
            boundaries=req.boundaries,
            profile_private=req.profile_private, profile_public=req.profile_public,
            facts=req.facts)
    except api.ip_project_pg.IpProjectError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "character": _ip_char_dict(c2)}


@router.post("/ip/character/{char_id}/link_voice")
def ip_character_link_voice(char_id: str, req: IpCharacterLinkVoiceRequest,
                            request: Request) -> dict[str, Any]:
    """关联音色模型（外在·声音）。仅 ready/published 可关联；属主或 admin。"""
    api._load_state()
    c = api.ip_project_pg.get_character(char_id)
    if c is None:
        raise HTTPException(status_code=404, detail=f"角色 {char_id} 不存在")
    _p, account, _role = _ip_get_visible(c.project_id, request)
    try:
        c2 = api.ip_project_pg.link_voice(char_id, req.voice_model_id, account)
    except api.ip_project_pg.IpProjectError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "character": _ip_char_dict(c2)}


@router.post("/ip/character/{char_id}/link_appearance")
def ip_character_link_appearance(char_id: str, req: IpCharacterLinkAppearanceRequest,
                                 request: Request) -> dict[str, Any]:
    """关联 Live2D 立绘（外在·外貌）。属主或 admin。"""
    api._load_state()
    c = api.ip_project_pg.get_character(char_id)
    if c is None:
        raise HTTPException(status_code=404, detail=f"角色 {char_id} 不存在")
    _p, account, _role = _ip_get_visible(c.project_id, request)
    try:
        c2 = api.ip_project_pg.link_appearance(char_id, req.portrait_path, account)
    except api.ip_project_pg.IpProjectError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "character": _ip_char_dict(c2)}


@router.post("/ip/project/{project_id}/validate")
def ip_project_validate(project_id: str, request: Request) -> dict[str, Any]:
    """对全部角色做 dry-run 安全校验（不落库）。属主或 admin。
    全过则 IP 集转 ready。"""
    api._load_state()
    _p, account, _role = _ip_get_visible(project_id, request)
    try:
        result = api.ip_project_pg.validate_project(project_id, account)
    except api.ip_project_pg.IpProjectError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {**result,
            "project_state": api.ip_project_pg.get_project(project_id).state}


@router.post("/ip/project/{project_id}/apply")
def ip_project_apply(project_id: str, request: Request) -> dict[str, Any]:
    """一键灌库（persona.yaml + facts + 团队经历 + 挂团队）。**仅 admin**。
    灌库写全局共享人格与团队，属系统侧审核动作，user 不能自己灌。"""
    api._load_state()
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    try:
        result = api.ip_project_pg.apply_project(project_id, account)
    except api.ip_project_pg.IpProjectNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (api.ip_project_pg.NotReadyToApply,
            api.ip_project_pg.InvalidStateTransition,
            api.ip_project_pg.IpProjectError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return result


@router.post("/ip/project/{project_id}/archive")
def ip_project_archive(project_id: str, request: Request) -> dict[str, Any]:
    """归档。属主或 admin。"""
    api._load_state()
    _p, account, _role = _ip_get_visible(project_id, request)
    try:
        p = api.ip_project_pg.archive_project(project_id, account)
    except api.ip_project_pg.IpProjectNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except api.ip_project_pg.InvalidStateTransition as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "project": _ip_project_dict(p)}


@router.delete("/ip/project/{project_id}")
def ip_project_delete(project_id: str, request: Request) -> dict[str, Any]:
    """硬删（级联删角色）。仅 archived 可删；属主或 admin。"""
    api._load_state()
    _p, account, _role = _ip_get_visible(project_id, request)
    try:
        api.ip_project_pg.delete_project(project_id, account)
    except api.ip_project_pg.IpProjectNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except api.ip_project_pg.InvalidStateTransition as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "project_id": project_id, "deleted": True}


@router.get("/ip/project/{project_id}/audit")
def ip_project_audit(project_id: str, request: Request,
                     limit: int = 50) -> dict[str, Any]:
    """IP 集操作历史（新→旧）。属主或 admin；guest 403。"""
    api._load_state()
    _p, _account, _role = _ip_get_visible(project_id, request)
    return {"ok": True, "project_id": project_id,
            "audit": api.ip_project_pg.list_audit(project_id, limit=limit)}
