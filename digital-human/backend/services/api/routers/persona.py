"""人格主体域路由：六段读写、人格池、激活/删除、已飞升池、立绘上传下载。

人格读写 helper（_read_persona_raw / _apply_persona / _update_persona_appearance 等）
与请求模型全部留 main.py：它们被 /ascend/apply、立绘/参考音等多处复用，且是测试
monkeypatch 的落点。router 只搬路由函数，共享符号一律经 ``api.`` 运行时代理访问。
"""
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from services.api import _app_ctx as api

router = APIRouter()


# ---------------------------------------------------------------- 人格补全向导（persona）
@router.get("/persona")
def persona_get(request: Request, persona_id: str | None = None) -> dict[str, Any]:
    """读人格（六段原文）+ 编译后的 system prompt 预览（private/public 各一份）。

    ``persona_id`` 缺省读当前激活人格；传了读指定档案（多人格地基）。

    RBAC：
      - admin：返回完整六段 + prompt 预览
      - user/guest：只返回脱敏卡片（name + description），不回六段原文与 prompt
    """
    api._load_state()
    account, role = api._current_identity(request)
    raw = api._read_persona_raw(persona_id)
    from libs.persona import PersonaError, load_persona_by_id
    try:
        # PG 优先（人格事实源是 PG），YAML 只是兜底副本
        p = load_persona_by_id(persona_id or api._active_persona_id())
    except PersonaError as e:
        # 人格文件已损坏：如实报，前端引导修复，别让预览崩
        return {"raw": raw if role == api.ROLE_ADMIN else {},
                "valid": False, "errors": str(e).splitlines(),
                "prompt_private": "", "prompt_public": ""}
    if role != api.ROLE_ADMIN:
        # 脱敏：只回名字与自我描述第一句（公开展示用）
        idnt = raw.get("identity") or {}
        return {
            "raw": {}, "valid": True, "errors": [],
            "prompt_private": "", "prompt_public": "",
            "public_card": {
                "name": idnt.get("name", ""),
                "description": (idnt.get("self_description", "") or "")[:80],
            },
        }
    return {
        "raw": raw, "valid": True, "errors": [],
        "prompt_private": p.build_system_prompt("private"),
        "prompt_public": p.build_system_prompt("public"),
    }


