# -*- coding: utf-8 -*-
"""B-1 账号体系：口令登录 / 注册 / 登出 / 访客 + 来源感知的 RBAC。

B 场景（局域网多端）的最小安全地基。钉住的不变量：

1. **回环来源**：不带令牌 = 本机 owner（admin）——本地浏览器开发可直接使用，零适配。
2. **非回环来源**：不带令牌 = 匿名访客（guest），**不再是 admin**。
   这是把「本机任意进程都能提权」收口到「只有本机能」，也是网关必须透传真实 IP 的原因。
3. **口令账号**不能用 `/auth/session`（无密码）领令牌，否则等于绕过登录接管账号。
4. 会话落库：登出/改密能精确吊销，重启不掉。
5. 角色矩阵：admin（用户管理/系统）> user（算力/写记忆）> guest（只读）。

测试场景按「1 管理员 + 2 注册用户 + 3 访客」铺开。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ADMIN_PWD = "admin-pwd-123"


@pytest.fixture
def client(tmp_path, monkeypatch):
    import libs.personas as ps
    monkeypatch.setattr(ps, "PERSONAS_DIR", tmp_path / "personas")
    monkeypatch.setattr(ps, "_USE_PG", False)
    # 让引导管理员走可复现路径（不带环境变量时只有默认库才会随机生成）
    monkeypatch.setenv("LDT_ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.delenv("LDT_ALLOW_REGISTRATION", raising=False)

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
    with TestClient(api_main.app) as c:
        yield c
    api_main._state.clear()


def _login(client, account: str, password: str) -> str:
    r = client.post("/auth/login", json={"account_id": account, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _hdr(token: str) -> dict[str, str]:
    return {"X-Session-Token": token}


REMOTE = {"X-Forwarded-For": "192.168.1.50"}      # 模拟经网关转发的局域网设备


@pytest.fixture
def staffed(client):
    """铺开测试场景：1 管理员 + 2 注册用户 + 3 访客。"""
    admin = _login(client, "admin", ADMIN_PWD)
    users = {}
    for name in ("alice", "bob"):
        r = client.post("/auth/register",
                        json={"account_id": name, "password": f"{name}-pwd-1",
                              "role": "user", "label": name},
                        headers=_hdr(admin))
        assert r.status_code == 200, r.text
        users[name] = _login(client, name, f"{name}-pwd-1")
    guests = []
    for i in range(3):
        r = client.post("/auth/guest", json={"label": f"客厅{i}"})
        assert r.status_code == 200, r.text
        guests.append(r.json()["token"])
    return {"admin": admin, "users": users, "guests": guests}


# ---------------------------------------------------------------- 登录
def test_bootstrap_admin_can_login(client):
    r = client.post("/auth/login", json={"account_id": "admin", "password": ADMIN_PWD})
    assert r.status_code == 200
    d = r.json()
    assert d["role"] == "admin"
    assert d["token"] and d["expires_ms"] > d["issued_ms"]


def test_wrong_password_is_401_and_message_is_uniform(client):
    r = client.post("/auth/login", json={"account_id": "admin", "password": "nope"})
    assert r.status_code == 401
    assert r.json()["detail"] == "账号或密码不正确"
    r2 = client.post("/auth/login", json={"account_id": "ghost", "password": "nope"})
    assert r2.status_code == 401
    assert r2.json()["detail"] == r.json()["detail"]      # 不透露账号是否存在


def test_password_account_cannot_get_token_without_password(client, staffed):
    """已设口令的账号，/auth/session 必须拒绝——否则等于绕过登录。"""
    r = client.post("/auth/session", json={"account_id": "alice"})
    assert r.status_code == 403
    assert "login" in r.json()["detail"]


def test_local_account_cannot_claim_token(client):
    r = client.post("/auth/session", json={"account_id": "local"})
    assert r.status_code == 400


# ---------------------------------------------------------------- 注册
def test_register_requires_admin_from_remote(client, staffed):
    """局域网匿名访客不能自己造号（回环缺省 admin 是刻意保留的）。"""
    r = client.post("/auth/register",
                    json={"account_id": "mallory", "password": "mallory-1"},
                    headers=REMOTE)
    assert r.status_code == 403


def test_register_rejects_guest_token(client, staffed):
    r = client.post("/auth/register",
                    json={"account_id": "mallory", "password": "mallory-1"},
                    headers=_hdr(staffed["guests"][0]))
    assert r.status_code == 403


def test_register_duplicate_is_409(client, staffed):
    r = client.post("/auth/register",
                    json={"account_id": "alice", "password": "whatever-1"},
                    headers=_hdr(staffed["admin"]))
    assert r.status_code == 409


def test_register_short_password_is_400(client, staffed):
    r = client.post("/auth/register",
                    json={"account_id": "carol", "password": "123"},
                    headers=_hdr(staffed["admin"]))
    assert r.status_code == 400


# ---------------------------------------------------------------- 权限矩阵
def test_permission_matrix_admin_user_guest(client, staffed):
    admin, alice = staffed["admin"], staffed["users"]["alice"]
    guest = staffed["guests"][0]

    # admin：用户管理与系统
    assert client.get("/auth/users", headers=_hdr(admin)).status_code == 200
    assert client.post("/auth/set_role", json={"account_id": "bob", "role": "user"},
                       headers=_hdr(admin)).status_code == 200

    # user：能写自己的记忆，但不能管用户
    fact = {"subject": "Alice", "predicate": "喜欢", "obj": "海"}
    assert client.post("/memory/fact", json=fact, headers=_hdr(alice)).status_code == 200
    assert client.get("/auth/users", headers=_hdr(alice)).status_code == 403
    assert client.post("/auth/set_role", json={"account_id": "bob", "role": "admin"},
                       headers=_hdr(alice)).status_code == 403

    # guest：只读，不能写
    assert client.get("/auth/whoami", headers=_hdr(guest)).json()["role"] == "guest"
    assert client.post("/memory/fact", json=fact, headers=_hdr(guest)).status_code == 403


def test_three_guests_are_independent_accounts(client, staffed):
    ids = []
    for tok in staffed["guests"]:
        ids.append(client.get("/auth/whoami", headers=_hdr(tok)).json()["account_id"])
    assert len(set(ids)) == 3
    assert all(i.startswith("guest-") for i in ids)


def test_all_six_clients_see_one_shared_world(client, staffed):
    """B 场景的核心：六个身份看到的「谁是谁」各自独立，但世界是同一个。"""
    admin = client.get("/auth/whoami", headers=_hdr(staffed["admin"])).json()
    assert admin["account_id"] == "admin" and admin["role"] == "admin"

    users = client.get("/auth/users", headers=_hdr(staffed["admin"])).json()
    roles = {u["account_id"]: u["role"] for u in users["users"]}
    assert roles["admin"] == "admin"
    assert roles["alice"] == roles["bob"] == "user"
    assert sum(1 for r in roles.values() if r == "guest") >= 3


# ---------------------------------------------------------------- 来源感知（收口提权）
def test_remote_without_token_is_guest_not_admin(client):
    j = client.get("/auth/whoami", headers=REMOTE).json()
    assert j["account_id"] == "unknown"
    assert j["role"] == "guest"
    assert j["source"] == "remote"


def test_remote_cannot_escalate_without_token(client):
    r = client.post("/auth/set_role", json={"account_id": "evil", "role": "admin"},
                    headers=REMOTE)
    assert r.status_code == 403


def test_loopback_without_token_is_still_admin(client):
    j = client.get("/auth/whoami").json()
    assert j["account_id"] == "local"
    assert j["role"] == "admin"
    assert j["source"] == "local"


# ---------------------------------------------------------------- 登出 / 改密
def test_logout_revokes_token(client, staffed):
    alice = staffed["users"]["alice"]
    assert client.get("/auth/whoami", headers=_hdr(alice)).json()["role"] == "user"
    r = client.post("/auth/logout", headers=_hdr(alice))
    assert r.status_code == 200 and r.json()["revoked"] is True
    after = client.get("/auth/whoami", headers=_hdr(alice)).json()
    assert after["account_id"] == "unknown" and after["role"] == "guest"


def test_logout_is_idempotent(client, staffed):
    tok = staffed["users"]["bob"]
    client.post("/auth/logout", headers=_hdr(tok))
    assert client.post("/auth/logout", headers=_hdr(tok)).json()["revoked"] is False


def test_password_change_revokes_old_sessions(client, staffed):
    alice = staffed["users"]["alice"]
    r = client.post("/auth/password",
                    json={"old_password": "alice-pwd-1", "new_password": "alice-pwd-2"},
                    headers=_hdr(alice))
    assert r.status_code == 200
    assert r.json()["revoked_sessions"] >= 1
    assert client.get("/auth/whoami", headers=_hdr(alice)).json()["role"] == "guest"  # 旧令牌已失效
    new_tok = _login(client, "alice", "alice-pwd-2")
    assert client.get("/auth/whoami", headers=_hdr(new_tok)).json()["role"] == "user"
    assert client.post("/auth/login",
                       json={"account_id": "alice",
                             "password": "alice-pwd-1"}).status_code == 401


def test_password_change_requires_old_password(client, staffed):
    r = client.post("/auth/password",
                    json={"old_password": "wrong", "new_password": "alice-pwd-3"},
                    headers=_hdr(staffed["users"]["alice"]))
    assert r.status_code == 403


# ---------------------------------------------------------------- 旧库迁移
def test_old_schema_is_migrated_in_place(tmp_path):
    """v2.0 前的 accounts.db 只有 4 列；真实库不能重建，只能就地补列。"""
    import sqlite3

    from libs.accounts import AccountStore

    db = tmp_path / "accounts.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE account ("
                " account_id TEXT PRIMARY KEY,"
                " role TEXT NOT NULL DEFAULT 'guest',"
                " label TEXT NOT NULL DEFAULT '',"
                " created_ms INTEGER NOT NULL)")
    con.execute("INSERT INTO account VALUES ('old','user','旧账号',1)")
    con.commit()
    con.close()

    store = AccountStore(db)
    assert store.get("old")["role"] == "user"          # 老数据还在
    store.set_password("old", "old-pwd-1")             # 补列后可设口令
    assert store.check_password("old", "old-pwd-1")
    token = store.open_session("old")
    assert store.resolve_session(token) == "old"
    assert store.revoke_session(token) is True
    assert store.resolve_session(token) is None
