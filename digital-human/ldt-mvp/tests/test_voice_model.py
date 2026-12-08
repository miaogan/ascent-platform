"""精调流水线（/voice/model/*）三角色 RBAC 契约测试。

矩阵：
  admin  全量 CRUD + 任意 train + publish/archive/delete 任何人的模型
  user   CRUD 自己的模型 + train 自己的 + 试听自己的 demo（不能 publish）
  guest  只读已发布列表 + 试听已发布 demo（不能创建/上传/训练）

注意：本测试要求 PostgreSQL 容器 ldt-postgres 运行中（localhost:5432, db=ldt）。
voice_model_pg 直接连 PG，无 fallback——跳过条件：PG 不可达。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def _pg_available() -> bool:
    try:
        from libs import voice_model_pg
        with voice_model_pg._connect():
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _pg_available(),
                                reason="PostgreSQL 未运行（需要 docker ldt-postgres）")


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


@pytest.fixture(autouse=True)
def cleanup_voice_models():
    """每个测试后清掉 voice_model 测试数据（避免污染真实库）。"""
    yield
    try:
        from libs import voice_model_pg
        with voice_model_pg._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM voice_model WHERE model_id LIKE 'vm-test-%'")
            conn.commit()
    except Exception:
        pass


def _session(client: TestClient, account_id: str, role: str = "guest") -> str:
    """发会话令牌并把账号抬到指定角色。返回 token。"""
    r = client.post("/auth/session", json={"account_id": account_id})
    assert r.status_code == 200
    token = r.json()["token"]
    if role != "guest":
        # 用 local admin 提权
        import services.api.main as api_main
        api_main._accounts().set_role(account_id, role)
    return token


def _auth(token: str) -> dict:
    return {"X-Session-Token": token}


# ---------------------------------------------------------------- 模型创建（user+）
def test_guest_cannot_create_model(client):
    token = _session(client, "acc-guest-1", "guest")
    r = client.post("/voice/model",
                    json={"name": "测试模型", "base_engine": "cosyvoice2"},
                    headers=_auth(token))
    assert r.status_code == 403
    assert "user" in r.json()["detail"]


def test_user_can_create_model(client):
    token = _session(client, "acc-user-1", "user")
    r = client.post("/voice/model",
                    json={"name": "用户模型", "description": "测试",
                          "base_engine": "cosyvoice2", "train_mode": "quick"},
                    headers=_auth(token))
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True
    m = d["model"]
    assert m["model_id"].startswith("vm-")
    assert m["account_id"] == "acc-user-1"
    assert m["state"] == "draft"
    assert m["base_engine"] == "cosyvoice2"
    # 清理
    _cleanup_model(m["model_id"])


def test_admin_can_create_model(client):
    token = _session(client, "acc-admin-1", "admin")
    r = client.post("/voice/model",
                    json={"name": "管理员模型", "base_engine": "gpt_sovits",
                          "train_mode": "full"},
                    headers=_auth(token))
    assert r.status_code == 200
    _cleanup_model(r.json()["model"]["model_id"])


def _cleanup_model(model_id: str):
    """直接把测试模型标记成 test- 前缀，让 cleanup fixture 删掉。"""
    try:
        from libs import voice_model_pg
        with voice_model_pg._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE voice_model SET model_id=%s WHERE model_id=%s",
                    (model_id.replace("vm-", "vm-test-"), model_id))
                # 同步更新关联表
                cur.execute(
                    "UPDATE voice_train_job SET model_id=%s WHERE model_id=%s",
                    (model_id.replace("vm-", "vm-test-"), model_id))
                cur.execute(
                    "UPDATE voice_model_audit SET model_id=%s WHERE model_id=%s",
                    (model_id.replace("vm-", "vm-test-"), model_id))
            conn.commit()
    except Exception:
        pass


# ---------------------------------------------------------------- 列表权限
def test_guest_only_sees_published(client):
    """guest 只能看已发布的模型。"""
    user_token = _session(client, "acc-owner", "user")
    # user 建一个 draft 模型
    r = client.post("/voice/model",
                    json={"name": "私有模型", "base_engine": "cosyvoice2"},
                    headers=_auth(user_token))
    assert r.status_code == 200
    mid = r.json()["model"]["model_id"]

    guest_token = _session(client, "acc-guest-2", "guest")
    r = client.get("/voice/model/list", headers=_auth(guest_token))
    assert r.status_code == 200
    models = r.json()["models"]
    # guest 看不到 draft 状态的
    assert all(m["state"] == "published" for m in models)
    assert not any(m["model_id"] == mid for m in models)
    _cleanup_model(mid)


def test_user_sees_own_and_published(client):
    """user 能看到自己的 + 已发布的。"""
    user1 = _session(client, "acc-user-a", "user")
    user2 = _session(client, "acc-user-b", "user")

    # user1 建模型
    r = client.post("/voice/model",
                    json={"name": "A的模型", "base_engine": "cosyvoice2"},
                    headers=_auth(user1))
    mid_a = r.json()["model"]["model_id"]

    # user2 列表里看不到 user1 的 draft 模型
    r = client.get("/voice/model/list", headers=_auth(user2))
    models = r.json()["models"]
    assert not any(m["model_id"] == mid_a for m in models)
    _cleanup_model(mid_a)


def test_admin_sees_all(client):
    """admin 看全部。"""
    user_token = _session(client, "acc-user-c", "user")
    admin_token = _session(client, "acc-admin-2", "admin")

    r = client.post("/voice/model",
                    json={"name": "用户的draft", "base_engine": "cosyvoice2"},
                    headers=_auth(user_token))
    mid = r.json()["model"]["model_id"]

    r = client.get("/voice/model/list", headers=_auth(admin_token))
    models = r.json()["models"]
    assert any(m["model_id"] == mid for m in models)
    _cleanup_model(mid)


# ---------------------------------------------------------------- 详情查看
def test_user_cannot_see_others_draft(client):
    """user 不能看别人未发布的模型。"""
    user1 = _session(client, "acc-owner-x", "user")
    user2 = _session(client, "acc-stranger", "user")

    r = client.post("/voice/model",
                    json={"name": "私有", "base_engine": "cosyvoice2"},
                    headers=_auth(user1))
    mid = r.json()["model"]["model_id"]

    r = client.get(f"/voice/model/{mid}", headers=_auth(user2))
    assert r.status_code == 403
    _cleanup_model(mid)


def test_guest_cannot_see_draft(client):
    """guest 不能看 draft 模型详情。"""
    user_token = _session(client, "acc-owner-y", "user")
    guest_token = _session(client, "acc-guest-3", "guest")

    r = client.post("/voice/model",
                    json={"name": "未发布", "base_engine": "cosyvoice2"},
                    headers=_auth(user_token))
    mid = r.json()["model"]["model_id"]

    r = client.get(f"/voice/model/{mid}", headers=_auth(guest_token))
    assert r.status_code == 403
    _cleanup_model(mid)


# ---------------------------------------------------------------- 上传素材（仅属主/admin）
def test_user_cannot_upload_to_others_model(client):
    """user 不能给别人的模型上传素材。"""
    owner = _session(client, "acc-owner-z", "user")
    stranger = _session(client, "acc-stranger-2", "user")

    r = client.post("/voice/model",
                    json={"name": "别人的模型", "base_engine": "cosyvoice2"},
                    headers=_auth(owner))
    mid = r.json()["model"]["model_id"]

    r = client.post(f"/voice/model/{mid}/upload",
                    json={"ref_audio_path": "/tmp/x.wav", "duration_s": 30,
                          "ref_text": "测试转录"},
                    headers=_auth(stranger))
    assert r.status_code == 403
    _cleanup_model(mid)


def test_quick_mode_material_threshold(client):
    """quick 模式素材时长校验（5~600s）。"""
    token = _session(client, "acc-user-mat", "user")
    r = client.post("/voice/model",
                    json={"name": "素材门槛测试", "base_engine": "cosyvoice2",
                          "train_mode": "quick"},
                    headers=_auth(token))
    mid = r.json()["model"]["model_id"]

    # 太短
    r = client.post(f"/voice/model/{mid}/upload",
                    json={"ref_audio_path": "/tmp/x.wav", "duration_s": 3,
                          "ref_text": "测试"},
                    headers=_auth(token))
    assert r.status_code == 400
    assert "5s~600s" in r.json()["detail"]

    # 合格
    r = client.post(f"/voice/model/{mid}/upload",
                    json={"ref_audio_path": "/tmp/x.wav", "duration_s": 300,
                          "ref_text": "完整的转录"},
                    headers=_auth(token))
    assert r.status_code == 200
    _cleanup_model(mid)


def test_full_mode_material_threshold(client):
    """full 模式素材时长校验（≥1800s）。"""
    token = _session(client, "acc-user-full", "user")
    r = client.post("/voice/model",
                    json={"name": "full模式", "base_engine": "gpt_sovits",
                          "train_mode": "full"},
                    headers=_auth(token))
    mid = r.json()["model"]["model_id"]

    r = client.post(f"/voice/model/{mid}/upload",
                    json={"ref_audio_path": "/tmp/x.wav", "duration_s": 600,
                          "ref_text": "不够长"},
                    headers=_auth(token))
    assert r.status_code == 400
    assert "1800s" in r.json()["detail"]
    _cleanup_model(mid)


# ---------------------------------------------------------------- 训练触发
def test_train_requires_material(client):
    """未上传素材不能训练。"""
    token = _session(client, "acc-user-t1", "user")
    r = client.post("/voice/model",
                    json={"name": "无素材", "base_engine": "cosyvoice2"},
                    headers=_auth(token))
    mid = r.json()["model"]["model_id"]

    r = client.post(f"/voice/model/{mid}/train",
                    json={"executor": "placeholder"},
                    headers=_auth(token))
    assert r.status_code == 400
    assert "先上传参考音" in r.json()["detail"]
    _cleanup_model(mid)


def test_user_cannot_train_others_model(client):
    """user 不能训练别人的模型。"""
    owner = _session(client, "acc-owner-t", "user")
    stranger = _session(client, "acc-stranger-3", "user")

    r = client.post("/voice/model",
                    json={"name": "别人的模型", "base_engine": "cosyvoice2"},
                    headers=_auth(owner))
    mid = r.json()["model"]["model_id"]
    client.post(f"/voice/model/{mid}/upload",
                json={"ref_audio_path": "/tmp/x.wav", "duration_s": 300,
                      "ref_text": "转录"},
                headers=_auth(owner))

    r = client.post(f"/voice/model/{mid}/train",
                    json={"executor": "placeholder"},
                    headers=_auth(stranger))
    assert r.status_code == 403
    _cleanup_model(mid)


def test_admin_can_train_any_model(client):
    """admin 能训练任何人的模型。"""
    owner = _session(client, "acc-owner-t2", "user")
    admin = _session(client, "acc-admin-3", "admin")

    r = client.post("/voice/model",
                    json={"name": "用户的模型", "base_engine": "cosyvoice2"},
                    headers=_auth(owner))
    mid = r.json()["model"]["model_id"]
    client.post(f"/voice/model/{mid}/upload",
                json={"ref_audio_path": "/tmp/x.wav", "duration_s": 300,
                      "ref_text": "转录"},
                headers=_auth(owner))

    r = client.post(f"/voice/model/{mid}/train",
                    json={"executor": "placeholder"},
                    headers=_auth(admin))
    assert r.status_code == 200
    assert r.json()["job_id"].startswith("vtj-")
    _cleanup_model(mid)


# ---------------------------------------------------------------- 发布（仅 admin）
def test_user_cannot_publish(client):
    """user 不能发布自己的模型（发布是审核动作）。"""
    token = _session(client, "acc-user-p", "user")
    r = client.post("/voice/model",
                    json={"name": "待发布", "base_engine": "cosyvoice2"},
                    headers=_auth(token))
    mid = r.json()["model"]["model_id"]

    # 即使走到 ready 状态，user 也不能 publish
    # （这里没真训练，所以模型是 draft，publish 会报状态错——先测权限就够）
    r = client.post(f"/voice/model/{mid}/publish", headers=_auth(token))
    assert r.status_code == 403
    _cleanup_model(mid)


def test_guest_cannot_publish(client):
    """guest 完全不能 publish。"""
    token = _session(client, "acc-guest-p", "guest")
    r = client.post("/voice/model/vm-fake/publish", headers=_auth(token))
    assert r.status_code == 403


# ---------------------------------------------------------------- 状态机
def test_state_transition_draft_to_training(client):
    """draft → training 状态转移合法。"""
    token = _session(client, "acc-user-st", "user")
    r = client.post("/voice/model",
                    json={"name": "状态机测试", "base_engine": "cosyvoice2"},
                    headers=_auth(token))
    mid = r.json()["model"]["model_id"]
    client.post(f"/voice/model/{mid}/upload",
                json={"ref_audio_path": "/tmp/x.wav", "duration_s": 300,
                      "ref_text": "转录"},
                headers=_auth(token))

    r = client.post(f"/voice/model/{mid}/train",
                    json={"executor": "placeholder"},
                    headers=_auth(token))
    assert r.status_code == 200

    r = client.get(f"/voice/model/{mid}", headers=_auth(token))
    assert r.json()["model"]["state"] == "training"
    _cleanup_model(mid)


def test_cannot_retrain_while_training(client):
    """训练中不能再发起训练（防并发）。"""
    token = _session(client, "acc-user-cc", "user")
    r = client.post("/voice/model",
                    json={"name": "并发测试", "base_engine": "cosyvoice2"},
                    headers=_auth(token))
    mid = r.json()["model"]["model_id"]
    client.post(f"/voice/model/{mid}/upload",
                json={"ref_audio_path": "/tmp/x.wav", "duration_s": 300,
                      "ref_text": "转录"},
                headers=_auth(token))
    client.post(f"/voice/model/{mid}/train",
                json={"executor": "placeholder"},
                headers=_auth(token))

    # 再次训练应该失败（状态机先拦截：training 状态不可训练）
    r = client.post(f"/voice/model/{mid}/train",
                    json={"executor": "placeholder"},
                    headers=_auth(token))
    assert r.status_code == 400
    detail = r.json()["detail"]
    # 两种拦截都合法：状态机拦截 或 防并发拦截
    assert ("不可发起训练" in detail) or ("进行中的训练任务" in detail)
    _cleanup_model(mid)


# ---------------------------------------------------------------- 审计
def test_audit_trail(client):
    """所有状态变更都写审计。"""
    token = _session(client, "acc-user-audit", "user")
    r = client.post("/voice/model",
                    json={"name": "审计测试", "base_engine": "cosyvoice2"},
                    headers=_auth(token))
    mid = r.json()["model"]["model_id"]
    client.post(f"/voice/model/{mid}/upload",
                json={"ref_audio_path": "/tmp/x.wav", "duration_s": 300,
                      "ref_text": "转录"},
                headers=_auth(token))

    r = client.get(f"/voice/model/{mid}/audit", headers=_auth(token))
    assert r.status_code == 200
    audit = r.json()["audit"]
    actions = [a["action"] for a in audit]
    assert "create" in actions
    assert "upload" in actions
    _cleanup_model(mid)
