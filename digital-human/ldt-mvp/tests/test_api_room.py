"""直播式聊天室（WS /ws/room）契约测试。

协议钉住：welcome / danmaku / picked / reply / online / pong / error。

策略是**把后台循环摘掉**，手动喂弹幕 → 断言入队与回显 → 直接调 `_room_answer`
验证"翻牌 → Cortex → hub.speak → 广播"这一段，不让测试里真跑 LLM/TTS。
房间状态每测试重置（_ROOM=None），与 client fixture 的 _state.clear() 对齐。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client():
    """干净的 _state + 全新 _RoomState（互不污染；房规放宽节流便于断言）。"""
    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    api_main._ROOM = None     # 房间重置：观众/挑选器/粉丝库全清
    # 粉丝库默认落磁盘（data/memory/fandom.db）——测试必须隔离到内存，
    # 否则多次跑会在同一文件上累计亲密度（picked_count==3 这类污染）
    from libs.fandom import FandomStore
    api_main._room().fandom = FandomStore(":memory:")

    with TestClient(api_main.app) as c:
        yield c
    api_main._ROOM = None


def _room():
    import services.api.main as api_main
    return api_main._room()


def _read_until(ws, kind: str, tries: int = 10) -> dict:
    """读到第一条指定类型的帧（广播帧会先于你等的那帧到，所以按类型过滤）。
    读不到就失败——绝不无限阻塞。"""
    last = {}
    for _ in range(tries):
        msg = ws.receive_json()
        last = msg
        if msg.get("type") == kind:
            return msg
    raise AssertionError(f"等了 {tries} 帧都没等到 {kind!r}，最后收到: {last}")


def _read_all_until(ws, kind: str, tries: int = 10) -> list[dict]:
    """读到含目标类型的所有帧（含它），用于"中途要顺便看到 online"的场景。"""
    out = []
    for _ in range(tries):
        msg = ws.receive_json()
        out.append(msg)
        if msg.get("type") == kind:
            return out
    raise AssertionError(f"等了 {tries} 帧都没等到 {kind!r}，收到: {out}")


class TestJoinWelcome:
    def test_join_gives_identity(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "小明"})
            msg = ws.receive_json()
            assert msg["type"] == "welcome"
            assert msg["nickname"] == "小明"
            assert msg["title"] == "路人"
            assert msg["user_id"] and len(msg["user_id"]) == 12
            assert "reply_interval_ms" in msg

    def test_auto_nickname_when_blank(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": ""})
            msg = ws.receive_json()
            assert msg["type"] == "welcome" and msg["nickname"].startswith("观众")

    def test_online_count_broadcast(self, client):
        with client.websocket_connect("/ws/room") as ws1:
            ws1.send_json({"type": "join", "nickname": "甲"})
            _read_until(ws1, "welcome")
            with client.websocket_connect("/ws/room") as ws2:
                ws2.send_json({"type": "join", "nickname": "乙"})
                _read_until(ws2, "welcome")
                # 甲应收到 online=2（乙的 join 广播；可能先夹一条自己 join 的 online=1）
                seen = _read_all_until(ws1, "online")
                assert any(m.get("type") == "online" and m.get("count") == 2
                           for m in seen) or _read_until(ws1, "online")["count"] == 2


class TestDanmaku:
    def test_danmaku_echo_broadcast(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "小明"})
            _read_until(ws, "welcome")
            _read_until(ws, "online")
            ws.send_json({"type": "danmaku", "text": "主播晚上好"})
            msg = _read_until(ws, "danmaku")
            assert msg["text"] == "主播晚上好"
            assert msg["user"]["nickname"] == "小明"

    def test_danmaku_before_join_rejected(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "danmaku", "text": "没入座就说话"})
            msg = ws.receive_json()
            assert msg["type"] == "error" and "join" in msg["detail"]

    def test_bad_danmaku_rejected(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "x"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "   "})
            assert _read_until(ws, "error")["type"] == "error"
            ws.send_json({"type": "danmaku", "text": "🐳🐳"})
            assert _read_until(ws, "error")["type"] == "error"

    def test_intimacy_grows_on_danmaku(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "铁粉"})
            uid = _read_until(ws, "welcome")["user_id"]
            ws.send_json({"type": "danmaku", "text": "第一条"})
            _read_until(ws, "danmaku")
            prof = _room().ensure_fandom().get(uid)
            assert prof.danmaku_count == 1 and prof.intimacy > 0


class TestPickAndAnswer:
    def test_picker_gets_danmaku(self, client):
        """弹幕经 WS 进来后，挑选器队列里要有它（后台循环已摘掉）。"""
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "提问哥"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "主播是AI吗？"})
            _read_until(ws, "danmaku")
            assert _room().picker.pending_count() == 1

    def test_answer_broadcasts_reply(self, client):
        """直接调 _room_answer：应广播 picked + reply，并把音频排进 outbox。
        环境无 pytest-asyncio，用 asyncio.run 包同步。"""
        import asyncio
        from libs.danmaku import Danmaku
        room = _room()
        room.ensure_fandom()
        d = Danmaku(user_id="u_test", nickname="测试员",
                    text="你好主播", ts_ms=0)
        sent: list[dict] = []

        async def fake_broadcast(obj):
            sent.append(obj)

        async def run():
            import services.api.main as api_main
            orig = api_main._room_broadcast
            api_main._room_broadcast = fake_broadcast
            try:
                await api_main._room_answer(d)
            finally:
                api_main._room_broadcast = orig

        asyncio.run(run())

        kinds = [m["type"] for m in sent]
        assert "picked" in kinds and "reply" in kinds
        reply = next(m for m in sent if m["type"] == "reply")
        assert reply["text"] and reply["to"]["user_id"] == "u_test"
        # 被翻牌的亲密度要记上
        prof = room.fandom.get("u_test")
        assert prof.picked_count == 1


class TestFansAndAdmin:
    def test_fans_board(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "榜一"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "打个卡"})
            _read_until(ws, "danmaku")
        r = client.get("/room/fans")
        assert r.status_code == 200
        fans = r.json()["fans"]
        assert any(f["nickname"] == "榜一" for f in fans)

    def test_admin_set_status_and_weight(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "未来的总督"})
            welcome = ws.receive_json()
            uid = welcome["user_id"]
            r = client.post("/room/admin", json={
                "action": "set_status", "user_id": uid, "guard": 1})
            assert r.status_code == 200
            body = r.json()
            assert body["title"] == "总督" and body["weight"] > 100

    def test_admin_ban_word(self, client):
        client.post("/room/admin", json={"action": "ban_word", "word": "垃圾"})
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "喷子"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "太垃圾了"})
            assert _read_until(ws, "error")["type"] == "error"

    def test_admin_unknown_action(self, client):
        r = client.post("/room/admin", json={"action": "explode"})
        assert r.status_code == 400


# ---------------------------------------------------------------- 慢速模式（C）
class TestSlowMode:
    """房管开慢速：每用户最小发言间隔，超频拒收。防刷屏，不动内容/翻牌资格。"""

    def test_slow_off_by_default(self, client):
        import services.api.main as api_main
        assert api_main._room().slow_mode_interval_ms == 0

    def test_admin_set_slow(self, client):
        r = client.post("/room/admin", json={"action": "set_slow", "slow_s": 5})
        assert r.status_code == 200
        assert r.json()["slow_s"] == 5
        import services.api.main as api_main
        assert api_main._room().slow_mode_interval_ms == 5000

    def test_slow_blocks_rapid_danmaku(self, client):
        client.post("/room/admin", json={"action": "set_slow", "slow_s": 60})
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "急性子"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "第一条"})
            assert _read_until(ws, "danmaku")["text"] == "第一条"
            # 立刻发第二条 → 被慢速拒
            ws.send_json({"type": "danmaku", "text": "第二条太快"})
            err = _read_until(ws, "error")
            assert err.get("slow_mode") is True
            assert err["retry_after_ms"] > 0

    def test_slow_does_not_block_other_users(self, client):
        """慢速是按用户的：A 被限，B 不受影响。"""
        client.post("/room/admin", json={"action": "set_slow", "slow_s": 60})
        with client.websocket_connect("/ws/room") as wa, \
                client.websocket_connect("/ws/room") as wb:
            wa.send_json({"type": "join", "nickname": "A"})
            _read_until(wa, "welcome")
            wb.send_json({"type": "join", "nickname": "B"})
            _read_until(wb, "welcome")
            wa.send_json({"type": "danmaku", "text": "A 的第一条"})
            _read_until(wa, "danmaku")
            # B 第一次发，不受 A 的慢速影响。弹幕全场广播——wb 会先收到 A 的回显，
            # 按 text 过滤到自己那条才算（防误读 A 的广播帧）。
            wb.send_json({"type": "danmaku", "text": "B 的第一条"})
            for _ in range(12):
                got = wb.receive_json()
                if got.get("type") == "danmaku" and got.get("text") == "B 的第一条":
                    break
                assert got.get("type") != "error", f"B 不该被拒: {got}"
            else:
                raise AssertionError("没收到 B 自己的弹幕回显")

    def test_slow_off_allows_rapid(self, client):
        """关掉慢速（slow_s=0）后随便发。"""
        client.post("/room/admin", json={"action": "set_slow", "slow_s": 0})
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "自由"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "一"})
            _read_until(ws, "danmaku")
            ws.send_json({"type": "danmaku", "text": "二"})
            assert _read_until(ws, "danmaku")["text"] == "二"


# ---------------------------------------------------------------- 每日打卡（D）
class TestCheckin:
    """观众每日首次进房 +亲密度，记当日日期键防重复，全场可见打卡提示。"""

    def test_first_join_checkin_broadcasts_notice(self, client):
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "打卡人"})
            _read_until(ws, "welcome")
            # 打卡提示（notice/checkin）会在 welcome 后广播
            notice = _read_until(ws, "notice")
            # 可能先撞到 welcome notice，过滤到 checkin 那条
            for _ in range(8):
                if notice.get("kind") == "checkin":
                    break
                notice = _read_until(ws, "notice")
            assert notice["kind"] == "checkin"
            assert "打卡" in notice["text"]

    def test_checkin_idempotent_same_day(self, client):
        """同一连接重复 join / 同日再进房，不重复加亲密度。"""
        import services.api.main as api_main
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "老熟人"})
            welcome = _read_until(ws, "welcome")
            uid = welcome["user_id"]
            fan = api_main._room().fandom
            # join 处理器里 checkin 在 welcome 之后执行并广播 notice/checkin；
            # 先等到这条广播（过滤 welcome notice），确保 join 侧打卡已完成，避免竞态。
            notice = _read_until(ws, "notice")
            for _ in range(8):
                if notice.get("kind") == "checkin":
                    break
                notice = _read_until(ws, "notice")
            assert notice["kind"] == "checkin"
            p1 = fan.get(uid)
            # 再 checkin 一次（模拟当日重复进房）→ 不再给
            checked, gain = fan.checkin(uid)
            assert checked is False and gain == 0
            assert fan.get(uid).intimacy == p1.intimacy

    def test_checkin_adds_intimacy(self, client):
        import services.api.main as api_main
        from libs.fandom import GAIN_CHECKIN
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "新人"})
            uid = _read_until(ws, "welcome")["user_id"]
            # 同上：join 处理器里 checkin 在 welcome 之后执行，
            # 必须等这条 notice/checkin 广播到位再读档案，否则是竞态。
            notice = _read_until(ws, "notice")
            for _ in range(8):
                if notice.get("kind") == "checkin":
                    break
                notice = _read_until(ws, "notice")
            assert notice["kind"] == "checkin"
            p = api_main._room().fandom.get(uid)
            assert p.intimacy >= GAIN_CHECKIN
            assert p.last_checkin  # 记了当日日期键


# ---------------------------------------------------------------- 和主播说话
class TestRoomSay:
    """POST /room/say：固定主播人格、分配 utterance_id、文字同步返回。

    TTS 与记忆写入都在 _chat_impl 内，这里用替身钉住"接线"本身——
    真正出声由后台线程 + /ws/drive 的 say 帧负责，不在 HTTP 契约里断言。
    """

    def test_say_binds_host_persona_and_utterance(self, client, monkeypatch):
        import services.api.main as api_main
        from services.api.main import ChatResponse

        captured: dict = {}

        def fake_chat(req, account, role, utterance_id=None):
            captured.update(req=req, account=account, role=role,
                            utterance_id=utterance_id)
            return ChatResponse(reply="我在听你说", status="ok",
                                elapsed_ms=12.5, trace_id="t-room-say")

        monkeypatch.setattr(api_main, "_chat_impl", fake_chat)
        r = client.post("/room/say", json={"text": "你好呀"})
        assert r.status_code == 200
        body = r.json()
        assert body["reply"] == "我在听你说"
        assert body["persona_id"] == api_main.ROOM_HOST_PERSONA
        assert body["utterance_id"]
        assert captured["req"].user_input == "你好呀"
        assert captured["req"].persona_id == api_main.ROOM_HOST_PERSONA
        assert captured["utterance_id"] == body["utterance_id"]
        assert captured["req"].session_id.startswith("room:")

    def test_say_rejects_blank_text(self, client):
        r = client.post("/room/say", json={"text": "   "})
        assert r.status_code == 400


class TestRoomPersona:
    """直播间上台人格：默认是 da_feiyu，可由 user+ 在房间里随时切换。

    契约要点：
      * POST 只改本房间，不改全局激活指针（那是 /persona/activate 的事）；
      * 空串 = 跟随全局激活，GET 的 effective 必须如实回退到 active；
      * 切换广播 ``persona`` 帧，让在线观众同步；
      * 非法/不存在 id → 400（路径穿越防线不能因为放开切换而松掉）。
    """

    def test_default_is_host(self, client):
        d = client.get("/room/persona").json()
        assert d["persona_id"] == "da_feiyu"
        assert d["effective"] == "da_feiyu"

    def test_switch_accepted(self, client, monkeypatch):
        """切到已存在的人格：房间状态与 effective 都跟着变，不改全局。"""
        import libs.personas as ps
        monkeypatch.setattr(ps, "list_personas", lambda: ["da_feiyu", "on_stage_a"])
        active_before = client.get("/room/persona").json()["active"]

        r = client.post("/room/persona", json={"persona_id": "on_stage_a"})
        assert r.status_code == 200, r.text
        d = client.get("/room/persona").json()
        assert d["persona_id"] == "on_stage_a"
        assert d["effective"] == "on_stage_a"
        assert d["active"] == active_before       # 全局指针纹丝不动

    def test_clear_follows_active(self, client):
        """空串不是"复位成大肥鱼"，而是跟随全局激活人格。"""
        d0 = client.get("/room/persona").json()
        assert client.post("/room/persona", json={"persona_id": ""}).status_code == 200
        d = client.get("/room/persona").json()
        assert d["persona_id"] == ""
        assert d["effective"] == d0["active"]

    def test_bad_id_rejected(self, client):
        r = client.post("/room/persona", json={"persona_id": "../evil"})
        assert r.status_code == 400
        # 被拒后不能污染房间状态
        assert client.get("/room/persona").json()["persona_id"] == "da_feiyu"

    def test_switch_broadcasts_to_viewers(self, client, monkeypatch):
        """切换要广播 persona 帧——否则观众端显示的还是旧主播。"""
        import libs.personas as ps
        monkeypatch.setattr(ps, "list_personas", lambda: ["on_stage_a"])
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "小明"})
            r = client.post("/room/persona", json={"persona_id": "on_stage_a"})
            assert r.status_code == 200, r.text
            frame = _read_until(ws, "persona")
            assert frame["persona_id"] == "on_stage_a"
            assert frame["effective"] == "on_stage_a"
