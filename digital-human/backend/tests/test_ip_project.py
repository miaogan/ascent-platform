"""IP 集团队流水线（/ip/project/*）三角色 RBAC + 状态机契约测试。

矩阵：
  admin  全量 CRUD + validate + apply（灌库）+ archive/delete 任何人的 IP 集
  user   CRUD 自己的 IP 集 + 加角色 + 补六段 + dry-run 校验（不能 apply）
  guest  完全不可见（一律 403；灌库后的成品人格走 /persona/list 脱敏公开）

流水线：新建 → 加角色 → 补六段 → dry-run 校验 → 灌库 → 版本调整重灌 → 归档

注意：本测试要求 PostgreSQL 容器 ldt-postgres 运行中（localhost:5432, db=ldt）。
ip_project_pg 直接连 PG，无 fallback——跳过条件：PG 不可达。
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
        from libs import ip_project_pg
        with ip_project_pg._connect():
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _pg_available(),
                                reason="PostgreSQL 未运行（需要 docker ldt-postgres）")


@pytest.fixture
def client(tmp_path, monkeypatch):
    import services.api.main as api_main
    from libs import ip_project_pg
    monkeypatch.setattr(ip_project_pg, "ROOT", tmp_path)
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
def cleanup_ip_projects():
    """每个测试后清掉 ip_project 测试数据（slug 以 t- 开头）。

    顺手清灌库产物：apply 会把测试人格写进 personas/teams/team_members、
    测试事实写进 semantic——只删 ip_project 表会残留（2026-10-25 PG 实测
    抓到的历史污染：t-apply1 等团队和灌库员等事实留在真实库）。
    顺序：先删成员（外键）→ 团队 → semantic 事实；人格由测试内
    delete_persona_pg 自清，此处兜底删一次（幂等）。
    """
    yield
    try:
        from libs import ip_project_pg
        with ip_project_pg._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM ip_project WHERE slug LIKE 't-%%'")
                cur.execute(
                    "DELETE FROM team_members WHERE team_id LIKE 't-%'"
                    " OR persona_id LIKE '%apply1' OR persona_id LIKE 'seeded%'"
                    " OR persona_id LIKE 'reapply%'")
                cur.execute("DELETE FROM teams WHERE team_id LIKE 't-%'")
                cur.execute(
                    "DELETE FROM semantic WHERE team_id LIKE 't-%'"
                    " OR persona_id LIKE '%apply1' OR persona_id LIKE 'seeded%'"
                    " OR persona_id LIKE 'reapply%'")
                cur.execute(
                    "DELETE FROM personas WHERE persona_id LIKE '%apply1'"
                    " OR persona_id LIKE 'seeded%' OR persona_id LIKE 'reapply%'")
            conn.commit()
    except Exception:
        pass


def _session(client: TestClient, account_id: str, role: str = "guest") -> dict:
    """发会话令牌并把账号抬到指定角色。返回 headers。"""
    r = client.post("/auth/session", json={"account_id": account_id})
    assert r.status_code == 200
    token = r.json()["token"]
    if role != "guest":
        client.post("/auth/set_role", json={"account_id": account_id, "role": role})
    return {"X-Session-Token": token}


def _mk_project(client: TestClient, slug: str, headers: dict | None = None,
                name: str = "测试IP") -> str:
    """建一个 IP 集，返回 project_id。"""
    r = client.post("/ip/project",
                    json={"name": name, "slug": slug, "description": "d",
                          "team_name": "测试团"},
                    headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["project"]["project_id"]


def _fill_char(client: TestClient, project_id: str, persona_id: str,
               name: str, headers: dict | None = None) -> str:
    """加角色 + 补合法六段，返回 char_id。"""
    r = client.post(f"/ip/project/{project_id}/character",
                    json={"persona_id": persona_id, "name": name,
                          "role_desc": "定位"}, headers=headers)
    assert r.status_code == 200, r.text
    cid = r.json()["character"]["char_id"]
    r = client.post(f"/ip/character/{cid}/draft",
                    json={
                        "identity": {"name": name, "self_description": f"我是{name}",
                                     "origin": "测试"},
                        "voice": {"base_tone": "冷静", "forbidden_phrases": ["亲"]},
                        "values": ["诚实"],
                        "boundaries": {"never_claim_human": True,
                                       "refuse_when_asked_if_ai": "我是AI"},
                        "profile_private": {"openness": 0.8, "self_disclosure": "high",
                                            "may_ask_personal": True},
                        "profile_public": {"openness": 0.2, "self_disclosure": "low",
                                           "may_ask_personal": False},
                        "facts": [{"subject": name, "predicate": "属于",
                                   "obj": "测试IP"}],
                    }, headers=headers)
    assert r.status_code == 200, r.text
    return cid


# ================================================================ 创建
def test_guest_cannot_create_project(client):
    g = _session(client, "acc-g")
    r = client.post("/ip/project",
                    json={"name": "x", "slug": "t-guest1"}, headers=g)
    assert r.status_code == 403


def test_user_can_create_own_project(client):
    u = _session(client, "acc-u", role="user")
    pid = _mk_project(client, "t-u1", headers=u, name="用户的IP")
    r = client.get("/ip/project/list", headers=u)
    assert any(p["project_id"] == pid for p in r.json()["projects"])
    assert r.json()["role"] == "user"


def test_admin_can_create_project(client):
    # 无令牌 = local admin
    pid = _mk_project(client, "t-a1")
    r = client.get("/ip/project/list")
    assert any(p["project_id"] == pid for p in r.json()["projects"])


def test_slug_validated(client):
    r = client.post("/ip/project", json={"name": "x", "slug": "Bad Slug!!"})
    assert r.status_code == 400
    assert "slug" in r.json()["detail"].lower()


def test_slug_unique(client):
    _mk_project(client, "t-dup1")
    r = client.post("/ip/project", json={"name": "y", "slug": "t-dup1"})
    assert r.status_code == 400  # UNIQUE 冲突


# ================================================================ 可见性
def test_guest_list_forbidden(client):
    g = _session(client, "acc-g")
    assert client.get("/ip/project/list", headers=g).status_code == 403


def test_user_sees_only_own(client):
    ua = _session(client, "acc-a", role="user")
    ub = _session(client, "acc-b", role="user")
    _mk_project(client, "t-own-a", headers=ua)
    _pb = _mk_project(client, "t-own-b", headers=ub)
    ra = client.get("/ip/project/list", headers=ua).json()["projects"]
    slugs = {p["slug"] for p in ra}
    assert "t-own-a" in slugs and "t-own-b" not in slugs


def test_user_cannot_see_others_detail(client):
    ua = _session(client, "acc-a", role="user")
    ub = _session(client, "acc-b", role="user")
    pa = _mk_project(client, "t-sec-a", headers=ua)
    r = client.get(f"/ip/project/{pa}", headers=ub)
    assert r.status_code == 403


def test_admin_sees_all(client):
    u = _session(client, "acc-u", role="user")
    _mk_project(client, "t-adm-see", headers=u)
    r = client.get("/ip/project/list")  # 无令牌 = admin
    assert any(p["slug"] == "t-adm-see" for p in r.json()["projects"])


# ================================================================ 角色流水线
def test_add_character_transitions_to_building(client):
    pid = _mk_project(client, "t-flow1")
    assert client.get(f"/ip/project/{pid}").json()["project"]["state"] == "draft"
    _fill_char(client, pid, "hero1", "主角")
    r = client.get(f"/ip/project/{pid}").json()
    assert r["project"]["state"] == "building"
    assert r["characters"][0]["state"] == "drafted"


def test_validate_ok_makes_ready(client):
    pid = _mk_project(client, "t-flow2")
    _fill_char(client, pid, "hero2", "主角二")
    r = client.post(f"/ip/project/{pid}/validate")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["project_state"] == "ready"


def test_validate_catches_bad_persona(client):
    """缺 never_claim_human=true 的人格应被 dry-run 拦下（安全不变量）。"""
    pid = _mk_project(client, "t-bad1")
    r = client.post(f"/ip/project/{pid}/character",
                    json={"persona_id": "badguy", "name": "坏角色"})
    cid = r.json()["character"]["char_id"]
    client.post(f"/ip/character/{cid}/draft", json={
        "identity": {"name": "坏", "self_description": "x"},
        "voice": {"base_tone": "x", "forbidden_phrases": ["亲"]},
        "values": ["x"],
        "boundaries": {"never_claim_human": False,  # ← 违反安全不变量
                       "refuse_when_asked_if_ai": "y"},
    })
    r = client.post(f"/ip/project/{pid}/validate")
    assert r.json()["ok"] is False
    errs = r.json()["results"][0]["errors"]
    assert any("never_claim_human" in e for e in errs)
    assert r.json()["project_state"] == "building"  # 没过，停在 building


def test_cannot_apply_before_ready(client):
    pid = _mk_project(client, "t-notready")
    _fill_char(client, pid, "hero3", "主角三")
    # 不 validate，直接 apply → 400（building 状态）
    r = client.post(f"/ip/project/{pid}/apply")
    assert r.status_code == 400
    assert "不可灌库" in r.json()["detail"] or "先 validate" in r.json()["detail"]


def test_apply_seeds_persona_and_team(client):
    pid = _mk_project(client, "t-apply1")
    _fill_char(client, pid, "seeded1", "灌库员")
    client.post(f"/ip/project/{pid}/validate")
    r = client.post(f"/ip/project/{pid}/apply")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] and j["seeded"] == ["seeded1"] and j["team"] == "t-apply1"
    # 灌库产物验证
    from libs.persona_pg import load_persona_pg, list_teams_pg
    per = load_persona_pg("seeded1")
    assert per.identity.name == "灌库员"
    assert "seeded1" in list_teams_pg().get("t-apply1", [])
    # 项目状态
    assert client.get(f"/ip/project/{pid}").json()["project"]["state"] == "applied"
    # 清理 persona（不污染真实库）
    from libs.persona_pg import delete_persona_pg
    delete_persona_pg("seeded1")


def test_apply_idempotent_reapply(client):
    """版本调整：applied 后可回 building 改设定，重新 apply。"""
    pid = _mk_project(client, "t-reapply")
    _fill_char(client, pid, "reapply1", "一版")
    client.post(f"/ip/project/{pid}/validate")
    r1 = client.post(f"/ip/project/{pid}/apply")
    assert r1.json()["apply_count"] == 1
    # 直接重灌（applied 可再 apply）
    r2 = client.post(f"/ip/project/{pid}/apply")
    assert r2.status_code == 200 and r2.json()["apply_count"] == 2
    from libs.persona_pg import delete_persona_pg
    delete_persona_pg("reapply1")


# ================================================================ RBAC：apply 仅 admin
def test_user_cannot_apply(client):
    u = _session(client, "acc-u", role="user")
    pid = _mk_project(client, "t-uapply", headers=u)
    _fill_char(client, pid, "uapply1", "用户角色", headers=u)
    client.post(f"/ip/project/{pid}/validate", headers=u)
    r = client.post(f"/ip/project/{pid}/apply", headers=u)
    assert r.status_code == 403


def test_admin_can_apply_others(client):
    u = _session(client, "acc-u", role="user")
    pid = _mk_project(client, "t-adminapply", headers=u)
    _fill_char(client, pid, "adminapply1", "别人建的", headers=u)
    client.post(f"/ip/project/{pid}/validate", headers=u)
    r = client.post(f"/ip/project/{pid}/apply")  # 无令牌 = admin
    assert r.status_code == 200
    from libs.persona_pg import delete_persona_pg
    delete_persona_pg("adminapply1")


# ================================================================ 归档/删除
def test_archive_then_delete(client):
    pid = _mk_project(client, "t-del1")
    # 非 archived 不可删
    r = client.delete(f"/ip/project/{pid}")
    assert r.status_code == 400
    # 归档后可删
    client.post(f"/ip/project/{pid}/archive")
    r = client.delete(f"/ip/project/{pid}")
    assert r.status_code == 200
    assert client.get(f"/ip/project/{pid}").status_code == 404


def test_audit_trail(client):
    pid = _mk_project(client, "t-audit1")
    _fill_char(client, pid, "audit1", "审计员")
    client.post(f"/ip/project/{pid}/validate")
    r = client.get(f"/ip/project/{pid}/audit")
    actions = [a["action"] for a in r.json()["audit"]]
    assert "create_project" in actions
    assert "add_char" in actions
    assert "draft_char" in actions
    assert "validate_char" in actions


# ================================================================ 外在维度（声音 + 外貌）
def _mk_voice_model(client: TestClient, model_id_slug: str,
                    headers: dict | None = None) -> str:
    """写入一条产品到共享版本的稳定 ID 映射。"""
    from libs import ip_project_pg, nexusflow_voice

    version_id = f"shared-{model_id_slug}"
    mapping = {
        "persona_id": "voice-persona",
        "reference_asset_id": f"ref-{model_id_slug}",
        "voice_profile_id": f"profile-{model_id_slug}",
        "voice_model_version_id": version_id,
        "product_id": "alt_cunningham",
        "account_id": "local",
        "project_id": "test-project",
        "transcript": "",
        "engine": "voxcpm2",
        "reference_duration_ms": 3000,
    }
    path = nexusflow_voice._mapping_path(ip_project_pg.ROOT, "voice-persona")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(__import__("json").dumps(mapping), encoding="utf-8")
    return version_id


def _cleanup_voice_model(model_id: str):
    try:
        from libs import ip_project_pg, nexusflow_voice
        path = nexusflow_voice._mapping_path(ip_project_pg.ROOT, "voice-persona")
        if path.is_file():
            path.unlink()
    except Exception:
        pass


def test_link_voice_ok(client):
    vmid = _mk_voice_model(client, "lv1")
    pid = _mk_project(client, "t-lv1")
    cid = _fill_char(client, pid, "lvchar1", "声音员")
    r = client.post(f"/ip/character/{cid}/link_voice",
                    json={"voice_model_id": vmid})
    assert r.status_code == 200
    c = r.json()["character"]
    assert c["voice_model_id"] == vmid
    assert c["readiness"]["voice"] is True
    assert c["readiness"]["persona"] is False  # 未 validate
    _cleanup_voice_model(vmid)


def test_link_voice_rejects_nonexistent(client):
    pid = _mk_project(client, "t-lv2")
    cid = _fill_char(client, pid, "lvchar2", "声音员二")
    r = client.post(f"/ip/character/{cid}/link_voice",
                    json={"voice_model_id": "vm-nonexist"})
    assert r.status_code == 400
    assert "不存在" in r.json()["detail"]


def test_link_voice_rejects_unmapped_version(client):
    """产品不能凭空关联一个没有共享映射的旧本地模型 ID。"""
    pid = _mk_project(client, "t-lv3")
    cid = _fill_char(client, pid, "lvchar3", "声音员三")
    r = client.post(f"/ip/character/{cid}/link_voice",
                    json={"voice_model_id": "legacy-local-model"})
    assert r.status_code == 400
    assert "未映射" in r.json()["detail"]


def test_link_appearance_ok(client):
    pid = _mk_project(client, "t-la1")
    cid = _fill_char(client, pid, "lachar1", "外貌员")
    r = client.post(f"/ip/character/{cid}/link_appearance",
                    json={"portrait_path": "data/portraits/lachar1.png"})
    assert r.status_code == 200
    c = r.json()["character"]
    assert c["portrait_path"] == "data/portraits/lachar1.png"
    assert c["readiness"]["appearance"] is True


def test_readiness_soft_gate_in_validate(client):
    """外在未关联只警告不拦截（软门槛）：validate 仍 ok，但 warnings 含提示。"""
    pid = _mk_project(client, "t-soft1")
    _fill_char(client, pid, "soft1", "软门槛")
    r = client.post(f"/ip/project/{pid}/validate")
    j = r.json()
    assert j["ok"] is True   # 外在缺不拦截
    r0 = j["results"][0]
    assert r0["readiness"]["full_digital_human"] is False
    assert r0["readiness"]["label"] == "仅内在（文字对话）"
    warns = r0["warnings"]
    assert any("声音" in w for w in warns) and any("外貌" in w for w in warns)


def test_full_digital_human_readiness(client):
    """内外合一：六段过 + 声音 + 外貌 → 完整数字人。"""
    vmid = _mk_voice_model(client, "full1")
    pid = _mk_project(client, "t-full1")
    cid = _fill_char(client, pid, "full1", "完整人")
    client.post(f"/ip/character/{cid}/link_voice", json={"voice_model_id": vmid})
    client.post(f"/ip/character/{cid}/link_appearance",
                json={"portrait_path": "data/portraits/full1.png"})
    client.post(f"/ip/project/{pid}/validate")
    r = client.get(f"/ip/project/{pid}").json()
    rd = r["characters"][0]["readiness"]
    assert rd["persona"] and rd["voice"] and rd["appearance"]
    assert rd["full_digital_human"] is True
    assert rd["label"] == "完整数字人"
    assert "文字对话" in rd["capabilities"] and "唱歌" in rd["capabilities"] and "出镜" in rd["capabilities"]
    _cleanup_voice_model(vmid)
