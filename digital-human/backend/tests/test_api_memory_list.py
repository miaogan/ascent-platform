"""/memory/list 端点契约测试（记忆浏览器用）。"""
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
    with TestClient(api_main.app) as c:
        yield c


def _seed(client):
    """经 /chat 产生一条真实记忆（先答后记，记忆在后台写入）。"""
    import time
    client.post("/chat", json={"user_input": "我喜欢蓝色，尤其是深海蓝"})
    time.sleep(0.4)     # 后台记忆写入是非阻塞的，给它一点落库时间


class TestMemoryList:
    def test_shape_and_kind_filter(self, client):
        r = client.get("/memory/list", params={"kind": "all", "limit": 10})
        assert r.status_code == 200
        b = r.json()
        assert {"items", "count", "kind"} <= set(b) and b["kind"] == "all"
        assert isinstance(b["items"], list)

    def test_invalid_kind_400(self, client):
        r = client.get("/memory/list", params={"kind": "bogus"})
        assert r.status_code == 400

    def test_limit_clamped(self, client):
        r = client.get("/memory/list", params={"limit": 99999})
        assert r.status_code == 200      # 不崩，内部夹到 200

    def test_item_fields_when_present(self, client):
        _seed(client)
        b = client.get("/memory/list", params={"kind": "all"}).json()
        # 种进去一条后应有内容；字段契约钉住
        if b["items"]:
            it = b["items"][0]
            assert {"kind", "id", "ts", "text", "shareable", "archived"} <= set(it)
            assert it["kind"] in ("episodic", "semantic")

    def test_kind_episodic_only_returns_episodic(self, client):
        _seed(client)
        b = client.get("/memory/list", params={"kind": "episodic"}).json()
        for it in b["items"]:
            assert it["kind"] == "episodic"


class TestMemoryDelete:
    """手动删记忆：说错的话要能删掉（删后检索不到，审计留痕）。"""

    def _one_fact(self, client) -> dict:
        r = client.post("/memory/fact", json={
            "subject": "用户", "predicate": "讨厌", "obj": "被写错的记忆",
            "confidence": 0.9})
        assert r.status_code == 200, r.text
        items = client.get("/memory/list", params={
            "kind": "semantic", "limit": 20}).json()["items"]
        hit = [i for i in items if "写错" in str(i.get("text"))]
        assert hit, "刚写的事实没出现在列表里"
        return hit[0]

    def test_delete_semantic_fact(self, client):
        row = self._one_fact(client)
        r = client.delete(f"/memory/semantic/{row['id']}")
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] is True
        items = client.get("/memory/list", params={
            "kind": "semantic", "limit": 50}).json()["items"]
        assert not [i for i in items if i["id"] == row["id"]]

    def test_delete_unknown_404(self, client):
        assert client.delete("/memory/semantic/999999").status_code == 404

    def test_delete_rejects_other_tables(self, client):
        assert client.delete("/memory/audit/1").status_code == 400

    def test_delete_is_audited(self, client):
        """删了不记得，但"删过"这件事要留痕（memory_audit）。"""
        import services.api.main as api_main
        row = self._one_fact(client)
        client.delete(f"/memory/semantic/{row['id']}")
        logs = api_main._mem().audit_log(limit=20)
        assert any(a.get("action") == "delete" and a.get("row_id") == row["id"]
                   for a in logs), logs[:3]
