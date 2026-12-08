"""飞升流水线路由：问卷启发式分析 + 一键应用文本人格素材。

``_analyze_answers`` / ``_apply_persona`` / ``_write_fact`` / 里程碑常量都留 main，
与 ``/persona`` 读写侧和 ``/persona/ascended`` 读取侧共用同一份定义。
"""
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


@router.post("/ascend/quiz")
def ascend_quiz(req: api.AscendQuizRequest, request: Request) -> dict[str, Any]:
    """问卷分析：几段自由回答 → 人格倾向与交流习惯建议。人格向导属系统侧 → admin。

    入口在「人格创建向导」第 1 步的「没头绪？先聊三句」区块：分析结果只会填进
    用户**留空**的字段（一句话定位 / 语气基调），不覆盖已写内容——这是"给起点"，
    不是"替你定稿"。2026-11-21 之前它没有前端入口，是"后端有能力、前端没入口"的死能力。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    return api._analyze_answers([str(a) for a in req.answers][:20])


@router.post("/ascend/apply")
def ascend_apply(req: api.AscendApplyRequest, request: Request) -> dict[str, Any]:
    """飞升一键应用：给哪段落哪段（全可选），最后记一条「已飞升」里程碑。

    改人格（影响全局共享人格）→ admin。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    account = api._current_account(request)
    from libs.memory import DEFAULT_PERSONA, DEFAULT_TEAM
    pid = str(req.persona_id) if req.persona_id else DEFAULT_PERSONA
    tid = str(req.team_id) if req.team_id else DEFAULT_TEAM
    applied: list[str] = []
    result: dict[str, Any] = {"ok": True, "applied": applied, "account_id": account,
                              "persona_id": pid, "team_id": tid}
    # persona 六段（可选）
    if req.persona:
        p = req.persona
        for k in ("identity", "voice", "values", "boundaries"):
            if k not in p:
                raise HTTPException(status_code=400,
                                    detail=f"persona 段缺 {k}（identity/voice/values/boundaries 都要）")
        out = api._apply_persona(p["identity"], p["voice"], p["values"], p["boundaries"],
                                 p.get("profile_private"), p.get("profile_public"),
                                 persona_id=req.persona_id)
        result["persona"] = {"ok": out["ok"]}
        applied.append("persona")
    # 核心事实（可选，逐条）
    facts_done = 0
    for f in req.facts or []:
        api._write_fact(str(f.get("subject", "")), str(f.get("predicate", "")),
                        str(f.get("obj", "")), confidence=float(f.get("confidence", 0.9)),
                        shareable=bool(f.get("shareable", False)), actor="ascend",
                        account_id=account, persona_id=pid,
                        team_id=str(f.get("team_id", tid)))
        facts_done += 1
    if facts_done:
        result["facts"] = facts_done
        applied.append(f"facts×{facts_done}")
    # 自我叙事（可选）——多人格叙事分档：落到 req.persona_id 名下
    if req.narrative and req.narrative.strip():
        api._mem().set_self_narrative(req.narrative.strip(), persona_id=pid)
        applied.append("narrative")
    # 飞升里程碑（一条高显著度私密事件 + 一条事实）
    #
    # 允许「只标飞升、不改六段」：向导保存人设后点「完成飞升」走的就是这条路
    # （persona 段落已在前面落盘，这里只是盖戳）。所以条件不再要求 applied 非空。
    #
    # 幂等：已飞升的人格重复调用不重复写事实/事件——否则 /persona/ascended 的
    # 反查会扫到一堆重复里程碑，语义库也会被冲淡。2026-11-21 补。
    already = api._is_ascended(pid)
    if req.mark_ascended and not already:
        api._mem().write_episode(
            session_id=f"ascend-{api._now_ms():x}", profile="private",
            user_text="（飞升仪式）",
            reply_text=f"完成了数字飞升：{', '.join(applied) or '仅标记状态'}",
            emotion="excited", salience=0.95, shareable=False, account_id=account,
            persona_id=pid, team_id=tid)
        api._write_fact(*api.ASCENDED_TRIPLE, confidence=1.0,
                        shareable=False, actor="ascend", account_id=account,
                        persona_id=pid, team_id=tid)
        applied.append("milestone")
    elif req.mark_ascended and already:
        applied.append("milestone(已存在)")
    result["ascended"] = True if (already or "milestone" in applied) else False
    result["already_ascended"] = already
    result["note"] = ("飞升完成。外貌(照片→scripts/prepare_portrait.py)与声音(克隆流水线)"
                      "在对应页面补齐；文本人格素材已落盘，下一次对话生效。")
    return result


