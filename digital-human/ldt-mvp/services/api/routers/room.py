"""直播间域路由：聊天室 WS、粉丝榜/房管、公告、上台人格、点一句、投票、自动规则。

设计沿用 routers/__init__.py：共享 helper（_room / _room_broadcast / _room_answer 等）
留在 main.py，被心跳与口型驱动等域复用；本模块只经 ``api.`` 运行时代理访问，
以保住测试对 main 模块的 monkeypatch。
"""
import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from services.api import _app_ctx as api

router = APIRouter()


# ---------------------------------------------------------------- 直播式聊天室
# 设计（用户拍板）：像虚拟主播聊天室——一个主播（鲸鱼娘），观众发弹幕，
# 主播节流挑选后开口回复，回复广播给全场。与 /chat 私聊互不干扰：
#   /chat 是一对一、同步等回复；/ws/room 是一对多、异步翻牌。
# 记忆处理：直播式下弹幕混在一起进同一个记忆是**自洽的**（主播本来就同时
# 跟全场说话，B站主播也记得"刚才直播间里谁说过什么"），不做会话隔离。
@router.websocket("/ws/room")
async def ws_room(ws: WebSocket) -> None:
    """聊天室通道：领身份 → 发弹幕 → 看翻牌 → 听主播回复。

    协议（JSON 文本帧）
    -------------------
    客户端 → 服务端：
        {"type": "join", "nickname": "可选昵称"}
        {"type": "danmaku", "text": "主播今天唱什么？"}
        {"type": "ping"}
    服务端 → 客户端：
        {"type": "welcome", "user_id", "nickname", "title", "weight", "online"}
        {"type": "danmaku", "user": {...}, "text", "ts_ms"}        # 全场回显
        {"type": "picked", "user": {...}, "text"}                  # 预告要翻牌
        {"type": "reply", "to": {...}, "text", "duration_ms"}      # 主播回复
        {"type": "autonomy_beat", "kind": "proactive"|"reflect",
         "persona_id", "text"|"note", "ts_ms"}                     # 心跳自主行动
        {"type": "online", "count": 3}
        {"type": "pong"}
    """
    await ws.accept()
    room = api._room()
    user_id = uuid.uuid4().hex[:12]
    nickname = ""
    joined = False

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
                await ws.send_json({"type": "pong", "ts_ms": api._now_ms()})

            elif t == "join":
                nickname = str(data.get("nickname", "")).strip()[:24]
                prof = room.ensure_fandom().ensure_user(user_id, nickname)
                nickname = prof.nickname
                room.viewers[ws] = {"user_id": user_id, "nickname": nickname}
                joined = True
                await api._room_send(ws, {
                    "type": "welcome", "user_id": user_id, "nickname": nickname,
                    "title": prof.title, "weight": round(prof.weight, 2),
                    "online": len(room.viewers),
                    "reply_interval_ms": room.picker.policy.reply_interval_ms,
                    "announce": room.announce,           # 进房即见公告
                    "vote": room.votes.result(),         # 进房即见进行中的投票
                })
                await api._room_broadcast({"type": "online", "count": len(room.viewers)})
                # 自动欢迎语（F）：全场可见，@新观众，不占翻牌节拍
                if room.welcome_enabled:
                    await api._room_broadcast({
                        "type": "notice", "kind": "welcome",
                        "text": f"欢迎 {nickname} 进入直播间～",
                        "ts_ms": api._now_ms(),
                    })
                # 每日打卡（D）：今日首次进房 +亲密度，全场可见一条打卡提示。
                # 在欢迎之后单独发一条，让打卡者被看见（养成留存的正反馈）。
                checked, gain = room.ensure_fandom().checkin(user_id)
                if checked:
                    await api._room_broadcast({
                        "type": "notice", "kind": "checkin",
                        "text": f"{nickname} 今日打卡 +{gain} 亲密度",
                        "user": api._room_user_payload(user_id, nickname),
                        "ts_ms": api._now_ms(),
                    })
                api._room_ensure_loop()

            elif t == "danmaku":
                if not joined:
                    await ws.send_json({"type": "error", "detail": "先 join"})
                    continue
                # 慢速模式（C）：开了就校验每用户最小发言间隔，超频拒收。
                if room.slow_mode_interval_ms > 0:
                    last = room._last_danmaku_ms.get(user_id, 0)  # noqa: SLF001
                    wait = room.slow_mode_interval_ms - (api._now_ms() - last)
                    if wait > 0:
                        await ws.send_json({"type": "error",
                                            "detail": f"慢速模式开启中，{wait // 1000 + 1}s 后可再发言",
                                            "slow_mode": True,
                                            "retry_after_ms": wait})
                        continue
                text = str(data.get("text", "")).strip()
                d = api.Danmaku(user_id=user_id, nickname=nickname,
                                text=text, ts_ms=api._now_ms())
                if not room.picker.submit(d):
                    await ws.send_json({"type": "error", "detail": "弹幕被拒（空/超长/纯表情/拉黑词）"})
                    continue
                # 弹幕落账（亲密度 +2，粉丝牌自动升级），并全场回显
                room._last_danmaku_ms[user_id] = api._now_ms()  # 慢速模式计时（C）  # noqa: SLF001
                prof = room.ensure_fandom().add_intimacy(user_id, api.GAIN_DANMAKU)
                await api._room_broadcast({
                    "type": "danmaku",
                    "user": api._room_user_payload(user_id, nickname),
                    "text": text, "ts_ms": d.ts_ms,
                    "title_after": prof.title,          # 升级即时可见
                })
                # 投票快捷通道（B）：有活跃投票时，弹幕"1"/"选2"这类计一票。
                # 不改弹幕本身（它照常进挑选器），只是顺手记进投票。
                snap = room.votes.result()
                if snap and snap["open"]:
                    from libs.vote import parse_choice_from_text
                    choice = parse_choice_from_text(text, len(snap["options"]))
                    if choice is not None:
                        ok, _msg = room.votes.cast(user_id, choice)
                        if ok:
                            await api._room_broadcast({
                                "type": "vote_update", **room.votes.result(),
                                "ts_ms": api._now_ms()})
                # 弹幕点歌（E）：弹幕发"点歌《歌名》"直接进 /sing 队列。
                # 弹幕只给歌名没歌词——入队用占位歌词（歌名当单行），如实标
                # queued 待接管（接管端后补歌词真唱）。队列满/校验失败软提示。
                from libs.singbox import parse_song_request, SingRequestError
                song_title = parse_song_request(text)
                if song_title:
                    try:
                        job = api._SING_BOX.submit(song_title, song_title,
                                                   source=f"danmaku:{nickname}")
                        await api._room_broadcast({
                            "type": "notice", "kind": "song",
                            "text": f"{nickname} 点了《{job.title}》，"
                                    f"排队第 {len(api._SING_BOX)} 位（待接管补歌词）",
                            "user": api._room_user_payload(user_id, nickname),
                            "job_id": job.job_id, "title": job.title,
                            "queue_len": len(api._SING_BOX), "ts_ms": api._now_ms(),
                        })
                    except SingRequestError as e:
                        await ws.send_json({"type": "error",
                                            "detail": f"点歌失败：{e}"})
                # 关键词自动回复（F）：命中即秒回，不进挑选器、不占 LLM。
                # 弹幕照常进挑选器（不影响它本身被翻牌的资格）。
                auto = api._match_auto_rule(room, text)
                if auto is not None:
                    reply_text = auto.replace("{nick}", nickname)
                    hub2 = api._drive_hub()
                    if api._tts_would_speak():
                        dur2 = await asyncio.to_thread(hub2.speak, reply_text)
                    else:
                        dur2 = hub2.speak(reply_text)
                    aud = hub2._last_tts                  # noqa: SLF001
                    if aud:
                        api._queue_tts_audio(aud[0], aud[1], hub2._expr)  # noqa: SLF001
                    await api._room_broadcast({
                        "type": "autoreply", "to": api._room_user_payload(user_id, nickname),
                        "text": reply_text, "duration_ms": int(dur2),
                        "keyword": auto, "ts_ms": api._now_ms(),
                    })

            elif t == "vote":
                # 观众投票（前端投票卡 / 客户端直发）。choice 为 0 起选项序号。
                if not joined:
                    await ws.send_json({"type": "error", "detail": "先 join"})
                    continue
                ok, msg = room.votes.cast(user_id, int(data.get("choice", -1)))
                if not ok:
                    await ws.send_json({"type": "error", "detail": msg})
                    continue
                # 全场更新计票（投票卡实时刷新）
                await api._room_broadcast({"type": "vote_update", **room.votes.result(),
                                           "ts_ms": api._now_ms()})

            else:
                await ws.send_json({"type": "error", "detail": f"unsupported type {t!r}"})
    except WebSocketDisconnect:
        pass
    except Exception as e:                                # noqa: BLE001
        api.log.exception("ws room handler error: %s", e)
    finally:
        if room.viewers.pop(ws, None) is not None:
            await api._room_broadcast({"type": "online", "count": len(room.viewers)})


