"""直播投票（B 功能）测试。

两层：
- ``TestVoteManager``：libs/vote.py 纯逻辑（发起校验/一人一票改票/计票/结算/口令解析），
  注入时钟，不碰网络。
- ``TestVoteApi``：/room/vote 端点 + WS 投票帧 + 弹幕数字快捷投票 + 到点结算，
  复用 room 的 client fixture 套路（_state 清空、房间重置、内存粉丝库）。

红线：纯互动、零商业化；不参与翻牌、不写记忆。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from libs.vote import VoteManager, parse_choice_from_text  # noqa: E402

NOW_MS = 1_000_000


def _vm() -> VoteManager:
    return VoteManager(clock=lambda: NOW_MS / 1000.0)


# ---------------------------------------------------------------- libs 纯逻辑
class TestVoteManager:
    def test_start_validates_question_and_options(self):
        vm = _vm()
        with pytest.raises(ValueError):
            vm.start("", ["A", "B"])                 # 空问题
        with pytest.raises(ValueError):
            vm.start("Q", ["A"])                     # 选项太少
        with pytest.raises(ValueError):
            vm.start("Q", ["A", "A"])                # 去重后只剩 1 个，不足 2
        # 去重后刚好 2 个是合法的（["A","A","B"] → ["A","B"]）
        assert vm.start("Q", ["A", "A", "B"]).options == ("A", "B")

    def test_start_ok_and_defaults(self):
        vm = _vm()
        v = vm.start("下一首唱什么", ["A", "B", "C"])
        assert v.question == "下一首唱什么"
        assert v.options == ("A", "B", "C")
        assert v.is_open(NOW_MS)

    def test_one_person_one_vote_with_change(self):
        vm = _vm()
        vm.start("Q", ["A", "B", "C"])
        assert vm.cast("u1", 0)[0]
        assert vm.cast("u2", 1)[0]
        assert vm.cast("u1", 2)[0]                   # u1 改票
        assert vm.tally() == [0, 1, 1]               # u1 的 A 票被覆盖
        assert vm.result()["voters"] == 2

    def test_cast_out_of_range_and_no_vote(self):
        vm = _vm()
        assert vm.cast("u1", 0) == (False, "当前没有进行中的投票")
        vm.start("Q", ["A", "B"])
        assert vm.cast("u1", 5)[0] is False          # 越界
        assert vm.cast("u1", -1)[0] is False

    def test_close_if_due(self):
        vm = _vm()
        vm.start("Q", ["A", "B"], duration_s=60)
        assert vm.close_if_due(NOW_MS) is None       # 没到点
        later = NOW_MS + 61_000
        snap = vm.close_if_due(later)                # 到点
        assert snap is not None and snap["open"] is False
        assert vm.current is None                    # 结算后清空
        assert vm.result() is None

    def test_result_leader(self):
        vm = _vm()
        vm.start("Q", ["A", "B", "C"])
        vm.cast("u1", 2); vm.cast("u2", 2); vm.cast("u3", 0)
        r = vm.result()
        assert r["counts"] == [1, 0, 2]
        assert r["leader"] == "C" and r["leader_index"] == 2

    def test_parse_choice(self):
        assert parse_choice_from_text("2", 3) == 1
        assert parse_choice_from_text("选3", 3) == 2
        assert parse_choice_from_text("vote 1", 3) == 0
        assert parse_choice_from_text("我1点睡", 3) is None   # 不误判
        assert parse_choice_from_text("5", 3) is None        # 超范围
        assert parse_choice_from_text("hello", 3) is None


# ---------------------------------------------------------------- API + WS
@pytest.fixture
def client():
    """与 test_api_room 同款：干净 _state + 全新房间 + 内存粉丝库。"""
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
    for _ in range(tries):
        m = ws.receive_json()
        if m.get("type") == kind:
            return m
    raise AssertionError(f"没等到 {kind}")


class TestVoteApi:
    def test_start_and_get(self, client):
        r = client.post("/room/vote", json={
            "question": "下一首唱什么", "options": ["A", "B"], "duration_s": 60})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] and body["question"] == "下一首唱什么"
        g = client.get("/room/vote")
        assert g.json()["active"] is True
        assert g.json()["vote"]["options"] == ["A", "B"]

    def test_start_invalid(self, client):
        r = client.post("/room/vote", json={"question": "", "options": ["A", "B"]})
        assert r.status_code == 400

    def test_get_no_active_vote(self, client):
        assert client.get("/room/vote").json()["active"] is False

    def test_cast_via_api(self, client):
        client.post("/room/vote", json={"question": "Q", "options": ["A", "B"]})
        r = client.post("/room/vote/cast", json={"user_id": "u1", "choice": 1})
        assert r.status_code == 200
        assert r.json()["counts"] == [0, 1]

    def test_cast_requires_user(self, client):
        client.post("/room/vote", json={"question": "Q", "options": ["A", "B"]})
        assert client.post("/room/vote/cast", json={"choice": 0}).status_code == 400

    def test_ws_vote_frame(self, client):
        client.post("/room/vote", json={"question": "Q", "options": ["A", "B", "C"]})
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "投票人"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "vote", "choice": 2})
            upd = _read_until(ws, "vote_update")
            assert upd["counts"] == [0, 0, 1]

    def test_danmaku_number_counts_as_vote(self, client):
        """弹幕打"2"在有活跃投票时自动计一票。"""
        client.post("/room/vote", json={"question": "Q", "options": ["A", "B", "C"]})
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "弹幕投票"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "2"})
            upd = _read_until(ws, "vote_update")
            assert upd["counts"] == [0, 1, 0]

    def test_vote_end_broadcast_on_due(self, client):
        """到点后后台循环结算并广播 vote_end。把时长压到最短加速。"""
        client.post("/room/vote", json={"question": "Q", "options": ["A", "B"],
                                        "duration_s": 5})
        import services.api.main as api_main
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "看结果"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "vote", "choice": 0})
            _read_until(ws, "vote_update")
            # 手动把投票 created 拨回过去，触发到点（不等真实 5s）
            api_main._room().votes.current.created_ms -= 6000
            end = _read_until(ws, "vote_end", tries=20)
            assert end["open"] is False and end["counts"] == [1, 0]
