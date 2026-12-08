# -*- coding: utf-8 -*-
"""三备份容灾 · 批 2 API 层契约：快照/回退/归档端点 + RBAC。

权限矩阵（沿用 RBAC 约定）：
  GET  /persona/snapshots    guest 可看（脱敏：只 id/persona/时间/行数）
  POST /persona/snapshots    admin（打锚点是系统级操作）
  POST /persona/rollback     admin（完整回退=系统级）
  POST /system/archive-daily admin（归档=系统级）

快照落点经 monkeypatch 注入 tmp_path（不污染真实 data/backups/）。
记忆库 :memory:（强制 SQLite 后端）。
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
def client(tmp_path, monkeypatch):
    import services.api.main as api_main
    from libs import backup as bk
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["accounts_path"] = ":memory:"
    api_main._state["account_store"] = None
    api_main._state["startup_ts"] = 0
    # 快照目录注入 tmp_path
    monkeypatch.setattr(bk, "SNAPSHOTS_DIR", tmp_path / "snapshots")
    yield TestClient(api_main.app)
    api_main._state.clear()


def _mk(client, account_id, role=None):
    """发令牌；可选用 local(admin) 提权。返回该账户的 headers。"""
    tok = client.post("/auth/session", json={"account_id": account_id}).json()["token"]
    if role:
        r = client.post("/auth/set_role",
                        json={"account_id": account_id, "role": role})
        assert r.status_code == 200, r.text
    return {"X-Session-Token": tok}


def _seed_memory(client):
    """经 _mem() 直写两条 today 记忆（绕开 /chat 的 LLM 依赖）。"""
    import services.api.main as api_main
    ms = api_main._mem()
    ms.write_episode(session_id="t", user_text="今天聊过天气", env="today")
    ms.add_fact("我", "喜欢", "晴天", env="today")


class TestSnapshotsAPI:
    def test_create_and_list_roundtrip(self, client):
        _seed_memory(client)
        r = client.post("/persona/snapshots",
                        json={"persona_id": "_default", "note": "上线前打锚"})
        assert r.status_code == 200, r.text
        sid = r.json()["snapshot"]["snapshot_id"]
        # admin（local）看到全量
        lst = client.get("/persona/snapshots").json()
        assert lst["count"] == 1
        assert lst["snapshots"][0]["snapshot_id"] == sid
        assert lst["snapshots"][0]["note"] == "上线前打锚"
        assert lst["snapshots"][0]["rows"]["episodic"] == 1

    def test_list_guest_masked(self, client):
        _seed_memory(client)
        client.post("/persona/snapshots", json={"persona_id": "_default"})
        guest = _mk(client, "acc-g")
        lst = client.get("/persona/snapshots", headers=guest).json()
        assert lst["count"] == 1
        card = lst["snapshots"][0]
        # 脱敏：无 note / git_commit，有 id/persona/时间/行数
        assert "note" not in card and "git_commit" not in card
        assert {"snapshot_id", "persona_id", "created_at", "rows"} <= set(card)

    def test_create_requires_admin(self, client):
        user = _mk(client, "acc-u", role="user")
        r = client.post("/persona/snapshots", json={"persona_id": "_default"},
                        headers=user)
        assert r.status_code == 403
        guest = _mk(client, "acc-g")
        r2 = client.post("/persona/snapshots", json={"persona_id": "_default"},
                         headers=guest)
        assert r2.status_code == 403


class TestRollbackAPI:
    def test_full_rollback_flow(self, client):
        _seed_memory(client)
        sid = client.post("/persona/snapshots",
                          json={"persona_id": "_default"}).json()["snapshot"]["snapshot_id"]
        # 暴走：再写两条
        import services.api.main as api_main
        ms = api_main._mem()
        ms.write_episode(session_id="rogue", user_text="暴走记忆A", env="today")
        ms.write_episode(session_id="rogue", user_text="暴走记忆B", env="today")
        assert ms.stats()["episodic"] == 3
        # 回退
        r = client.post("/persona/rollback", json={"snapshot_id": sid})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ok"] is True and out["persona_id"] == "_default"
        assert out["memory_restored"]["episodic"] == 1
        assert ms.stats()["episodic"] == 1
        texts = " ".join(m["text"] for m in ms.list_memories())
        assert "暴走" not in texts
        # 回退留痕
        assert any(e["action"] == "restore" for e in ms.audit_log(limit=100))

    def test_rollback_requires_admin(self, client):
        user = _mk(client, "acc-u2", role="user")
        r = client.post("/persona/rollback",
                        json={"snapshot_id": "20990101-000000"}, headers=user)
        assert r.status_code == 403

    def test_rollback_unknown_snapshot_400(self, client):
        r = client.post("/persona/rollback",
                        json={"snapshot_id": "20990101-000000"})
        assert r.status_code == 400

    def test_rollback_bad_id_400(self, client):
        r = client.post("/persona/rollback", json={"snapshot_id": "../../etc"})
        assert r.status_code == 400


class TestArchiveAPI:
    def test_archive_daily_flow(self, client):
        _seed_memory(client)
        r = client.post("/system/archive-daily")
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ok"] is True and out["episodic"] == 1 and out["semantic"] == 1
        import services.api.main as api_main
        ms = api_main._mem()
        st = ms.stats()
        assert st["by_env"]["episodic"]["yesterday"] == 1
        # 幂等
        r2 = client.post("/system/archive-daily").json()
        assert r2["episodic"] == 0

    def test_archive_requires_admin(self, client):
        user = _mk(client, "acc-u3", role="user")
        r = client.post("/system/archive-daily", headers=user)
        assert r.status_code == 403
        guest = _mk(client, "acc-g3")
        r2 = client.post("/system/archive-daily", headers=guest)
        assert r2.status_code == 403