@router.get("/room/fans")
def room_fans(request: Request, limit: int = 20) -> dict[str, Any]:
    """亲密榜（含粉丝数据，user+；guest 不可见）。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    top = api._room().ensure_fandom().top_fans(max(1, min(limit, 100)))
    return {"fans": [{"user_id": p.user_id, "nickname": p.nickname,
                      "title": p.title, "intimacy": p.intimacy,
                      "danmaku_count": p.danmaku_count,
                      "picked_count": p.picked_count,
                      "weight": round(p.weight, 2)} for p in top]}


@router.post("/room/admin")
def room_admin(req: api.RoomAdminRequest, request: Request) -> dict[str, Any]:
    """房管操作（设身份/拉黑词）→ admin。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    room = api._room()
    if req.action == "set_status":
        if not req.user_id:
            raise HTTPException(status_code=400, detail="set_status 需要 user_id")
        prof = room.ensure_fandom().set_status(
            req.user_id, followed=req.followed,
            medal_level=req.medal_level, guard=req.guard)
        return {"ok": True, "user_id": prof.user_id, "title": prof.title,
                "weight": round(prof.weight, 2)}
    if req.action == "ban_word":
        word = (req.word or "").strip().lower()
        if not word:
            raise HTTPException(status_code=400, detail="ban_word 需要 word")
        if word not in room.picker._blacklist:                # noqa: SLF001
            room.picker._blacklist = (*room.picker._blacklist, word)  # noqa: SLF001
        return {"ok": True, "blacklist": list(room.picker._blacklist)}  # noqa: SLF001
    if req.action == "set_slow":
        # 慢速模式（C）：slow_s 秒/人，0 或缺省 = 关闭。封顶 300s 防误设。
        s = max(0, min(int(req.slow_s or 0), 300))
        room.slow_mode_interval_ms = s * 1000
        return {"ok": True, "slow_s": s,
                "slow_mode": "off" if s == 0 else f"每 {s}s 一条"}
    raise HTTPException(status_code=400, detail=f"未知 action {req.action!r}")