@router.post("/ascend/unmark")
def ascend_unmark(req: api.AscendUnmarkRequest, request: Request) -> dict[str, Any]:
    """取消飞升（下台）→ admin。

    「飞升」原本只能进不能出：标记只写不删，误标之后除了改库没有退路，
    而这个标记决定它能不能被拿去直播间上台。这里补上出口。

    语义刻意分三件事，别混：
      * **从可上台池移出**：删掉那条「我 状态 已飞升」里程碑；
      * **保留记忆与音色**：飞升是"够格上台"的标记，不是角色资产本身，
        下台不该顺手把它的经历和音色一起清掉；
      * **正在直播就踢下来**：否则会出现"不在池里却在台上"的矛盾状态。
    想彻底删角色用 DELETE /persona/{id}，那是另一个动作。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    pid = str(req.persona_id or "").strip()
    if not pid:
        raise HTTPException(status_code=400, detail="需要 persona_id")

    marker = api.ASCENDED_MARKER
    removed = 0
    try:
        rows = api._mem().list_memories(kind="semantic", limit=1000, account_id=None)
    except Exception as e:                                 # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"读取飞升状态失败: {e}")
    for r in rows:
        if str(r.get("kind")) != "semantic":
            continue
        if str(r.get("text", "")).strip() != marker:
            continue
        if str(r.get("persona_id") or "") != pid:
            continue
        try:
            if api._mem().delete("semantic", int(r["id"]), actor=f"unmark:{pid}"):
                removed += 1
        except Exception as e:                             # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"删除里程碑失败: {e}")

    # 正在台上就撤下来（跟随全局，而不是硬塞另一个角色）
    kicked = False
    try:
        room = api._room()
        if getattr(room, "persona_id", "") == pid:
            room.persona_id = ""
            kicked = True
    except Exception:                                      # noqa: BLE001
        pass                                               # 房间未初始化不算失败

    if not removed and not kicked:
        raise HTTPException(status_code=404, detail=f"{pid} 本来就不在已飞升池里")

    # 级联：撤掉「对外挂靠」。留着的后果是"不在池里却还挂着音色/团队成员"——
    # 那是比"没下台"更糟的中间状态，因为没人知道它到底算不算在役。
    cascade: dict[str, Any] = {"voice_unbound": 0, "teams_left": [], "errors": []}
    if req.cascade:
        try:
            models = api.voice_model_pg.list_models(persona_id=pid)
            for m in models:
                api.voice_model_pg.set_persona(m.model_id, None, f"unmark:{pid}")
                cascade["voice_unbound"] += 1
        except Exception as e:                             # noqa: BLE001
            cascade["errors"].append(f"音色解绑失败: {e}")
        try:
            from libs import personas as _ps
            cascade["teams_left"] = _ps.remove_from_teams(pid)
        except Exception as e:                             # noqa: BLE001
            cascade["errors"].append(f"移出团队失败: {e}")

    bits = [f"已下台（删掉 {removed} 条飞升标记）"]
    if kicked:
        bits.append("已从直播间撤下")
    if cascade["voice_unbound"]:
        bits.append(f"解绑 {cascade['voice_unbound']} 个音色模型")
    if cascade["teams_left"]:
        bits.append(f"移出团队 {'、'.join(cascade['teams_left'])}")
    bits.append("记忆保留；要彻底删除角色请用删除人格")
    return {"ok": True, "persona_id": pid, "removed_markers": removed,
            "kicked_from_room": kicked, "cascade": cascade,
            "note": "；".join(bits)}
