"""v1.5 身份地基（auth/session + auth/whoami + 写入 account_id 归属）契约测试。

钉住的核心不变量（单机无感）：
- 不带 X-Session-Token 的一切写请求 → account_id 恒为 'local'，行为与地基前完全一致。
- 带有效令牌 → 数据按来源账户分桶；带失效/伪造令牌 → 归 'unknown'，绝不污染 'local'。
- /auth/session 与 /auth/whoami 不是鉴权凭证，只是「来源标签」：本地无密码、不设防。

记忆库用 :memory: 隔离，不碰真实库；令牌注册表每测清空。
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
    api_main._state["accounts_path"] = ":memory:"   # v2.0：账号库隔离，不碰真实 accounts.db
    api_main._state["account_store"] = None
    api_main._state["startup_ts"] = 0
    yield TestClient(api_main.app)
    api_main._state.clear()


def _mem(client):
    import services.api.main as api_main
    return api_main._mem()


# ---------------------------------------------------------------- /auth/session
def test_session_issue_returns_token_and_account(client):
    r = client.post("/auth/session", json={"label": "我的浏览器"})
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True
    assert d["token"] and len(d["token"]) >= 24
    assert d["account_id"].startswith("acc-")
    assert d["label"] == "我的浏览器"


def test_session_explicit_account_id(client):
    r = client.post("/auth/session", json={"account_id": "acc-alice"})
    assert r.status_code == 200
    assert r.json()["account_id"] == "acc-alice"


def test_session_no_body_still_works(client):
    # body 整体可省（None），照样发令牌
    r = client.post("/auth/session")
    assert r.status_code == 200
    assert r.json()["account_id"].startswith("acc-")


def test_session_repeat_issues_distinct_tokens(client):
    a = client.post("/auth/session", json={"account_id": "acc-alice"}).json()
    b = client.post("/auth/session", json={"account_id": "acc-alice"}).json()
    assert a["token"] != b["token"]          # 每次发新令牌
    assert a["account_id"] == b["account_id"] == "acc-alice"


# ---------------------------------------------------------------- /auth/whoami
def test_whoami_no_token_is_local(client):
    r = client.get("/auth/whoami")
    assert r.status_code == 200
    j = r.json()
    assert j["account_id"] == "local"
    assert j["authenticated"] is False
    assert j["has_token"] is False
    assert j["token_valid"] is False


def test_whoami_valid_token(client):
    tok = client.post("/auth/session", json={"account_id": "acc-bob"}).json()["token"]
    r = client.get("/auth/whoami", headers={"X-Session-Token": tok})
    j = r.json()
    assert j["account_id"] == "acc-bob"
    assert j["authenticated"] is True
    assert j["has_token"] is True
    assert j["token_valid"] is True


def test_whoami_bogus_token_is_unknown(client):
    r = client.get("/auth/whoami", headers={"X-Session-Token": "bogus-token"})
    j = r.json()
    assert j["account_id"] == "unknown"
    assert j["authenticated"] is False
    assert j["has_token"] is True
    assert j["token_valid"] is False


# ---------------------------------------------------------------- 写入归属分桶
def test_fact_write_no_token_goes_local(client):
    r = client.post("/memory/fact", json={
        "subject": "我", "predicate": "喜欢", "obj": "鲸鱼",
        "confidence": 0.9, "shareable": False})
    assert r.status_code == 200
    assert r.json()["account_id"] == "local"
    acct = _mem(client).stats()["by_account"]["semantic"]
    assert acct.get("local", 0) >= 1


def test_fact_write_with_token_buckets_by_account(client):
    tok = client.post("/auth/session", json={"account_id": "acc-carol"}).json()["token"]
    # RBAC v2.0：/memory/fact 写需 user+，local(admin) 提权（分桶行为不受影响）
    client.post("/auth/set_role", json={"account_id": "acc-carol", "role": "user"})
    r = client.post("/memory/fact",
                    json={"subject": "我", "predicate": "喜欢", "obj": "星辰",
                          "confidence": 0.9, "shareable": False},
                    headers={"X-Session-Token": tok})
    assert r.status_code == 200
    assert r.json()["account_id"] == "acc-carol"
    acct = _mem(client).stats()["by_account"]["semantic"]
    assert acct.get("acc-carol", 0) == 1
    assert "local" not in acct          # 没写进 local 桶


def test_fact_write_bogus_token_goes_unknown_not_local(client):
    """RBAC v2.0：伪造令牌解析为 (unknown, guest)，写 fact 被 403 拦在门外——
    这本身就是「绝不污染 local」的保证（连 unknown 桶都进不去）。"""
    r = client.post("/memory/fact",
                    json={"subject": "x", "predicate": "y", "obj": "z"},
                    headers={"X-Session-Token": "bogus"})
    assert r.status_code == 403
    acct = _mem(client).stats()["by_account"]["semantic"]
    assert "local" not in acct and "unknown" not in acct   # 伪造令牌颗粒未入库


def test_two_accounts_bucket_independently(client):
    ta = client.post("/auth/session", json={"account_id": "acc-a"}).json()["token"]
    tb = client.post("/auth/session", json={"account_id": "acc-b"}).json()["token"]
    client.post("/auth/set_role", json={"account_id": "acc-a", "role": "user"})
    client.post("/auth/set_role", json={"account_id": "acc-b", "role": "user"})
    client.post("/memory/fact", json={"subject": "s", "predicate": "p", "obj": "1"},
                headers={"X-Session-Token": ta})
    client.post("/memory/fact", json={"subject": "s", "predicate": "p", "obj": "2"},
                headers={"X-Session-Token": ta})
    client.post("/memory/fact", json={"subject": "s", "predicate": "p", "obj": "3"},
                headers={"X-Session-Token": tb})
    acct = _mem(client).stats()["by_account"]["semantic"]
    assert acct["acc-a"] == 2
    assert acct["acc-b"] == 1


def test_list_memories_exposes_account_id(client):
    tok = client.post("/auth/session", json={"account_id": "acc-dave"}).json()["token"]
    client.post("/auth/set_role", json={"account_id": "acc-dave", "role": "user"})
    client.post("/memory/fact", json={"subject": "我", "predicate": "爱", "obj": "海"},
                headers={"X-Session-Token": tok})
    client.post("/memory/fact", json={"subject": "我", "predicate": "怕", "obj": "火"})
    items = client.get("/memory/list", params={"kind": "semantic"}).json()["items"]
    by_text = {i["text"]: i["account_id"] for i in items}
    assert by_text["我 爱 海"] == "acc-dave"
    assert by_text["我 怕 火"] == "local"


# ---------------------------------------------------------------- ascend 归属
def test_ascend_apply_milestone_buckets_by_account(client):
    tok = client.post("/auth/session", json={"account_id": "acc-eve"}).json()["token"]
    # v2.0：/ascend/apply 属系统侧（改共享人格）→ 需 admin。local(无令牌=admin) 提权。
    client.post("/auth/set_role", json={"account_id": "acc-eve", "role": "admin"})
    r = client.post("/ascend/apply",
                    json={"facts": [{"subject": "我", "predicate": "状态", "obj": "起飞"}],
                          "mark_ascended": True},
                    headers={"X-Session-Token": tok})
    assert r.status_code == 200
    assert r.json()["account_id"] == "acc-eve"
    assert "milestone" in r.json()["applied"]
    ba = _mem(client).stats()["by_account"]
    # 里程碑：episodic 与 semantic（「已飞升」事实）都应归 acc-eve
    assert ba["episodic"].get("acc-eve", 0) >= 1
    assert ba["semantic"].get("acc-eve", 0) >= 1
