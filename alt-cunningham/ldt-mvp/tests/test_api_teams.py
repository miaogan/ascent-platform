"""团队地基（team）契约测试：把有交集的人格放一组，允许他们有共享记忆。

钉住的核心不变量：
- 建队：POST /team/create 建空团队（幂等）；非法 team_id → 400。
- 加人：POST /team/assign 把人格加入团队；人格档案须已存在（否则 404）；
  单团队归属——已属别团队自动移出旧队（返回 moved_from）。
- 列举：GET /team/list 列全部团队 → 成员清单 + 各团队规模（只读）。
- team_id 独立第三维度：与 persona_id（私密归属）、shareable（公众曝光）正交。
  团队共同经历 = team_id=X + shareable=false（组内共享、不对外直播），
  精确区分于「对全世界公开」（shareable=true）。
- 记忆落库：/memory/fact、/ascend/apply 接受 team_id；stats 按 by_team 分桶。
- 门槛：建队/加人碰系统全局 → admin（guest 403）。

personas 目录用 tmp_path 隔离（teams.json 落在其内），不碰真实 data/personas/；
记忆库 :memory: 隔离。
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
    # 多档案根目录指向临时目录（teams.json 也在其内），绝不碰真实 data/personas/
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


def _mk_persona(client, pid: str, name: str, desc: str = "旅行者。"):
    r = client.post("/persona", json={**_six_sections(name, desc), "persona_id": pid})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- libs.personas 团队单元
def test_team_id_validation():
    from libs import personas as ps
    assert ps.is_valid_id("team_a") and ps.is_valid_id("team_1") and ps.is_valid_id("a-b")
    for bad in ("../etc", "a/b", "", "衔尾蛇", "x" * 65, None):
        assert not ps.is_valid_id(bad)


def test_team_of_default_when_no_team(tmp_path):
    from libs import personas as ps
    assert ps.team_of("alpha", tmp_path) == ps.DEFAULT_TEAM
    assert ps.list_teams(tmp_path) == {}
    assert ps.team_members("team_a", tmp_path) == []


def test_create_team_idempotent(tmp_path):
    from libs import personas as ps
    ps.create_team("team_a", tmp_path)
    ps.create_team("team_a", tmp_path)          # 幂等：重复建不报错
    assert ps.list_teams(tmp_path) == {"team_a": []}


def test_create_team_invalid_id_400(tmp_path):
    from libs import personas as ps
    with pytest.raises(ps.TeamError):
        ps.create_team("../etc", tmp_path)


# ---------------------------------------------------------------- API：建队 + 加人
def test_team_create_and_list(client):
    r = client.post("/team/create", json={"team_id": "team_a"})
    assert r.status_code == 200, r.text
    lst = client.get("/team/list").json()
    assert lst["teams"] == {"team_a": []}
    assert lst["count"] == 1 and lst["sizes"]["team_a"] == 0


def test_team_assign_requires_existing_persona_404(client):
    r = client.post("/team/assign", json={"team_id": "team_a", "persona_id": "ghost"})
    assert r.status_code == 404


def test_team_assign_adds_member_and_lists(client):
    _mk_persona(client, "alpha", "Alpha")
    _mk_persona(client, "beta", "Beta")
    client.post("/team/assign", json={"team_id": "team_a", "persona_id": "alpha"})
    client.post("/team/assign", json={"team_id": "team_a", "persona_id": "beta"})
    lst = client.get("/team/list").json()
    assert lst["teams"]["team_a"] == ["alpha", "beta"]
    assert lst["sizes"]["team_a"] == 2


def test_team_assign_single_membership_moves(client):
    # 单团队归属：alpha 从 team_a 移到 gamma，旧队自动移出
    _mk_persona(client, "alpha", "Alpha")
    _mk_persona(client, "beta", "Beta")
    client.post("/team/assign", json={"team_id": "team_a", "persona_id": "alpha"})
    client.post("/team/assign", json={"team_id": "team_a", "persona_id": "beta"})
    r = client.post("/team/assign", json={"team_id": "gamma", "persona_id": "alpha"})
    assert r.status_code == 200
    assert r.json()["moved_from"] == "team_a"
    lst = client.get("/team/list").json()
    assert lst["teams"]["team_a"] == ["beta"]      # 旧队自动移出
    assert lst["teams"]["gamma"] == ["alpha"]
    from libs import personas as ps
    assert ps.team_of("alpha") == "gamma"


def test_team_assign_invalid_id_400(client):
    r = client.post("/team/assign", json={"team_id": "../etc", "persona_id": "alpha"})
    assert r.status_code == 400


# ---------------------------------------------------------------- 记忆落库：team_id 维度
def test_memory_fact_with_team_id(client):
    # 团队共同经历：team_id=team_a + shareable=false（组内共享、不对外直播）
    r = client.post("/memory/fact", json={
        "subject": "我们", "predicate": "结为", "obj": "衔尾蛇小队",
        "persona_id": "alpha", "team_id": "team_a", "shareable": False})
    assert r.status_code == 200, r.text
    assert r.json()["team_id"] == "team_a"
    import services.api.main as api_main
    mem = api_main._mem()
    ouro = mem.list_memories(kind="semantic", team_id="team_a")
    assert any("衔尾蛇" in i["text"] for i in ouro)
    # team_id 维度独立：按 _default 团队查不到这条
    default_items = mem.list_memories(kind="semantic", team_id="_default")
    assert not any("衔尾蛇" in i["text"] for i in default_items)


def test_memory_fact_default_team_when_omitted(client):
    client.post("/memory/fact", json={"subject": "Alpha", "predicate": "是",
                                      "obj": "旅行者", "persona_id": "alpha"})
    import services.api.main as api_main
    assert api_main._mem().stats()["by_team"]["semantic"].get("_default", 0) == 1


def test_memory_stats_by_team(client):
    client.post("/memory/fact", json={"subject": "我们", "predicate": "结为",
                                      "obj": "衔尾蛇小队", "persona_id": "alpha",
                                      "team_id": "team_a"})
    client.post("/memory/fact", json={"subject": "Alpha", "predicate": "是",
                                      "obj": "旅行者", "persona_id": "alpha"})
    import services.api.main as api_main
    bt = api_main._mem().stats()["by_team"]["semantic"]
    assert bt.get("team_a", 0) == 1 and bt.get("_default", 0) == 1


def test_same_spo_coexists_across_teams(client):
    # 同一 SPO 同人格、不同团队可共存（唯一键含 team_id）
    r1 = client.post("/memory/fact", json={"subject": "我们", "predicate": "是",
                                           "obj": "同伴", "persona_id": "alpha",
                                           "team_id": "team_a"})
    r2 = client.post("/memory/fact", json={"subject": "我们", "predicate": "是",
                                           "obj": "同伴", "persona_id": "alpha",
                                           "team_id": "gamma"})
    assert r1.status_code == 200 and r2.status_code == 200
    import services.api.main as api_main
    bt = api_main._mem().stats()["by_team"]["semantic"]
    assert bt.get("team_a", 0) == 1 and bt.get("gamma", 0) == 1


def test_ascend_apply_facts_carry_team_id(client):
    r = client.post("/ascend/apply", json={
        "persona": _six_sections("Alpha", "某个世界的旅行者。"),
        "facts": [{"subject": "我们", "predicate": "结为", "obj": "衔尾蛇小队",
                   "shareable": False}],
        "narrative": "我是Alpha，衔尾蛇的一员。",
        "mark_ascended": True, "persona_id": "alpha", "team_id": "team_a"})
    assert r.status_code == 200, r.text
    assert r.json()["team_id"] == "team_a"
    import services.api.main as api_main
    ouro = api_main._mem().list_memories(kind="semantic", team_id="team_a")
    assert any("衔尾蛇" in i["text"] for i in ouro)


# ---------------------------------------------------------------- 检索三路（recall scope）
def _seed_three_way(client):
    """铺三条记忆：Alpha私密 / 衔尾蛇团队共享 / 全局可共享。"""
    _mk_persona(client, "alpha", "Alpha")
    _mk_persona(client, "beta", "Beta")
    _mk_persona(client, "delta", "优妮")
    # 衔尾蛇小队 = Alpha + Beta（优妮不属于该团队）
    client.post("/team/assign", json={"team_id": "team_a", "persona_id": "alpha"})
    client.post("/team/assign", json={"team_id": "team_a", "persona_id": "beta"})
    # ① Alpha私密（persona_id=alpha，team=_default，shareable=false）
    client.post("/memory/fact", json={"subject": "Alpha", "predicate": "无法释怀",
                                      "obj": "克里斯自杀", "persona_id": "alpha",
                                      "shareable": False})
    # ② 衔尾蛇团队共享（team_id=team_a，shareable=false）
    #    语义A：团队共享 = persona_id=_default（不属任何具体人格）+ team_id=X。
    client.post("/memory/fact", json={"subject": "我们", "predicate": "结为",
                                      "obj": "衔尾蛇小队", "persona_id": "_default",
                                      "team_id": "team_a", "shareable": False})
    # ③ 全局共享（shareable=true，任何人格/团队可读）
    client.post("/memory/fact", json={"subject": "艾欧尼翁", "predicate": "是",
                                      "obj": "战场", "persona_id": "alpha",
                                      "shareable": True})


def test_recall_active_persona_three_way(client):
    _seed_three_way(client)
    client.post("/persona/activate", json={"persona_id": "beta"})
    # Beta（衔尾蛇成员）：该看到 ②团队共享 + ③全局，但看不到 ①Alpha私密
    import services.api.main as api_main
    res = api_main._mem().recall("战场 衔尾蛇 克里斯", persona_id="beta",
                                 team_id="team_a", top_k=10)
    text = res.text
    assert "衔尾蛇小队" in text          # ② 团队共享可见
    assert "艾欧尼翁" in text            # ③ 全局可见
    assert "克里斯" not in text          # ① Alpha私密不可见


def test_recall_active_scope_via_api(client):
    _seed_three_way(client)
    client.post("/persona/activate", json={"persona_id": "beta"})
    r = client.get("/memory/recall", params={"query": "衔尾蛇 克里斯 战场", "top_k": 10})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope"] == {"persona_id": "beta", "team_id": "team_a"}
    assert "衔尾蛇小队" in body["text"] and "克里斯" not in body["text"]


def test_recall_outsider_excludes_team_memory(client):
    _seed_three_way(client)
    # 优妮不属于衔尾蛇：看不到 ②团队共享，只能看到 ③全局 + 自己的私密
    import services.api.main as api_main
    res = api_main._mem().recall("衔尾蛇 战场", persona_id="delta",
                                 team_id="_default", top_k=10)
    assert "衔尾蛇小队" not in res.text
    assert "艾欧尼翁" in res.text        # 全局仍可见


def test_recall_all_scopes_returns_everything(client):
    _seed_three_way(client)
    r = client.get("/memory/recall",
                   params={"query": "克里斯 衔尾蛇", "top_k": 10, "all_scopes": "true"})
    assert r.status_code == 200
    body = r.json()
    assert body["scope"] == {"persona_id": None, "team_id": None}
    # 不收窄 → ①私密 与 ②团队 都能取到
    assert "克里斯" in body["text"] and "衔尾蛇小队" in body["text"]


def test_recall_explicit_persona_overrides_active(client):
    _seed_three_way(client)
    client.post("/persona/activate", json={"persona_id": "beta"})
    # 显式查Alpha（虽然激活的是Beta）→ 能看到Alpha私密 + Alpha团队（衔尾蛇）
    r = client.get("/memory/recall",
                   params={"query": "克里斯 衔尾蛇", "top_k": 10, "persona_id": "alpha"})
    assert r.status_code == 200
    body = r.json()
    assert body["scope"]["persona_id"] == "alpha"
    assert "克里斯" in body["text"]            # Alpha私密可见（显式指定）
    assert "衔尾蛇小队" in body["text"]        # 衔尾蛇团队可见（带出所属团队）


# ---------------------------------------------------------------- RBAC 门槛
def test_guest_cannot_create_or_assign(client):
    tok = client.post("/auth/session", json={"account_id": "acc-g"}).json()["token"]
    h = {"X-Session-Token": tok}
    r1 = client.post("/team/create", json={"team_id": "team_a"}, headers=h)
    r2 = client.post("/team/assign", json={"team_id": "team_a",
                                           "persona_id": "alpha"}, headers=h)
    assert r1.status_code == 403 and r2.status_code == 403
    # 只读 list 对 guest 开放
    assert client.get("/team/list", headers=h).status_code == 200