# ---------------------------------------------------------------- 直播公告栏（E）
@router.get("/room/announce")
def room_announce_get() -> dict[str, Any]:
    """读当前公告。

    RBAC：公开端点（guest 可看公告）。
    """
    return {"text": api._room().announce}


@router.post("/room/announce")
async def room_announce_set(req: api.RoomAnnounceRequest, request: Request) -> dict[str, Any]:
    """设置/清空公告，并广播给全场（前端顶栏轮播）→ admin。"""
    api.require_role(request, api.ROLE_ADMIN)
    room = api._room()
    room.announce = req.text.strip()[:120]
    await api._room_broadcast({"type": "announce", "text": room.announce,
                               "ts_ms": api._now_ms()})
    return {"ok": True, "text": room.announce}


@router.get("/room/persona")
def room_persona_get() -> dict[str, Any]:
    """直播间当前上台人格（空 = 跟随全局激活人格）。

    ``effective`` 是实际生效的那个：上了台就是它，没上台就回退到全局激活。
    前端据此显示"谁在播"，不要自己去猜这个回退规则。

    RBAC：公开端点（guest 可看是谁在播）。
    """
    from libs import personas as _ps
    room = api._room()
    cur = room.persona_id or ""
    try:
        active = _ps.read_active()
    except Exception:                            # noqa: BLE001
        active = ""
    return {"persona_id": cur, "effective": cur or active, "active": active}


@router.post("/room/persona")
async def room_persona_set(req: api.RoomPersonaRequest, request: Request) -> dict[str, Any]:
    """切换直播间上台人格；传空串 = 恢复跟随全局激活人格。

    只影响**这个房间**，不动全局激活指针（那是 ``/persona/activate`` 的事）。
    切换后翻牌回复的措辞（cortex）与音色（hub.speak）都按新人格走——
    ``_room_answer`` 每拍现读 ``room.persona_id``，不需要重启或重连。
    同时广播 ``persona`` 帧，让所有在线观众同步显示当前是谁在播。

    RBAC：user+（与其它控制台写操作一致）。
    """
    api.require_role(request, api.ROLE_USER)
    from libs import personas as _ps
    pid = (req.persona_id or "").strip()
    if pid:
        # 判定侧用 list_personas()：六主角只有 PG 一份、没有 persona.yaml，
        # 拿文件存不存在当判定会误判（项目踩过）。成员检查同时挡住路径穿越。
        if pid not in _ps.list_personas():
            raise HTTPException(status_code=400, detail=f"人格 id 不存在或不合法: {pid}")
    room = api._room()
    room.persona_id = pid
    try:
        active = _ps.read_active()
    except Exception:                            # noqa: BLE001
        active = ""
    eff = pid or active
    await api._room_broadcast({
        "type": "persona", "persona_id": pid, "effective": eff,
        "active": active, "ts_ms": api._now_ms(),
    })
    return {"ok": True, "persona_id": pid, "effective": eff, "active": active}


