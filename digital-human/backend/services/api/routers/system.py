"""系统域路由：人格快照/回退、每日归档、急停、明天沙箱（三备份容灾批 2-4）。

这一段的 helper（``_kill_switch_tripped`` / ``_sandbox_cloud_chat``）与请求模型
留在 main.py：前者是写路径闸口，后者读全局 config。router 经 ``api.`` 运行时
代理访问，兼容 monkeypatch 与多种加载路径。
"""
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


# ------------------------------------------------ 快照/回退（三备份容灾 · 批 2）
@router.get("/persona/snapshots")
def persona_snapshots(persona_id: str | None = None,
                      request: Request = None) -> dict[str, Any]:
    """列锚点快照（新→旧）。admin 全量；guest/user 脱敏（只 id/persona/时间/行数）。"""
    api._load_state()
    from libs import backup as _bk
    role = api.ROLE_GUEST
    if request is not None:
        _account, role = api._current_identity(request)
    snaps = _bk.list_snapshots(persona_id)
    if role == api.ROLE_ADMIN:
        return {"snapshots": snaps, "count": len(snaps)}
    cards = [{"snapshot_id": s.get("snapshot_id"), "persona_id": s.get("persona_id"),
              "created_at": s.get("created_at"), "rows": s.get("rows")}
             for s in snaps]
    return {"snapshots": cards, "count": len(cards)}


@router.post("/persona/snapshots")
def persona_snapshot_create(req: api.SnapshotCreateRequest,
                            request: Request) -> dict[str, Any]:
    """手动打快照（admin）。建议在改人格 / 升级 prompt / 开自主循环前打一发。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import backup as _bk
    try:
        meta = _bk.create_snapshot(req.persona_id, api._mem(), note=req.note)
    except _bk.SnapshotError as e:
        raise HTTPException(status_code=400, detail=str(e))
    api.log.info("已打快照: %s (persona=%s)", meta["snapshot_id"], meta["persona_id"])
    return {"ok": True, "snapshot": meta}


@router.post("/persona/rollback")
def persona_rollback(req: api.RollbackRequest, request: Request) -> dict[str, Any]:
    """完整回退（admin）：人格+记忆整份退回指定快照。回退动作本身进审计链。

    完整回退不做细粒度（用户拍板）——暴走场景下「简单可靠」优先。
    快照永不删除，可反复回退；回退后记忆库 embedding 按恢复文本重算。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import backup as _bk
    try:
        out = _bk.restore_snapshot(req.snapshot_id, api._mem())
    except _bk.SnapshotError as e:
        raise HTTPException(status_code=400, detail=str(e))
    api.log.warning("完整回退执行: snapshot=%s persona=%s rows=%s",
                    req.snapshot_id, out["persona_id"], out["memory_restored"])
    return {"ok": True, **out}


@router.post("/system/archive-daily")
def system_archive_daily(request: Request) -> dict[str, Any]:
    """每日归档：today → yesterday 固化（admin；也可由外部定时器/启动检查触发）。

    semantic 同键 upsert（最新值覆盖）；episodic 按上次归档水位增量复制，幂等。
    tomorrow 沙箱档永不参与归档（流转律 1）。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    out = api._mem().archive_today_to_yesterday()
    api.log.info("每日归档完成: +%s epi / +%s sem (水位 %s)",
                 out["episodic"], out["semantic"], out["watermark"])
    return {"ok": True, **out}


# ------------------------------------------------ 急停（三备份容灾 · 批 3）
@router.post("/system/kill-switch")
def system_kill_switch(req: api.KillSwitchRequest, request: Request) -> dict[str, Any]:
    """全局急停（admin）：一键把所有自主人格压回 yesterday 只读档、拒绝自主写。

    急停管「人格能不能自主行动」（写能力/主动消息全停），红线管「输出内容合不
    合法」——两闸正交。进程级状态不持久化，重启即复位（env 隔离仍在，锚点不丢）。
    连续红线命中达阈值（10 分钟窗口 5 次）也会自动熔断，reason=auto:<类别>xN。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import redline as _rl
    ks = _rl.kill_switch()
    action = (req.action or "status").strip().lower()
    if action == "trip":
        st = ks.trip(req.reason or "manual")
        api.log.warning("急停拉闸: reason=%s", st["reason"])
    elif action == "reset":
        st = ks.reset()
        api.log.info("急停复位（管理员确认处理）")
    elif action == "status":
        st = ks.status()
    else:
        raise HTTPException(status_code=400,
                            detail=f"未知 action {action!r}（trip/reset/status）")
    return {"ok": True, "kill_switch": st,
            "redline_stats": _rl.redline_filter().stats(),
            "note": "急停=人格只读降级；内容红线独立生效（两闸正交）。重启自动复位。"}


