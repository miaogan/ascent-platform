"""v2.0 三级角色（RBAC）+ 记忆隔离 契约测试。

钉住的权限矩阵（docs/architecture-and-roadmap-v2.md §4.1）：
- guest  访客：只读体验（/health /drive/emotions /room/announce GET 等），
  碰算力(/chat /tts /sing /emotion)或系统(persona/ascend/房管/流水线/用户管理) → 403
- user   用户：+ 算力功能 + 自己的记忆（/memory/list 仅自己 account_id）
- admin  管理员：+ 系统 + 全部记忆 + 用户管理

单机无感不变量：不带令牌 → (local, admin)，本机全部功能放行。
记忆库与账号库都用 :memory: 隔离。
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
    api_main._state["accounts_path"] = ":memory:"
    api_main._state["account_store"] = None
    api_main._state["startup_ts"] = 0
    yield TestClient(api_main.app)
    api_main._state.clear()


def _mk(client, account_id, role=None):
    """发令牌；可选用 local(admin) 提权到指定角色。返回该账户的 headers。"""
    tok = client.post("/auth/session", json={"account_id": account_id}).json()["token"]
    if role:
        r = client.post("/auth/set_role",
                        json={"account_id": account_id, "role": role})  # 无令牌=local admin
        assert r.status_code == 200, r.text
    return {"X-Session-Token": tok}


_P6 = {"identity": {"name": "鲸", "self_description": "存在", "origin": "海"},
       "voice": {}, "values": [], "boundaries": {}}


# ---------------------------------------------------------------- 单机无感
def test_no_token_is_local_admin_full_access(client):
    # 无令牌：whoami 是 local/admin
    j = client.get("/auth/whoami").json()
    assert j["account_id"] == "local" and j["role"] == "admin"
    # 本机能用算力(/chat 不因角色被 403)与系统(/persona GET)
    assert client.post("/chat", json={"user_input": "你好"}).status_code != 403
    assert client.get("/persona").status_code == 200
    assert client.get("/auth/users").status_code == 200


def test_local_cannot_be_demoted(client):
    r = client.post("/auth/set_role", json={"account_id": "local", "role": "guest"})
    assert r.status_code == 400
    assert "不能降权" in r.json()["detail"]


# ---------------------------------------------------------------- 身份解析
def test_whoami_guest_user_admin(client):
    g = _mk(client, "acc-g")
    assert client.get("/auth/whoami", headers=g).json()["role"] == "guest"
    u = _mk(client, "acc-u", role="user")
    assert client.get("/auth/whoami", headers=u).json()["role"] == "user"
    a = _mk(client, "acc-a", role="admin")
    assert client.get("/auth/whoami", headers=a).json()["role"] == "admin"


def test_unknown_token_is_guest(client):
    j = client.get("/auth/whoami", headers={"X-Session-Token": "bogus"}).json()
    assert j["account_id"] == "unknown" and j["role"] == "guest"


def test_new_account_defaults_guest(client):
    _mk(client, "acc-newbie")
    users = client.get("/auth/users").json()["users"]
    role = {u["account_id"]: u["role"] for u in users}["acc-newbie"]
    assert role == "guest"


# ---------------------------------------------------------------- guest：只读体验
@pytest.mark.parametrize("method,url,body", [
    ("post", "/chat", {"user_input": "hi"}),
    ("post", "/cortex/run", {"goal": "g"}),
    ("post", "/tts/speak", {"text": "x"}),
    ("post", "/sing/request", {"title": "t", "lyrics": "啦"}),
    ("post", "/drive/emotion", {"text": "x", "expr": "positive"}),
    ("post", "/persona", _P6),
    ("post", "/ascend/quiz", {"answers": ["a"]}),
    ("post", "/ascend/apply", {}),
    ("post", "/room/admin", {"action": "set_status", "user_id": "u", "nickname": "n"}),
    ("post", "/room/announce", {"text": "x"}),
    ("post", "/room/autorule", {"action": "add", "keyword": "k", "reply": "r"}),
    ("post", "/sing/clear", None),
    ("post", "/pipeline/run", {"step": "echo"}),
    ("get", "/auth/users", None),
    ("get", "/memory/list", None),
    ("get", "/memory/stats", None),
    ("get", "/memory/recall?query=x", None),
    ("post", "/memory/fact", {"subject": "s", "predicate": "p", "obj": "o"}),
    ("post", "/memory/narrative", {"text": "n"}),
    ("get", "/room/fans", None),
    ("get", "/room/autorule", None),
    ("get", "/pipeline/status", None),
    ("get", "/pipeline/log?step=echo", None),
])
def test_guest_forbidden_compute_and_system(client, method, url, body):
    g = _mk(client, "acc-g")
    resp = getattr(client, method)(url, json=body, headers=g) if body is not None \
        else getattr(client, method)(url, headers=g)
    assert resp.status_code == 403, f"{method} {url} guest 应 403，得 {resp.status_code}"
    assert "权限" in resp.json()["detail"] or "不可见" in resp.json()["detail"]


@pytest.mark.parametrize("url", [
    "/health", "/drive/emotions", "/room/announce",
    "/sing/status", "/persona", "/persona/list",
])
def test_guest_readonly_experience_allowed(client, url):
    """guest 只读体验端点应 200。注意 /persona 与 /persona/list 是脱敏版
    （admin 才回完整六段；guest 只回 public_card），只钉住状态码与脱敏。"""
    g = _mk(client, "acc-g")
    resp = client.get(url, headers=g)
    assert resp.status_code == 200, f"GET {url} guest 应能看，得 {resp.status_code}"
    if url == "/persona":
        j = resp.json()
        assert "public_card" in j          # 脱敏：只给 name+description 卡片
        assert "raw" not in j or not j["raw"]   # 不回六段原文/prompt


# ---------------------------------------------------------------- user：算力 + 自己的记忆
def test_user_can_use_compute(client):
    u = _mk(client, "acc-u", role="user")
    assert client.post("/chat", json={"user_input": "hi"}, headers=u).status_code != 403
    assert client.post("/tts/speak", json={"text": "x"}, headers=u).status_code != 403


def test_user_cannot_touch_system(client):
    u = _mk(client, "acc-u", role="user")
    assert client.post("/persona", json=_P6, headers=u).status_code == 403
    assert client.post("/ascend/apply", json={}, headers=u).status_code == 403
    assert client.post("/room/admin", json={"action": "set_status"}, headers=u).status_code == 403
    assert client.get("/auth/users", headers=u).status_code == 403


# ---------------------------------------------------------------- 记忆隔离
def test_memory_isolation_user_sees_only_own(client):
    ha = _mk(client, "acc-a", role="user")
    hb = _mk(client, "acc-b", role="user")
    client.post("/memory/fact", json={"subject": "A", "predicate": "爱", "obj": "苹果"}, headers=ha)
    client.post("/memory/fact", json={"subject": "B", "predicate": "爱", "obj": "香蕉"}, headers=hb)
    ra = client.get("/memory/list", params={"kind": "semantic"}, headers=ha).json()
    rb = client.get("/memory/list", params={"kind": "semantic"}, headers=hb).json()
    assert [i["text"] for i in ra["items"]] == ["A 爱 苹果"] and ra["scope"] == "acc-a"
    assert [i["text"] for i in rb["items"]] == ["B 爱 香蕉"] and rb["scope"] == "acc-b"


def test_memory_admin_sees_all(client):
    ha = _mk(client, "acc-a", role="user")
    client.post("/memory/fact", json={"subject": "A", "predicate": "爱", "obj": "苹果"}, headers=ha)
    client.post("/memory/fact", json={"subject": "L", "predicate": "住", "obj": "海里"})  # local 写
    rl = client.get("/memory/list", params={"kind": "semantic"}).json()  # 无令牌=admin
    texts = {i["text"] for i in rl["items"]}
    assert rl["scope"] == "all" and "A 爱 苹果" in texts and "L 住 海里" in texts


def test_memory_fact_write_returns_account(client):
    ha = _mk(client, "acc-a", role="user")
    r = client.post("/memory/fact", json={"subject": "s", "predicate": "p", "obj": "o"}, headers=ha)
    assert r.json()["account_id"] == "acc-a"


# ---------------------------------------------------------------- 角色管理端点
def test_set_role_escalation_flow(client):
    # guest → user 后能过 /chat；再 → admin 后能过 /persona
    h = _mk(client, "acc-x")
    assert client.post("/chat", json={"user_input": "hi"}, headers=h).status_code == 403
    client.post("/auth/set_role", json={"account_id": "acc-x", "role": "user"})
    assert client.post("/chat", json={"user_input": "hi"}, headers=h).status_code != 403
    assert client.post("/persona", json=_P6, headers=h).status_code == 403
    client.post("/auth/set_role", json={"account_id": "acc-x", "role": "admin"})
    assert client.post("/persona", json=_P6, headers=h).status_code != 403


def test_set_role_bad_role_400(client):
    r = client.post("/auth/set_role", json={"account_id": "acc-g", "role": "superuser"})
    assert r.status_code == 400


def test_set_role_non_admin_forbidden(client):
    u = _mk(client, "acc-u", role="user")
    r = client.post("/auth/set_role", json={"account_id": "acc-u", "role": "admin"}, headers=u)
    assert r.status_code == 403