@router.post("/room/say")
def room_say(req: api.RoomSayRequest, request: Request) -> dict[str, Any]:
    """观众说一句 → 当前上台人格回复，语音随后自动送达。

    与 /chat 的差别：
      * 人格取直播间上台人格（/room/persona），它是空串时才跟随全局激活指针；
      * 每次交互分配 ``utterance_id``，文字同步返回，音频稍后由 /ws/drive 的
        say 帧带同一 id 送达——前端据此把字幕、口型、表情绑定成同一句；
      * 会话默认按账号复用（``room:<account>``），主播记得同一观众刚聊过什么。

    RBAC：user+（与 /chat 一致，生成回复耗算力；游客只读体验）。
    """
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    utterance_id = uuid.uuid4().hex[:12]
    session_id = (req.session_id or "").strip() or f"room:{account}"
    # 每句现读上台人格：控制台刚换完人，下一句就得按新人说话（措辞 + 音色）。
    on_stage = api._room().persona_id or None
    resp = api._chat_impl(
        api.ChatRequest(user_input=text, session_id=session_id,
                        persona_id=on_stage),
        account, role, utterance_id=utterance_id)
    return {"ok": True, "utterance_id": utterance_id,
            "reply": resp.reply, "status": resp.status,
            "elapsed_ms": resp.elapsed_ms,
            "persona_id": on_stage or "", "session_id": session_id}


# ---------------------------------------------------------------- 直播投票（B）
@router.post("/room/vote")
async def room_vote_start(req: api.RoomVoteStartRequest, request: Request) -> dict[str, Any]:
    """发起投票（房管/主播）→ admin。广播 vote_start 帧让全场弹出投票卡。"""
    operator, _ = api.require_role(request, api.ROLE_ADMIN)
    room = api._room()
    try:
        v = room.votes.start(req.question, req.options, req.duration_s,
                             creator=operator)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await api._room_broadcast({"type": "vote_start", **room.votes.result(),
                               "ts_ms": api._now_ms()})
    return {"ok": True, **room.votes.result()}


@router.get("/room/vote")
def room_vote_get() -> dict[str, Any]:
    """查当前投票状态（公开）。无进行中投票返回 {"active": false}。"""
    snap = api._room().votes.result()
    return {"active": snap is not None, "vote": snap}


@router.post("/room/vote/cast")
def room_vote_cast(req: Request, body: dict[str, Any]) -> dict[str, Any]:
    """API 投票（前端投票卡按钮）→ 需 join 过的 user_id。弹幕口令走 /ws/room。"""
    room = api._room()
    user_id = str(body.get("user_id", "")).strip()
    choice = body.get("choice")
    if not user_id:
        raise HTTPException(status_code=400, detail="需要 user_id")
    if choice is None:
        raise HTTPException(status_code=400, detail="需要 choice（选项序号，0 起）")
    # choice 来自请求体 JSON，可能是字符串、浮点、null 或对象；int(choice)
    # 对 "abc"/None/{} 会抛 TypeError/ValueError，未捕获即 500。这里显式
    # 转 int 并挡掉非法输入，统一回 400，让前端拿到可读错误而不是网关 500。
    try:
        choice_int = int(choice)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"choice 必须是整数选项序号，收到 {choice!r}")
    ok, msg = room.votes.cast(user_id, choice_int)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "detail": msg, **room.votes.result()}


# ---------------------------------------------------------------- 自动规则（F）
@router.get("/room/autorule")
def room_autorule_get(request: Request) -> dict[str, Any]:
    """读自动欢迎开关 + 关键词规则。

    RBAC：admin（自动规则是房管配置，guest/user 不可见）。
    """
    api.require_role(request, api.ROLE_ADMIN)
    room = api._room()
    return {"welcome_enabled": room.welcome_enabled,
            "rules": [{"keyword": k, "reply": r} for k, r in room.auto_rules]}


@router.post("/room/autorule")
def room_autorule_set(req: api.RoomAutoRuleRequest, request: Request) -> dict[str, Any]:
    """改自动欢迎开关 / 增删关键词规则（房管）→ admin。"""
    api.require_role(request, api.ROLE_ADMIN)
    room = api._room()
    if req.welcome_enabled is not None:
        room.welcome_enabled = bool(req.welcome_enabled)
    if req.action == "add":
        kw = (req.keyword or "").strip()
        reply = (req.reply or "").strip()
        if not kw or not reply:
            raise HTTPException(status_code=400, detail="add 需要 keyword 和 reply")
        # 同关键词覆盖（主播改文案），否则追加
        room.auto_rules = [(k, r) for k, r in room.auto_rules if k != kw]
        room.auto_rules.append((kw, reply))
    elif req.action == "del":
        kw = (req.keyword or "").strip()
        room.auto_rules = [(k, r) for k, r in room.auto_rules if k != kw]
    elif req.action not in (None, ""):
        raise HTTPException(status_code=400, detail=f"未知 action {req.action!r}")
    return {"ok": True, "welcome_enabled": room.welcome_enabled,
            "rules": [{"keyword": k, "reply": r} for k, r in room.auto_rules]}
