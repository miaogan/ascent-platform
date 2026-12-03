"""团队路由（3 端点，从 main.py 拆出）。

把有交集的人格放一组，允许他们有「团队共同经历」的共享记忆。team_id 是独立
第三维度，与 persona_id / shareable 正交。成员登记在独立 teams.json，单团队归属。

拆分约定见 routers/__init__.py：共享符号一律走 ``api.`` 前缀以保住 monkeypatch。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


@router.get("/team/list")
def team_list(request: Request) -> dict[str, Any]:
    """列出全部团队。

    RBAC：公开端点（guest 可看），但**脱敏**——guest 只看到 `{team_id: 成员数}`，
    不含成员明细；admin 可看成员清单。
    """
    api._load_state()
    from libs import personas as _ps
    _account, role = api._current_identity(request)
    teams = _ps.list_teams()
    if role == api.ROLE_ADMIN:
        return {"teams": teams, "count": len(teams),
                "sizes": {tid: len(m) for tid, m in teams.items()}}
    # guest/user：脱敏版（只 id + 规模）
    return {"teams": {tid: len(m) for tid, m in teams.items()},
            "count": len(teams)}


@router.post("/team/create")
def team_create(req: api.TeamCreateRequest, request: Request) -> dict[str, Any]:
    """建空团队（admin，幂等）。成员随后用 /team/assign 逐个加入。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    from libs.personas import TeamError
    try:
        out = _ps.create_team(req.team_id)
    except TeamError as e:
        raise HTTPException(status_code=400, detail=str(e))
    api.log.info("已建团队 → %s", req.team_id)
    return {"ok": True, **out}


@router.post("/team/assign")
def team_assign(req: api.TeamAssignRequest, request: Request) -> dict[str, Any]:
    """把人格加入团队（admin）。单团队约束：已属别团队自动移出旧队。

    人格档案须已存在（先用 /persona POST 或 /ascend/apply 塑造），团队不存在
    自动建。返回含 moved_from（被移出的旧团队，无则 null）。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    from libs.personas import TeamError
    try:
        out = _ps.assign_member(req.team_id, req.persona_id)
    except TeamError as e:
        # 人格档案不存在属「目标缺失」→ 404；其余（id 非法等）→ 400
        code = 404 if "不存在" in str(e) else 400
        raise HTTPException(status_code=code, detail=str(e))
    api.log.info("团队归属：%s → %s（移出旧队：%s）",
                 req.persona_id, req.team_id, out.get("moved_from"))
    return {"ok": True, **out}
