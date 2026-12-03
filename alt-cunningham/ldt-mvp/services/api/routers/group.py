"""讨论组路由：建组/加人/移人/删组、对话（三种模式）、回放、事件 WS。

编排 helper（``_group_topic_run`` / 选人 / 组总线）与 ``_write_fact`` 留 main：
红线闸与急停闸被测试直接 patch，必须保持单一符号落点；router 经 ``api.`` 访问。
"""
import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from services.api import _app_ctx as api

router = APIRouter()


# ---------------------------------------------------------------- 讨论组（group）
@router.get("/group/list")
def group_list(request: Request) -> dict[str, Any]:
    """列出全部讨论组。

    RBAC：公开端点（guest 可看），但**脱敏**——guest 只看到 `{group_id: 成员数}`，
    不含成员明细与名称；admin 可看完整信息。
    """
    api._load_state()
    from libs import groups as _gr
    _account, role = api._current_identity(request)
    groups = _gr.list_groups()
    if role == api.ROLE_ADMIN:
        return {"groups": groups, "count": len(groups),
                "sizes": {gid: len(g["members"]) for gid, g in groups.items()}}
    # guest/user：脱敏版（只 id + 成员数）
    return {"groups": {gid: len(g["members"]) for gid, g in groups.items()},
            "count": len(groups)}


@router.post("/group/create")
def group_create(req: api.GroupCreateRequest, request: Request) -> dict[str, Any]:
    """建讨论组（admin，幂等）。初始成员逐个校验人格档案存在。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import groups as _gr
    from libs.groups import GroupError
    try:
        out = _gr.create_group(req.group_id, name=req.name, members=req.members or [])
    except GroupError as e:
        code = 404 if "不存在" in str(e) else 400
        raise HTTPException(status_code=code, detail=str(e))
    api.log.info("已建讨论组 → %s（%s）成员 %s", req.group_id, out["name"], out["members"])
    return {"ok": True, **out}


@router.post("/group/join")
def group_join(req: api.GroupMemberRequest, request: Request) -> dict[str, Any]:
    """把人格拉进讨论组（admin，幂等）。一个人格可同时在多个讨论组。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import groups as _gr
    from libs.groups import GroupError
    try:
        out = _gr.join_group(req.group_id, req.persona_id)
    except GroupError as e:
        code = 404 if "不存在" in str(e) else 400
        raise HTTPException(status_code=code, detail=str(e))
    api.log.info("讨论组加人：%s → %s", req.persona_id, req.group_id)
    return {"ok": True, **out}


@router.post("/group/leave")
def group_leave(req: api.GroupMemberRequest, request: Request) -> dict[str, Any]:
    """把人格移出讨论组（admin，幂等）。移空不删组（组记忆仍在记忆里）。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import groups as _gr
    from libs.groups import GroupError
    try:
        out = _gr.leave_group(req.group_id, req.persona_id)
    except GroupError as e:
        code = 404 if "不存在" in str(e) else 400
        raise HTTPException(status_code=code, detail=str(e))
    api.log.info("讨论组移人：%s 离开 %s", req.persona_id, req.group_id)
    return {"ok": True, **out}


@router.post("/group/delete")
def group_delete(req: api.GroupDeleteRequest, request: Request) -> dict[str, Any]:
    """删除讨论组（admin）。只删登记表，不删 memory.db 里已写入的组记忆。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import groups as _gr
    from libs.groups import GroupError
    try:
        out = _gr.delete_group(req.group_id)
    except GroupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    api.log.info("已删讨论组 → %s（原成员 %s）", req.group_id, out.get("had_members"))
    return {"ok": True, **out}