@router.post("/persona")
def persona_update(req: api.PersonaUpdateRequest, request: Request) -> dict[str, Any]:
    """整体写回 persona.yaml 的六段。安全不变量从原文件保留，写后过校验。

    人格编辑碰系统全局（改了影响所有人）→ admin。``persona_id`` 可指定写到
    某人格档案（多人格地基），缺省写当前激活人格。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    return api._apply_persona(req.identity, req.voice, req.values, req.boundaries,
                              req.profile_private, req.profile_public,
                              persona_id=req.persona_id, appearance=req.appearance)


# ---------------------------------------------------------------- 多人格地基（丙）
@router.get("/persona/list")
def persona_list(request: Request) -> dict[str, Any]:
    """列出全部已建人格档案 + 当前激活 id。

    RBAC：公开端点（guest 可看），但**脱敏**——guest 只看到 id + name（从 persona.yaml
    identity.name 读），不含六段原文；admin 可看全部 id（供管理界面用）。
    """
    api._load_state()
    from libs import personas as _ps
    _account, role = api._current_identity(request)
    ids = _ps.list_personas()
    if role == api.ROLE_ADMIN:
        return {"personas": ids, "active": _ps.read_active(), "count": len(ids)}
    # guest/user：脱敏版（只 id + name）
    import yaml as _yaml
    cards = []
    for pid in ids:
        try:
            path = _ps.persona_yaml_path(pid)
            raw = _yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            name = (raw.get("identity") or {}).get("name", pid)
        except Exception:
            name = pid
        cards.append({"persona_id": pid, "name": name})
    return {"personas": cards, "active": _ps.read_active(), "count": len(cards)}


@router.get("/persona/ascended")
def persona_ascended(request: Request) -> dict[str, Any]:
    """列出「已飞升」的人格 id —— 2D 虚拟主播页据此随机抽一个上台。

    判定依据：飞升流水线 ``/ascend/apply`` 成功落盘时会写一条里程碑事实
    （``我 / 状态 / 已飞升``），并按 ``persona_id`` 归属到具体人格名下。
    这里反查这批事实，取回它们的 ``persona_id`` 即「已飞升人格」。

    写入与读取两侧共用 ``ASCENDED_TRIPLE``——改一处就会同步，
    避免将来改了里程碑文案导致「飞升过却查不到」。

    RBAC：公开端点（guest 可读）。只返回 id + 显示名，不含人格六段原文。
    """
    api._load_state()
    from libs import personas as _ps
    from libs.memory import DEFAULT_PERSONA
    # 不按账户过滤：guest 也要看到人格池。原先「非 admin 只看自己名下」会让访客
    # 永远拿到空池（2D 页「换一个」置灰、只能看全局激活的那一位），而 /persona/list
    # 本来就把全部 persona_id + 显示名公开。这里只多透露「谁已飞升」，
    # 命中的是固定里程碑文本，不会带出任何人格原文或用户记忆。
    rows = api._mem().list_memories(kind="semantic", limit=1000, account_id=None)
    asc: list[str] = []
    for r in rows:
        if str(r.get("kind")) != "semantic":
            continue
        if str(r.get("text", "")).strip() != api.ASCENDED_MARKER:
            continue
        pid = str(r.get("persona_id") or DEFAULT_PERSONA)
        if pid not in asc:
            asc.append(pid)

    names: dict[str, str] = {}
    looks: dict[str, dict[str, str]] = {}
    alive: list[str] = []          # 只留档案还存在的：删档不删记忆，会留下幽灵 id
    for pid in asc:
        # 一次加载同时取显示名与外观：走 load_persona_by_id（PG 优先，YAML 回退），
        # 不然 PG 里的人格（六主角都在 PG）会查不到名字、也拿不到外观。
        try:
            from libs.persona import load_persona_by_id as _load_p
            p = _load_p(pid)
            names[pid] = str(p.identity.name or pid)
            looks[pid] = p.appearance.as_dict()
            alive.append(pid)
        except Exception:                                   # noqa: BLE001
            # 档案已被删除，但「已飞升」事实还在（记忆属历史资产，删档不清记忆）。
            # 不能把它留在池子里：2D 页随机上台会抽到一个根本不存在的档案，
            # 表现为「点上台没反应 / 名字是一串 id」。这里直接过滤，
            # 事实本身保留，重建同名档案后会自动回到池子。
            api.log.info("已飞升池跳过不存在的档案: %s", pid)

    # 已绑定人格的音色模型（只暴露非草稿的最小摘要；训练中/可试听/已发布）
    voice_map: dict[str, dict[str, Any]] = {}
    try:
        for m in api.voice_model_pg.list_models():
            if m.persona_id and m.persona_id not in voice_map \
                    and m.state in ("training", "ready", "published"):
                voice_map[m.persona_id] = {
                    "model_id": m.model_id, "name": m.name, "state": m.state,
                    "base_engine": m.base_engine,
                }
    except Exception:                                       # noqa: BLE001
        pass

    return {
        "personas": [{"persona_id": p, "name": names[p],
                      "appearance": looks.get(p) or None,
                      "voice": voice_map.get(p)} for p in alive],
        "count": len(alive),
        "active": _ps.read_active(),
    }


@router.post("/persona/activate")
def persona_activate(req: api.PersonaActivateRequest, request: Request) -> dict[str, Any]:
    """切换当前激活人格（admin）。切换后下一轮聊天即用该人格的 prompt。

    要激活的档案须已存在（先用 /persona POST 带 persona_id 塑造，或
    /ascend/apply 飞升）。LLMReasoner 按 _active.txt 指针自动重载，无需重启。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    from libs.personas import PersonaIdError
    try:
        path = _ps.persona_yaml_path(req.persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"人格档案不存在: {req.persona_id}（先用 /persona POST 或 "
                   f"/ascend/apply 带 persona_id 塑造）。已有: {_ps.list_personas()}")
    _ps.write_active(req.persona_id)
    api.log.info("已切换激活人格 → %s", req.persona_id)
    return {"ok": True, "active": req.persona_id,
            "note": "下一轮聊天即用该人格。LLMReasoner 按激活指针自动重载，无需重启。"}


