"""唱歌点歌台 API（/sing/*）契约测试。

钉住：入队校验、队列上限、60s 去重、状态如实标注 queued/taken_over=False、清空。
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
    api_main._SING_BOX.clear()
    with TestClient(api_main.app) as c:
        yield c
    api_main._SING_BOX.clear()


class TestSingRequest:
    def test_submit_ok(self, client):
        r = client.post("/sing/request", json={"title": "小星星", "lyrics": "一闪一闪亮晶晶\n满天都是小星星"})
        assert r.status_code == 200
        b = r.json()
        assert b["ok"] and b["title"] == "小星星" and b["line_count"] == 2
        assert b["status"] == "queued" and b["taken_over"] is False
        assert "排队" in b["note"] or "接管" in b["note"]

    def test_empty_title_400(self, client):
        r = client.post("/sing/request", json={"title": "  ", "lyrics": "词"})
        assert r.status_code == 400

    def test_empty_lyrics_400(self, client):
        r = client.post("/sing/request", json={"title": "歌", "lyrics": "  "})
        assert r.status_code == 400

    def test_duplicate_deduped(self, client):
        client.post("/sing/request", json={"title": "同一首", "lyrics": "词"})
        r = client.post("/sing/request", json={"title": "同一首", "lyrics": "词"})
        assert r.json()["position"] == 1     # 没新增


class TestSingStatusAndClear:
    def test_status_lists_queue(self, client):
        client.post("/sing/request", json={"title": "歌A", "lyrics": "词一"})
        client.post("/sing/request", json={"title": "歌B", "lyrics": "词二"})
        r = client.get("/sing/status")
        b = r.json()
        assert b["queue_len"] == 2 and b["taken_over"] is False
        assert [q["title"] for q in b["queued"]] == ["歌A", "歌B"]
        assert "engine" in b

    def test_clear(self, client):
        client.post("/sing/request", json={"title": "歌A", "lyrics": "词"})
        r = client.post("/sing/clear")
        assert r.json()["cleared"] == 1
        assert client.get("/sing/status").json()["queue_len"] == 0