@router.post("/group/chat")
def group_chat(req: api.GroupChatRequest, request: Request) -> dict[str, Any]:
    """讨论组对话（user+，LLM 推理耗算力）。

    mode=user 走原有「用户说话→抽人回复」；mode=topic/free 交给主持人编排
    （``_group_topic_run``）。三种形态都会把发言落到 transcript，刷新/切组可回放。
    """
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    from libs import groups as _gr
    from libs import group_hub as _hub
    from libs.groups import GroupError
    from libs.memory import DEFAULT_PERSONA

    mode = (req.mode or "user").strip().lower()
    if mode not in ("user", "topic", "free"):
        raise HTTPException(status_code=400,
                            detail=f"未知 mode {req.mode!r}（可选 user / topic / free）")
    topic = (req.topic or req.text or "").strip()
    if mode == "user" and not req.text.strip():
        raise HTTPException(status_code=400, detail="text 不能为空")
    if mode == "topic" and not topic:
        raise HTTPException(status_code=400, detail="topic 不能为空")
    if mode == "free" and not topic:
        topic = "自由讨论"
    try:
        session_id = _hub.normalize_session_id(req.session_id)
    except _hub.GroupHubError as e:
        raise HTTPException(status_code=400, detail=str(e))
    g = _gr.get_group(req.group_id)
    if g is None:
        raise HTTPException(status_code=404, detail=f"讨论组不存在: {req.group_id}")
    members = list(g["members"])
    if not members:
        raise HTTPException(status_code=400, detail=f"讨论组 {req.group_id} 没有成员")
    gid_team = _gr.memory_team_id(req.group_id)   # 组共享记忆的 team_id 形式
    mem = api._mem()
    # 现场选人：不再读/切全局激活指针，cortex.run 直接收 persona_id。

    # ---- 星型编排：主持人拆题/选人/控轮次/收尾 ----
    if mode in ("topic", "free"):
        return api._group_topic_run(req, request, gid=req.group_id, members=members,
                                    mem=mem, gid_team=gid_team, mode=mode,
                                    topic=topic, rounds=req.rounds, session_id=session_id)

    # user 模式：延续本组最近一场 user 会话（12 小时内），否则新开一场——
    # 这样日常聊天在回放里是连续的一段，而不是每条消息一场。
    if mode == "user" and not req.session_id:
        try:
            _last = _hub.list_history(req.group_id, limit_sessions=1)["sessions"]
            if (_last and _last[0].get("mode") == "user"
                    and api._now_ms() - int(_last[0].get("updated_ms") or 0) < 12 * 3_600_000):
                session_id = _last[0]["session_id"]
        except Exception:                        # noqa: BLE001
            pass
    _hub.start_session(req.group_id, session_id=session_id, topic=None,
                       mode="user", rounds=1)
    _hub.append_turn(req.group_id, session_id, persona_id="user",
                     text=req.text.strip(), role="user", round_no=0)

    if req.smart:
        responders = api._group_pick_responders_smart(
            req.text, members, req.n, req.persona_id, mem, gid_team)
    else:
        responders = api._group_pick_responders(members, req.n, req.persona_id)

    # 0) 拉组内最近 N 条共享记忆，拼成上下文本——不依赖 LLM 自觉调 recall 工具，
    #    直接把「组里最近的讨论」塞给它当上下文。这样后抽到的必然看到前面的对话。
    #    用 _recent_episodes（按 salience+ts）取 episodic 而非 facts——讨论组要的是
    #    "刚才聊了什么"（时间序），不是"和这个话题语义相近的事"（语义检索）。
    GROUP_CONTEXT_EPISODES = 8                     # 取最近 8 条（用户话+人格回复交替）
    ctx_lines: list[str] = []
    try:
        recent = mem._recent_episodes(             # noqa: SLF001
            now=api._now_ms(), days=7, public=False, limit=GROUP_CONTEXT_EPISODES,
            persona_id=DEFAULT_PERSONA, team_id=gid_team)
        # _recent_episodes 按 salience 排序，上下文要按时间顺序——重排
        recent_sorted = sorted(recent, key=lambda it: it.ts)
        for e in recent_sorted:
            # summary 形如「用户说X，我答Y」——直接当上下文行
            if e.text and e.text.strip():
                ctx_lines.append(e.text.strip())
    except Exception:                             # noqa: BLE001
        ctx_lines = []                             # 拉不到就空上下文，不阻塞对话

    # 1) 用户的话写进组共享记忆（任何组成员 recall 都能看到）
    mem.write_episode(
        session_id=f"group-{req.group_id}", profile="private",
        user_text=req.text.strip(), reply_text="",
        emotion=None, salience=0.6, shareable=False,
        account_id=api._current_account(request),
        persona_id=DEFAULT_PERSONA, team_id=gid_team)

    # 2) 逐个生成回复（串行；N>1 时顺序随机）
    #    把组上下文拼进 user_input 前面——cortex.run 把它当本轮的「用户输入」，
    #    LLM 自然能看到前面的对话，不需要它自觉调工具。
    context_prefix = ""
    if ctx_lines:
        context_prefix = ("【组内最近的讨论】\n" + "\n".join(ctx_lines)
                          + "\n\n【用户本轮说】\n")
    user_input_with_ctx = context_prefix + req.text.strip()

    replies: list[dict[str, Any]] = []
    for pid in responders:
        # 现场选人：直接传 persona_id 给 cortex，不再切换/污染全局激活指针。
        t0 = time.perf_counter()
        try:
            result = api._state["cortex"].run(user_input_with_ctx, goal=req.text.strip(),
                                              persona_id=pid)
        except Exception as e:                    # noqa: BLE001
            api.log.warning("讨论组人格推理失败 %s: %s", pid, e)
            replies.append({"persona_id": pid, "ok": False, "error": str(e)})
            continue
        elapsed = (time.perf_counter() - t0) * 1000.0
        reply_text = result.response_text
        # 红线过闸（批 3）：群聊回复逐条过闸，命中该条替换为话术
        reply_text, _hit = api._gate_output(reply_text, actor=f"group:{pid}")
        replies.append({"persona_id": pid, "ok": True, "reply": reply_text,
                        "elapsed_ms": round(elapsed, 1)})
        # transcript 落一条：user 模式的消息也要能回放（刷新/切组不丢）
        _hub.append_turn(req.group_id, session_id, persona_id=pid,
                         text=reply_text, role="assistant", round_no=1)
        # 3) 回复写进组共享记忆（供后续抽到的其他人格看到——跨人格上下文）
        #    急停闸：触发中人格不自主写组记忆（用户的话仍记，见下方 1) 步）
        if api._autonomous_write_allowed(f"group:{pid}"):
            mem.write_episode(
                session_id=f"group-{req.group_id}", profile="private",
                user_text=req.text.strip(), reply_text=reply_text,
                emotion=None, salience=0.7, shareable=False,
                account_id=api._current_account(request),
                persona_id=DEFAULT_PERSONA, team_id=gid_team)

    # 4) 智能接话：一轮回复后判断该不该有人接（被点名/有争议/问题悬而未决）
    #    接话者从剩下的人里智能选，追加一轮回复。最多追加 1 轮（防无限接龙）。
    chain_reply: dict[str, Any] | None = None
    if req.smart:
        from libs import groups as _gr
        remaining = [m for m in members if m not in responders]
        if _gr.should_chain_reply(req.text, replies, remaining):
            chain_pid = _gr.pick_chain_responder(
                req.text, replies, remaining, mem, gid_team)
            if chain_pid:
                try:
                    t0 = time.perf_counter()
                    result = api._state["cortex"].run(user_input_with_ctx,
                                                      goal=req.text.strip(),
                                                      persona_id=chain_pid)
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    # 智能接话同样过闸（批 3）
                    chain_text, _hit = api._gate_output(result.response_text,
                                                        actor=f"group:{chain_pid}")
                    chain_reply = {"persona_id": chain_pid, "ok": True,
                                   "reply": chain_text, "elapsed_ms": round(elapsed, 1),
                                   "is_chain": True}
                    replies.append(chain_reply)
                    _hub.append_turn(req.group_id, session_id, persona_id=chain_pid,
                                     text=chain_text, role="assistant", round_no=1)
                    if api._autonomous_write_allowed(f"group:{chain_pid}"):
                        mem.write_episode(
                            session_id=f"group-{req.group_id}", profile="private",
                            user_text=req.text.strip(), reply_text=chain_text,
                            emotion=None, salience=0.7, shareable=False,
                            account_id=api._current_account(request),
                            persona_id=DEFAULT_PERSONA, team_id=gid_team)
                except Exception as e:                    # noqa: BLE001
                    api.log.warning("智能接话失败 %s: %s", chain_pid, e)

    # 5) 不再还原激活人格——现场选人直接传 persona_id，全程没碰全局指针。

    return {"ok": True, "group_id": req.group_id, "responders": responders,
            "replies": replies, "n": len(replies), "smart": req.smart,
            "chain_reply": chain_reply, "mode": "user", "session_id": session_id}