# ------------------------------------------------ 明天沙箱（三备份容灾 · 批 4）
@router.get("/system/sandbox/reviewer")
def sandbox_reviewer_get(request: Request) -> dict[str, Any]:
    """审核器人格状态：档案是否就位 + 内置档案原文（user+ 可读，给前端预览）。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    from libs import sandbox as _sb
    from libs import personas as _ps
    installed = _sb.REVIEWER_ID in _ps.list_personas()
    return {"reviewer_id": _sb.REVIEWER_ID, "installed": installed,
            "builtin_yaml": _sb.reviewer_persona_yaml()}


@router.post("/system/sandbox/reviewer/install")
def sandbox_reviewer_install(request: Request) -> dict[str, Any]:
    """灌审核器人格（admin，幂等）：已存在不覆盖——覆盖=审核器自我修改须人工审。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import sandbox as _sb
    created = _sb.ensure_reviewer_persona()
    api.log.info("审核器人格 ensure: created=%s", created)
    return {"ok": True, "reviewer_id": _sb.REVIEWER_ID, "created": created,
            "note": "" if created else "已存在，未覆盖（覆盖审核器档案须人工审）"}


@router.get("/system/sandbox/draft")
def sandbox_draft_get(persona_id: str, request: Request) -> dict[str, Any]:
    """读明天档草案（user+）：draft_yaml + 待审提案摘要。

    admin 另带 today_yaml（今天档六段全文）：提案编辑要以它做底稿，否则前端
    只能让管理员凭空手写整份 YAML——diff 也全是噪声。user 不返回（人格原文
    属管理级信息，与 GET /persona 的脱敏口径一致）。
    """
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    from libs import sandbox as _sb
    _account, role = api._current_identity(request)
    draft = _sb.read_draft(persona_id)
    proposals = _sb.list_proposals(persona_id=persona_id)
    today_yaml = None
    if role == api.ROLE_ADMIN:
        try:
            today_yaml = _sb.current_persona_yaml(persona_id)
        except Exception:                               # noqa: BLE001
            today_yaml = None                           # 人格缺失不阻塞草案读取
    return {"persona_id": persona_id, "has_draft": draft is not None,
            "draft_yaml": draft, "today_yaml": today_yaml,
            "proposals": proposals}


@router.get("/system/sandbox/proposals")
def sandbox_proposals_list(request: Request, persona_id: str | None = None,
                           status: str | None = None) -> dict[str, Any]:
    """列提案（新→旧，轻量不含 yaml 全文）。user+ 可读——审阅是安全相关动作。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    from libs import sandbox as _sb
    items = _sb.list_proposals(persona_id=persona_id, status=status)
    return {"proposals": items, "count": len(items)}


@router.get("/system/sandbox/proposals/{proposal_id}")
def sandbox_proposal_get(proposal_id: str, persona_id: str,
                         request: Request) -> dict[str, Any]:
    """读单个提案全文（含 diff/new_yaml/审核记录）。user+。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    from libs import sandbox as _sb
    try:
        prop = _sb.load_proposal(proposal_id, persona_id)
    except _sb.SandboxError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return prop


@router.post("/system/sandbox/propose")
def sandbox_propose(req: api.SandboxProposeRequest,
                    request: Request) -> dict[str, Any]:
    """提交明天档修改提案（admin）：安全校验 → 更新草案 → diff 留痕 → 自动预审。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import sandbox as _sb
    account, _role = api._current_identity(request)
    try:
        prop = _sb.propose_change(req.persona_id, req.new_yaml, reason=req.reason,
                                  proposer=account)
    except _sb.SandboxError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit = None
    if req.auto_review:
        try:
            prop = _sb.auto_review(prop["proposal_id"], req.persona_id,
                                   chat=api._sandbox_cloud_chat())
            audit = prop.get("auto_review")
        except _sb.SandboxError as e:
            raise HTTPException(status_code=400, detail=str(e))
    api.log.info("明天档提案: %s persona=%s status=%s",
                 prop["proposal_id"], req.persona_id, prop["status"])
    return {"ok": True, "proposal": prop, "auto_review": audit}


@router.post("/system/sandbox/decide")
def sandbox_decide(req: api.SandboxDecideRequest,
                   request: Request) -> dict[str, Any]:
    """人工终审（admin）：promote 晋级进今天档（先自动打快照锚点）/ reject / discard。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import sandbox as _sb
    account, _role = api._current_identity(request)
    try:
        out = _sb.decide_proposal(req.proposal_id, req.persona_id, req.action,
                                  approver=account, note=req.note,
                                  memory_store=api._mem())
    except _sb.SandboxError as e:
        raise HTTPException(status_code=400, detail=str(e))
    api.log.warning("明天档终审: %s %s by %s -> %s%s",
                    req.proposal_id, req.action, account,
                    out["proposal"]["status"],
                    f" snapshot={out['snapshot']['snapshot_id']}"
                    if out.get("snapshot") else "")
    return {"ok": True, **out}


@router.post("/system/sandbox/chat")
def sandbox_chat_api(req: api.SandboxChatRequest,
                     request: Request) -> dict[str, Any]:
    """沙箱对话（admin）：与明天档人格隔离对谈。

    云端推理（无云端配置报 503，不回退本地——8GB 不为沙箱买单）；
    记忆读写锁 tomorrow 档；回复不进 hub/TTS/广播。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import sandbox as _sb
    chat = api._sandbox_cloud_chat()
    if chat is None:
        raise HTTPException(
            status_code=503,
            detail="明天档沙箱需要云端 API（dialogue.llm_chain/cloud_api_key）；"
                   "本地推理不为沙箱买单（设计文档 §7-⑤）")
    try:
        out = _sb.sandbox_chat(req.persona_id, req.text, chat=chat,
                               memory_store=api._mem())
    except _sb.SandboxError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, **out}
