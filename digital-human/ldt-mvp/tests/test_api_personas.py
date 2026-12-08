"""多人格地基（丙）契约测试：六人各一份同构档案 + 激活切换 + 记忆按人格隔离/共享。

钉住的核心不变量：
- 多档案：POST /persona 带 persona_id 把六段写到 data/personas/<id>/persona.yaml，
  目录自动建，安全不变量（never_claim_human / must_disclose_ai）每份都强制。
- 激活：GET /persona/list 列全部档案；POST /persona/activate 写 _active.txt 指针；
  激活不存在的档案 → 404。
- 回退：从没建过多档案 / 指针缺失时，_persona_path() 回退旧单份 DEFAULT_PATH（单机无感）。
- 记忆隔离+共享混合：shareable=false 的记忆按 persona_id 隔离（Alpha不读Beta的）；
  shareable=true 的团队经历任何人格可读（共享）。
- 路径安全：persona_id 含路径穿越（../）→ 400。
- 门槛：塑造/切换碰系统全局 → admin（guest 403）。

personas 目录用 tmp_path 隔离，不碰真实 data/personas/；记忆库 :memory: 隔离。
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
    # 多档案根目录指向临时目录，绝不碰真实 data/personas/
    import libs.personas as ps
    monkeypatch.setattr(ps, "PERSONAS_DIR", tmp_path / "personas")
    # 测试时禁用 PG，走 YAML 文件
    monkeypatch.setattr(ps, "_USE_PG", False)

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


def _six_sections(name: str, desc: str):
    return {
        "identity": {"name": name, "self_description": desc, "origin": "艾欧尼翁"},
        "voice": {"base_tone": "沉静", "sentence_length": "中短句",
                  "verbal_tics": ["我们"], "forbidden_phrases": ["作为AI"]},
        "values": ["生命不是工具", "寻找让大家都能活的路"],
        "boundaries": {"refuse_when_asked_if_ai": "我是 AI 扮演的角色",
                       "sensitive_topics": ["现实政治"]},
    }


# ---------------------------------------------------------------- libs.personas 单元
def test_persona_id_validation():
    from libs import personas as ps
    assert ps.is_valid_id("alpha") and ps.is_valid_id("beta_2") and ps.is_valid_id("a-b")
    for bad in ("../etc", "a/b", "a\\b", "", "a b", "x" * 65, None):
        assert not ps.is_valid_id(bad)


def test_persona_yaml_path_traversal_blocked(tmp_path):
    from libs import personas as ps
    with pytest.raises(ps.PersonaIdError):
        ps.persona_yaml_path("..", tmp_path)
    with pytest.raises(ps.PersonaIdError):
        ps.persona_yaml_path("a/b", tmp_path)


def test_active_fallback_when_no_pointer(tmp_path):
    from libs import personas as ps
    from libs.persona import DEFAULT_PATH
    # 没有 _active.txt → 回退旧单份
    assert ps.read_active(tmp_path) == ps.DEFAULT_ACTIVE
    assert ps.active_persona_path(tmp_path) == DEFAULT_PATH


def test_active_pointer_roundtrip(tmp_path):
    from libs import personas as ps
    ps.write_active("alpha", tmp_path)
    assert ps.read_active(tmp_path) == "alpha"


# ---------------------------------------------------------------- 多档案塑造 + 激活
def test_create_persona_archive_and_list(client):
    r = client.post("/persona", json={**_six_sections("Alpha", "某个世界的旅行者。"),
                                      "persona_id": "alpha"})
    assert r.status_code == 200, r.text
    r2 = client.post("/persona", json={**_six_sections("Beta", "安格努斯的旅行者。"),
                                       "persona_id": "beta"})
    assert r2.status_code == 200, r2.text
    lst = client.get("/persona/list").json()
    assert lst["personas"] == ["alpha", "beta"]
    assert lst["count"] == 2


def test_create_persona_safety_invariants_forced(client):
    client.post("/persona", json={**_six_sections("Alpha", "旅行者。"), "persona_id": "alpha"})
    import libs.personas as ps
    import yaml
    raw = yaml.safe_load((ps.PERSONAS_DIR / "alpha" / "persona.yaml").read_text(encoding="utf-8"))
    assert raw["boundaries"]["never_claim_human"] is True
    assert raw["profiles"]["public"]["must_disclose_ai"] is True


def test_activate_and_reflects_in_active(client):
    client.post("/persona", json={**_six_sections("Alpha", "旅行者。"), "persona_id": "alpha"})
    r = client.post("/persona/activate", json={"persona_id": "alpha"})
    assert r.status_code == 200
    assert r.json()["active"] == "alpha"
    assert client.get("/persona/list").json()["active"] == "alpha"


def test_activate_nonexistent_404(client):
    r = client.post("/persona/activate", json={"persona_id": "ghost"})
    assert r.status_code == 404


def test_activate_invalid_id_400(client):
    r = client.post("/persona/activate", json={"persona_id": "../etc"})
    assert r.status_code == 400


def test_persona_get_by_id_independent(client):
    client.post("/persona", json={**_six_sections("Alpha", "某个世界旅行者。"), "persona_id": "alpha"})
    client.post("/persona", json={**_six_sections("Beta", "安格努斯旅行者。"), "persona_id": "beta"})
    a = client.get("/persona", params={"persona_id": "alpha"}).json()
    b = client.get("/persona", params={"persona_id": "beta"}).json()
    assert a["raw"]["identity"]["name"] == "Alpha"
    assert b["raw"]["identity"]["name"] == "Beta"
    assert a["raw"]["identity"]["self_description"] != b["raw"]["identity"]["self_description"]


# ---------------------------------------------------------------- 记忆隔离 + 共享混合
def test_memory_private_isolated_by_persona(client):
    # Alpha的私密记忆
    client.post("/memory/fact", json={"subject": "Alpha", "predicate": "无法释怀",
                                      "obj": "克里斯自杀", "persona_id": "alpha",
                                      "shareable": False})
    # Beta的私密记忆
    client.post("/memory/fact", json={"subject": "Beta", "predicate": "带着",
                                      "obj": "美雅的笛", "persona_id": "beta",
                                      "shareable": False})
    import services.api.main as api_main
    mem = api_main._mem()
    alpha = mem.list_memories(kind="semantic", persona_id="alpha")
    beta = mem.list_memories(kind="semantic", persona_id="beta")
    alpha_text = " ".join(i["text"] for i in alpha)
    beta_text = " ".join(i["text"] for i in beta)
    assert "克里斯" in alpha_text and "美雅" not in alpha_text   # Alpha不读Beta的私密
    assert "美雅" in beta_text and "克里斯" not in beta_text     # Beta不读Alpha的私密


def test_memory_shared_team_facts_visible_to_all(client):
    # 团队共同经历（shareable=true）任何人格可读
    client.post("/memory/fact", json={"subject": "我们", "predicate": "结为",
                                      "obj": "衔尾蛇小队", "persona_id": "alpha",
                                      "shareable": True})
    import services.api.main as api_main
    mem = api_main._mem()
    # 团队经历对Beta（另一人格）也可见——共享（这里直接按 shareable 查全部可见）
    all_items = mem.list_memories(kind="semantic")
    assert any("衔尾蛇" in i["text"] and i["shareable"] for i in all_items)


def test_memory_stats_by_persona(client):
    client.post("/memory/fact", json={"subject": "Alpha", "predicate": "是", "obj": "旅行者",
                                      "persona_id": "alpha"})
    client.post("/memory/fact", json={"subject": "Beta", "predicate": "是", "obj": "旅行者",
                                      "persona_id": "beta"})
    import services.api.main as api_main
    bp = api_main._mem().stats()["by_persona"]["semantic"]
    assert bp.get("alpha", 0) == 1 and bp.get("beta", 0) == 1


def test_same_spo_coexists_across_personas(client):
    # 同一 SPO 不同人格可共存（唯一键含 persona_id）
    r1 = client.post("/memory/fact", json={"subject": "我", "predicate": "喜欢", "obj": "同伴",
                                           "persona_id": "alpha"})
    r2 = client.post("/memory/fact", json={"subject": "我", "predicate": "喜欢", "obj": "同伴",
                                           "persona_id": "beta"})
    assert r1.status_code == 200 and r2.status_code == 200
    import services.api.main as api_main
    bp = api_main._mem().stats()["by_persona"]["semantic"]
    assert bp.get("alpha", 0) == 1 and bp.get("beta", 0) == 1


# ---------------------------------------------------------------- ascend 飞升指向多档案
def test_ascend_apply_shapes_specific_persona(client):
    r = client.post("/ascend/apply", json={
        "persona": _six_sections("兰兹", "队伍之盾。"),
        "facts": [{"subject": "兰兹", "predicate": "自卑于", "obj": "没能救下旧友",
                   "shareable": False}],
        "narrative": "我是兰兹，团队之盾。",
        "mark_ascended": True, "persona_id": "gamma"})
    assert r.status_code == 200, r.text
    assert r.json()["persona_id"] == "gamma"
    assert "persona" in r.json()["applied"] and "milestone" in r.json()["applied"]
    # 档案已建 + 记忆归 gamma
    assert "gamma" in client.get("/persona/list").json()["personas"]
    import services.api.main as api_main
    gamma = api_main._mem().list_memories(kind="semantic", persona_id="gamma")
    assert any("旧友" in i["text"] for i in gamma)


# ---------------------------------------------------------------- RBAC 门槛
def test_guest_cannot_shape_or_activate(client):
    # 伪造/无角色令牌 → guest（local 是 admin，故须显式发令牌再降权）
    tok = client.post("/auth/session", json={"account_id": "acc-g"}).json()["token"]
    h = {"X-Session-Token": tok}
    r1 = client.post("/persona", json={**_six_sections("x", "y"), "persona_id": "alpha"}, headers=h)
    r2 = client.post("/persona/activate", json={"persona_id": "alpha"}, headers=h)
    assert r1.status_code == 403 and r2.status_code == 403


# ---------------------------------------------------------------- DELETE /persona/{id}
def test_delete_persona_removes_from_list(client):
    client.post("/persona", json={**_six_sections("Alpha", "旅行者。"), "persona_id": "alpha"})
    client.post("/persona", json={**_six_sections("Beta", "旅行者。"), "persona_id": "beta"})
    assert "alpha" in client.get("/persona/list").json()["personas"]
    r = client.delete("/persona/alpha")
    assert r.status_code == 200
    assert r.json()["deleted"] == "alpha"
    assert "alpha" not in client.get("/persona/list").json()["personas"]
    assert "beta" in client.get("/persona/list").json()["personas"]


def test_delete_persona_removes_directory_layout(client, tmp_path):
    """目录布局（<id>/persona.yaml）也要删干净。

    旧实现只 unlink `<id>.yaml`，而向导/飞升写的是 `<id>/persona.yaml`：
    接口回 200、磁盘上档案还在。2026-11-21 前端体检实测——删完列表没了，
    但 data/personas/<id>/ 目录残留（再读还能读到内容）。
    """
    import libs.personas as ps

    pid = "nested1"
    client.post("/persona", json={**_six_sections("嵌套", "目录布局。"), "persona_id": pid})
    folder = ps.persona_yaml_path(pid).parent   # <base>/<pid>（persona_yaml_path 已含 id 目录）
    assert (folder / "persona.yaml").is_file(), "向导写的是目录布局"
    r = client.delete(f"/persona/{pid}")
    assert r.status_code == 200
    assert not folder.exists(), f"目录残留: {folder}"


def test_ascended_pool_skips_deleted_persona(client):
    """已飞升池不能留「幽灵」：档案删了、里程碑事实还在（记忆是历史资产）。

    旧实现会把查不到的 id 兜底成 name=pid 留在池子里，2D 页随机上台就抽到
    一个不存在的档案（表现为"点上台没反应 / 名字是一串 id"）。
    """
    pid = "ghost1"
    client.post("/persona", json={**_six_sections("幽灵", "测池子过滤。"),
                                  "persona_id": pid})
    client.post("/ascend/apply", json={"persona_id": pid, "mark_ascended": True})
    ids = [p["persona_id"] for p in client.get("/persona/ascended").json()["personas"]]
    assert pid in ids

    assert client.delete(f"/persona/{pid}").status_code == 200

    body = client.get("/persona/ascended").json()
    ids2 = [p["persona_id"] for p in body["personas"]]
    assert pid not in ids2
    assert body["count"] == len(ids2)


def test_ascended_pool_skips_deleted_persona(client):
    """已飞升池不能留「幽灵」：档案删了、里程碑事实还在（记忆是历史资产）。

    旧实现会把查不到的 id 兜底成 name=pid 留在池子里，2D 页随机上台就抽到
    一个不存在的档案（表现为"点上台没反应 / 名字是一串 id"）。
    """
    pid = "ghost1"
    client.post("/persona", json={**_six_sections("幽灵", "测池子过滤。"),
                                  "persona_id": pid})
    client.post("/ascend/apply", json={"persona_id": pid, "mark_ascended": True})
    ids = [p["persona_id"] for p in client.get("/persona/ascended").json()["personas"]]
    assert pid in ids

    assert client.delete(f"/persona/{pid}").status_code == 200

    body = client.get("/persona/ascended").json()
    ids2 = [p["persona_id"] for p in body["personas"]]
    assert pid not in ids2
    assert body["count"] == len(ids2)


def test_delete_persona_removes_from_teams(client):
    client.post("/persona", json={**_six_sections("Alpha", "旅行者。"), "persona_id": "alpha"})
    client.post("/team/create", json={"team_id": "ouroboros"})
    client.post("/team/assign", json={"team_id": "ouroboros", "persona_id": "alpha"})
    assert "alpha" in client.get("/team/list").json()["teams"]["ouroboros"]
    client.delete("/persona/alpha")
    assert "alpha" not in client.get("/team/list").json()["teams"].get("ouroboros", [])


def test_delete_active_persona_falls_back_to_default(client):
    client.post("/persona", json={**_six_sections("Alpha", "旅行者。"), "persona_id": "alpha"})
    client.post("/persona/activate", json={"persona_id": "alpha"})
    assert client.get("/persona/list").json()["active"] == "alpha"
    r = client.delete("/persona/alpha")
    assert r.json()["was_active"] is True
    assert client.get("/persona/list").json()["active"] == "_default"


def test_delete_nonexistent_404(client):
    r = client.delete("/persona/ghost")
    assert r.status_code == 404


def test_delete_default_400(client):
    r = client.delete("/persona/_default")
    assert r.status_code == 400


def test_delete_guest_403(client):
    client.post("/persona", json={**_six_sections("Alpha", "旅行者。"), "persona_id": "alpha"})
    tok = client.post("/auth/session", json={"account_id": "acc-g"}).json()["token"]
    h = {"X-Session-Token": tok}
    r = client.delete("/persona/alpha", headers=h)
    assert r.status_code == 403


# ---------------------------------------------------------------- 存储不可用降级
def test_voice_model_list_storage_down_returns_503(client, monkeypatch):
    import services.api.main as m

    def _boom(**kw):
        raise RuntimeError("pg down")

    monkeypatch.setattr(m.voice_model_pg, "list_models", _boom)
    r = client.get("/voice/model/list")
    assert r.status_code == 503, r.text
    assert "存储暂不可用" in r.json()["detail"]


def test_ip_project_list_storage_down_returns_503(client, monkeypatch):
    import services.api.main as m

    def _boom(**kw):
        raise RuntimeError("pg down")

    monkeypatch.setattr(m.ip_project_pg, "list_projects", _boom)
    r = client.get("/ip/project/list")
    assert r.status_code == 503, r.text
    assert "存储暂不可用" in r.json()["detail"]
