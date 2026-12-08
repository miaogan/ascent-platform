"""弹幕点歌（E 功能）测试。

弹幕发"点歌《歌名》"直接进 /sing 队列——让观众用弹幕就能点歌，不用离开
聊天室去开点歌台。弹幕只给歌名没歌词：入队用占位歌词（歌名当单行），
如实标 queued 待接管（接管端后补歌词真唱），不假装能直接唱。

- ``TestParseSongRequest``：libs/singbox.parse_song_request 口令解析纯逻辑。
- ``TestSongDanmaku``：WS /ws/room 弹幕命中口令 → 入队 → 广播 notice/song。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from libs.singbox import parse_song_request  # noqa: E402


# ---------------------------------------------------------------- 口令解析
class TestParseSongRequest:
    def test_book_title_marks(self):
        assert parse_song_request("点歌《光辉岁月》") == "光辉岁月"
        assert parse_song_request("想听《稻香》") == "稻香"
        assert parse_song_request("点一首《平凡之路》") == "平凡之路"

    def test_bare_title(self):
        assert parse_song_request("点歌 晴天") == "晴天"
        assert parse_song_request("来首 海阔天空") == "海阔天空"
        assert parse_song_request("唱一首 七里香") == "七里香"

    def test_trailing_particles_stripped(self):
        assert parse_song_request("点歌 晴天~") == "晴天"
        assert parse_song_request("来首 海阔天空！") == "海阔天空"

    def test_not_a_song_request(self):
        assert parse_song_request("主播今天唱什么") is None
        assert parse_song_request("这首歌真好听") is None
        assert parse_song_request("hello") is None

    def test_command_without_title(self):
        assert parse_song_request("点歌") is None
        assert parse_song_request("来一首") is None
        assert parse_song_request("") is None


# ---------------------------------------------------------------- WS 弹幕点歌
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
    api_main._SING_BOX.clear()
    with TestClient(api_main.app) as c:
        yield c
    api_main._ROOM = None
    api_main._SING_BOX.clear()


def _read_until(ws, frame_type: str, tries: int = 12, **match) -> dict:
    """读到匹配 type（且含 match 键值）的帧。广播帧乱序到，按条件过滤。"""
    last = {}
    for _ in range(tries):
        m = ws.receive_json()
        last = m
        if m.get("type") != frame_type:
            continue
        if all(m.get(k) == v for k, v in match.items()):
            return m
    raise AssertionError(f"没等到 {frame_type} {match}，最后: {last}")


class TestSongDanmaku:
    def test_danmaku_song_enqueues(self, client):
        import services.api.main as api_main
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "点歌人"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "点歌《光辉岁月》"})
            notice = _read_until(ws, "notice", kind="song")
            assert "光辉岁月" in notice["text"]
            assert notice["title"] == "光辉岁月"
            # 真的进了队列
            assert len(api_main._SING_BOX) == 1
            assert api_main._SING_BOX.list_queue()[0].title == "光辉岁月"

    def test_song_marked_queued_placeholder_lyrics(self, client):
        """弹幕点歌入队标 queued 待接管，歌词是占位（歌名当单行）。"""
        import services.api.main as api_main
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "某人"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "来首 晴天"})
            _read_until(ws, "notice", kind="song")
            job = api_main._SING_BOX.list_queue()[0]
            assert job.title == "晴天"
            assert job.source.startswith("danmaku:")
            # 占位歌词 = 歌名本身一行（接管端后补真歌词）
            assert job.line_count == 1

    def test_non_song_danmaku_does_not_enqueue(self, client):
        import services.api.main as api_main
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "聊天"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "主播今天唱什么"})
            _read_until(ws, "danmaku")
            assert len(api_main._SING_BOX) == 0     # 普通弹幕不进点歌队列

    def test_song_queue_full_soft_error(self, client):
        """队列满（MAX_QUEUE=8）时点歌回 error，不崩。"""
        import services.api.main as api_main
        for i in range(8):
            api_main._SING_BOX.submit(f"歌{i}", f"歌词{i}")
        with client.websocket_connect("/ws/room") as ws:
            ws.send_json({"type": "join", "nickname": "晚来的"})
            _read_until(ws, "welcome")
            ws.send_json({"type": "danmaku", "text": "点歌《第九首》"})
            err = _read_until(ws, "error")
            assert "点歌失败" in err["detail"]
