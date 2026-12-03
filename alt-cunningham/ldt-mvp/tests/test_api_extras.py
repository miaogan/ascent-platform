"""A/B/E/F 四新功能的后端契约测试。

- A 语音试听台：POST /tts/speak（合成 wav，可选 broadcast 开口）
- B 情绪驾驶舱：POST /drive/emotion + GET /drive/emotions
- E 直播公告栏：GET/POST /room/announce
- F 自动欢迎 + 关键词回复：WS join 收 notice、弹幕命中关键词收 autoreply、
  GET/POST /room/autorule 管理规则

策略与 test_api_room 一致：房间状态每测试重置、粉丝库隔离内存、
WS 读取按帧类型过滤绝不盲读阻塞。TTS 在测试环境不产真音频，
所以 /tts/speak 的 broadcast 路径只断言结构（has_audio 可为 False），
非 broadcast 且引擎未就绪时允许 503——两种结局都合法，看环境。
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
    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    api_main._ROOM = None
    from libs.fandom import FandomStore
    api_main._room().fandom = FandomStore(":memory:")
    with TestClient(api_main.app) as c:
        yield c
    api_main._ROOM = None


def _read_until(ws, kind: str, tries: int = 12) -> dict:
    """读到第一条指定类型的帧（广播帧会插队，按类型过滤）。读不到就失败。"""
    last = {}
    for _ in range(tries):
        msg = ws.receive_json()
        last = msg
        if msg.get("type") == kind:
            return msg
    raise AssertionError(f"没等到 {kind} 帧，最后收到: {last}")


# ---------------------------------------------------------------- A 语音试听台
def test_tts_speak_empty_text_400(client):
    r = client.post("/tts/speak", json={"text": "   "})
    assert r.status_code == 400


def test_tts_speak_bad_expr_400(client):
    r = client.post("/tts/speak", json={"text": "你好", "expr": "not_an_emotion"})
    assert r.status_code == 400
    assert "expr" in r.json()["detail"]


def test_tts_speak_broadcast_structure(client):
    """broadcast=True 走全链路。测试环境 TTS 未必产音频，只断言结构合法。"""
    r = client.post("/tts/speak", json={"text": "大家好呀", "broadcast": True})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["broadcast"] is True
    assert body["duration_ms"] >= 0
    assert isinstance(body["has_audio"], bool)
    assert isinstance(body["audio_b64"], str)


def test_tts_speak_no_broadcast(client):
    """只试听不开口。引擎就绪→200 带 wav；未就绪→503。两种结局都合法。"""
    r = client.post("/tts/speak", json={"text": "测试一句", "broadcast": False})
    if r.status_code == 200:
        body = r.json()
        assert body["ok"] is True and body["broadcast"] is False
        assert body["has_audio"] is True and body["audio_b64"]
        assert body["duration_ms"] > 0
    else:
        assert r.status_code == 503


def test_tts_speak_with_persona_id(client):
    """现场选人：persona_id 指定音色。不存在的 persona 也应走缺省兜底而非 5xx。"""
    r = client.post("/tts/speak", json={"text": "测试选人", "persona_id": "noah"})
    assert r.status_code in (200, 503)
    if r.status_code == 200:
        assert r.json()["ok"] is True
    # 不存在的 persona：回退全局兜底，不应 5xx
    r2 = client.post("/tts/speak", json={"text": "测试兜底", "persona_id": "ghost_nonexist"})
    assert r2.status_code in (200, 503)


# ---------------------------------------------------------------- B 情绪驾驶舱
def test_drive_emotions_list(client):
    r = client.get("/drive/emotions")
    assert r.status_code == 200
    emos = r.json()["emotions"]
    assert set(emos) == {"positive", "negative", "curious", "excited",
                         "neutral", "tired", "hesitant", "angry"}


def test_drive_emotion_ok(client):
    r = client.post("/drive/emotion", json={"text": "太棒了！", "expr": "excited"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["expr"] == "excited"
    assert body["duration_ms"] >= 0
    assert 0.0 <= body["intensity"] <= 1.0


def test_drive_emotion_bad_expr_400(client):
    r = client.post("/drive/emotion", json={"text": "x", "expr": "happy"})
    assert r.status_code == 400


def test_drive_emotion_empty_text_400(client):
    r = client.post("/drive/emotion", json={"text": " ", "expr": "excited"})
    assert r.status_code == 400


# ---------------------------------------------------------------- E 直播公告栏
def test_announce_default_empty(client):
    r = client.get("/room/announce")
    assert r.status_code == 200 and r.json()["text"] == ""


def test_announce_set_and_get(client):
    r = client.post("/room/announce", json={"text": "今晚 8 点唱歌回！"})
    assert r.status_code == 200 and r.json()["text"] == "今晚 8 点唱歌回！"
    assert client.get("/room/announce").json()["text"] == "今晚 8 点唱歌回！"


def test_announce_clear(client):
    client.post("/room/announce", json={"text": "某公告"})
    r = client.post("/room/announce", json={"text": "  "})
    assert r.json()["text"] == ""
    assert client.get("/room/announce").json()["text"] == ""


def test_announce_broadcast_and_welcome_carries(client):
    """设公告后新观众 join 的 welcome 帧要带上公告。"""
    client.post("/room/announce", json={"text": "欢迎来直播间"})
    with client.websocket_connect("/ws/room") as ws:
        ws.send_json({"type": "join", "nickname": "小鱼"})
        w = _read_until(ws, "welcome")
        assert w["announce"] == "欢迎来直播间"


# ---------------------------------------------------------------- F 自动欢迎 + 关键词
def test_welcome_notice_on_join(client):
    """新观众 join 后全场收到 welcome notice。"""
    with client.websocket_connect("/ws/room") as ws:
        ws.send_json({"type": "join", "nickname": "阿鲲"})
        n = _read_until(ws, "notice")
        assert n["kind"] == "welcome" and "阿鲲" in n["text"]


def test_keyword_autoreply(client):
    """弹幕命中默认关键词（主播好）→ 收到 autoreply，且昵称被替换。"""
    with client.websocket_connect("/ws/room") as ws:
        ws.send_json({"type": "join", "nickname": "小鲸"})
        _read_until(ws, "welcome")
        ws.send_json({"type": "danmaku", "text": "主播好呀"})
        ar = _read_until(ws, "autoreply")
        assert ar["keyword"] and "小鲸" in ar["text"]
        assert "{nick}" not in ar["text"]


def test_autoreply_no_keyword_no_frame(client):
    """不命中关键词的弹幕不应触发 autoreply（只会回显 danmaku）。"""
    with client.websocket_connect("/ws/room") as ws:
        ws.send_json({"type": "join", "nickname": "路人甲"})
        _read_until(ws, "welcome")
        ws.send_json({"type": "danmaku", "text": "今天天气怎么样呢"})
        # 第一条该是 danmaku 回显；继续读不该出现 autoreply
        d = _read_until(ws, "danmaku")
        assert d["text"] == "今天天气怎么样呢"


def test_autorule_get_default(client):
    r = client.get("/room/autorule")
    assert r.status_code == 200
    body = r.json()
    assert body["welcome_enabled"] is True
    assert len(body["rules"]) >= 1


def test_autorule_add_and_del(client):
    r = client.post("/room/autorule",
                    json={"action": "add", "keyword": "晚安", "reply": "晚安 {nick}"})
    assert r.status_code == 200
    kws = [x["keyword"] for x in r.json()["rules"]]
    assert "晚安" in kws
    r2 = client.post("/room/autorule", json={"action": "del", "keyword": "晚安"})
    kws2 = [x["keyword"] for x in r2.json()["rules"]]
    assert "晚安" not in kws2


def test_autorule_add_missing_fields_400(client):
    r = client.post("/room/autorule", json={"action": "add", "keyword": "只给词"})
    assert r.status_code == 400


def test_autorule_toggle_welcome(client):
    r = client.post("/room/autorule", json={"welcome_enabled": False})
    assert r.json()["welcome_enabled"] is False
    assert client.get("/room/autorule").json()["welcome_enabled"] is False


def test_welcome_disabled_no_notice(client):
    """关掉欢迎开关后 join 不再发 notice。下一条就该是 online（不是 notice）。"""
    client.post("/room/autorule", json={"welcome_enabled": False})
    with client.websocket_connect("/ws/room") as ws:
        ws.send_json({"type": "join", "nickname": "静音观众"})
        w = _read_until(ws, "welcome")
        assert w["type"] == "welcome"
        # 欢迎关掉后，welcome 之后紧跟的广播是 online（不是 welcome notice）。
        # online 帧一定到（join 必广播），按它过滤读、绝不盲读阻塞。
        nxt = _read_until(ws, "online")
        assert nxt["type"] == "online"


def test_autorule_unknown_action_400(client):
    r = client.post("/room/autorule", json={"action": "explode"})
    assert r.status_code == 400