@router.delete("/persona/{persona_id}")
def persona_delete(persona_id: str, request: Request) -> dict[str, Any]:
    """删除一个人格档案（admin）。

    从 PG 删 personas 行 + 从所有团队移出（team_members 外键级联）+ 若删的是
    当前激活人格则激活指针回 `_default`。已写入的记忆不删（属历史资产）。

    RBAC：admin（删人格是系统级操作）。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    if persona_id == "_default":
        raise HTTPException(status_code=400, detail="_default 人格不能删除（兜底档案）")
    ids = _ps.list_personas()
    if persona_id not in ids:
        raise HTTPException(status_code=404, detail=f"人格档案不存在: {persona_id}")
    was_active = _ps.read_active() == persona_id
    _ps.delete_persona(persona_id)
    if was_active:
        _ps.write_active("_default")
        api.log.info("删除的是激活人格，激活指针已回 _default")
    api.log.info("已删除人格档案: %s", persona_id)
    return {"ok": True, "deleted": persona_id,
            "was_active": was_active,
            "note": "已写入的记忆保留（属历史资产），仅删档案+团队归属。"}


# ------------------------------------------------ 人格立绘（2D 页专用）
@router.post("/persona/{persona_id}/art")
async def persona_art_upload(persona_id: str, request: Request) -> dict[str, Any]:
    """上传/替换某人格的立绘（admin，原始图片字节，≤8MB）。

    不用 multipart：前端直接把 File 当 body 发，后端按 magic bytes 认格式，
    零额外依赖。成功后把 appearance.art 指到 ``/persona/<id>/art``。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    from libs.personas import PersonaIdError
    try:
        api._persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if persona_id not in _ps.list_personas():
        raise HTTPException(status_code=404,
                            detail=f"人格档案不存在: {persona_id}（先保存人格再上传立绘）")

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > api._ART_MAX_BYTES:
        raise HTTPException(status_code=413, detail="立绘不能超过 8MB")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="请求体为空（应直接发送图片字节）")
    if len(data) > api._ART_MAX_BYTES:
        raise HTTPException(status_code=413, detail="立绘不能超过 8MB")

    ext = api._sniff_image(data)
    if ext is None:
        raise HTTPException(status_code=415,
                            detail="只支持 PNG / JPEG / WebP / GIF（按文件内容判定）")

    folder = api._persona_dir(persona_id)
    folder.mkdir(parents=True, exist_ok=True)
    for old_ext in api._ART_FILE_TYPES:                  # 换格式时清掉旧文件
        old = folder / f"art.{old_ext}"
        if old.is_file():
            old.unlink()
    target = folder / f"art.{ext}"
    target.write_bytes(data)

    art_url = f"/persona/{persona_id}/art"
    api._update_persona_appearance(persona_id, {"art": art_url})
    # 来源/授权标记：上传的是用户自备素材，按 §8.1 口径只算本地演示，
    # 不默认取得商用授权（第三方 IP 素材不得出现在对外画面）。
    from libs import art_source
    art_source.save_art_meta(folder, {
        "origin": "upload", "title": "用户上传", "source": "本地上传",
        "source_url": "", "license": "用户自备（仅本地演示）",
        "commercial_ok": False, "ai_generated": False,
        "selected_ms": int(time.time() * 1000), "check": None,
    })
    api.log.info("立绘已上传: %s → %s（%s bytes）", persona_id, target.name, len(data))
    return {"ok": True, "art": art_url, "bytes": len(data),
            "content_type": api._ART_FILE_TYPES[ext]}


@router.get("/persona/{persona_id}/art")
def persona_art_get(persona_id: str) -> FileResponse:
    """读取某人格上传的立绘（公开）。没上传过 → 404，前端会退回 /models 探测。"""
    from libs.personas import PersonaIdError
    try:
        folder = api._persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    for ext, mime in api._ART_FILE_TYPES.items():
        path = folder / f"art.{ext}"
        if path.is_file():
            # no-store：换图后立刻生效，避免浏览器拿旧缓存
            return FileResponse(path, media_type=mime,
                                headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail=f"{persona_id} 没有上传过立绘")


@router.delete("/persona/{persona_id}/art")
def persona_art_delete(persona_id: str, request: Request) -> dict[str, Any]:
    """删除立绘文件 + 清 appearance 里的 art/显示参数（admin）。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs.personas import PersonaIdError
    try:
        folder = api._persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    removed: list[str] = []
    for ext in api._ART_FILE_TYPES:
        path = folder / f"art.{ext}"
        if path.is_file():
            path.unlink()
            removed.append(path.name)
    api._update_persona_appearance(persona_id, {}, remove=("art",) + api._ART_FIT_KEYS)
    api.log.info("立绘已删除: %s（%s）", persona_id, removed or "无文件")
    return {"ok": True, "removed": removed}