@router.get("/group/history")
def group_history(request: Request, group_id: str, session_id: str | None = None,
                  limit: int = 10) -> dict[str, Any]:
    """讨论组回放（user+）：返回最近若干场的完整 turns 与总结卡。

    数据源是 ``data/personas/group_sessions/<gid>.json``（结构化 transcript），
    不是记忆库——记忆库只存 40 字摘要供 recall，回放需要原文。
    """
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    from libs import groups as _gr
    from libs import group_hub as _hub
    if _gr.get_group(group_id) is None:
        raise HTTPException(status_code=404, detail=f"讨论组不存在: {group_id}")
    try:
        return {"ok": True, **_hub.list_history(group_id, session_id=session_id,
                                               limit_sessions=limit)}
    except _hub.GroupHubError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.websocket("/ws/group")
async def ws_group(ws: WebSocket) -> None:
    """讨论组事件通道（只订阅，不发指令）。

    讨论本身走 ``POST /group/chat``（同步跑完并落 transcript），本通道负责把
    编排过程中的 ``turn_start`` / ``token`` / ``turn_end`` / ``summary``
    推给前端，让气泡逐条出现而不是等整场跑完一次性刷出来。

    客户端 → 服务端：
        {"type": "join", "group_id": "..."}   订阅某组（可重复发，切换到另一组）
        {"type": "ping"}
    服务端 → 客户端：
        {"type": "joined", "group_id": "..."}
        {"type": "turn_start"|"token"|"turn_end"|"summary", ...}
    """
    await ws.accept()
    loop = asyncio.get_running_loop()
    subscribed: list[str] = []

    def _unsubscribe_all() -> None:
        with api._GROUP_BUS_LOCK:
            for gid in subscribed:
                api._GROUP_BUS.get(gid, set()).discard((ws, loop))
                if not api._GROUP_BUS.get(gid):
                    api._GROUP_BUS.pop(gid, None)
        subscribed.clear()

    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await ws.send_json({"type": "error", "detail": "不是合法 JSON"})
                continue
            t = data.get("type", "")
            if t == "ping":
                await ws.send_json({"type": "pong", "ts": api._now_ms()})
            elif t == "join":
                gid = str(data.get("group_id") or "").strip()
                if not gid:
                    await ws.send_json({"type": "error", "detail": "group_id 不能为空"})
                    continue
                _unsubscribe_all()
                with api._GROUP_BUS_LOCK:
                    api._GROUP_BUS.setdefault(gid, set()).add((ws, loop))
                subscribed.append(gid)
                await ws.send_json({"type": "joined", "group_id": gid})
    except WebSocketDisconnect:
        pass
    finally:
        _unsubscribe_all()
