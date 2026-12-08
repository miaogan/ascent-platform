"""讨论组（group）契约测试：跨 IP 多人格临时会话圈。

钉住的核心不变量：
- CRUD：/group/create /group/join /group/leave /group/delete /group/list。
- 成员校验：人格档案须已存在；一个人格可同时在多个讨论组（与 team 单归属不同）。
- 组记忆：用户的话+回复写 team_id=group:<gid> + persona_id=_default + shareable=false（语义A）。
- 对话调度：随机抽 N 个回复；可指定 persona_id；跨人格上下文（后面的能看到前面的）。
- 权限：create/join/leave/delete/chat 要 admin/user+，guest 403。
- 与 IP 团队隔离：组记忆不污染 IP 团队，反之亦然。

personas 目录用 tmp_path 隔离（groups.json 落在其内），记忆库 :memory: 隔离。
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
    import libs.personas as ps
    import libs.groups as gr
    monkeypatch.setattr(ps, "PERSONAS_DIR", tmp_path / "personas")
    monkeypatch.setattr(gr, "PERSONAS_DIR", tmp_path / "personas")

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
        "identity": {"name": name, "self_description": desc, "origin": "测试"},
        "voice": {"base_tone": "沉静", "sentence_length": "中短句",
                  "verbal_tics": ["嗯"], "forbidden_phrases": ["作为AI"]},
        "values": ["诚实"],
        "boundaries": {"refuse_when_asked_if_ai": "我是 AI 扮演的角色",
                       "sensitive_topics": ["现实政治"]},
    }


def _mk_persona(client, pid: str, name: str):
    r = client.post("/persona", json={**_six_sections(name, "测试人格"), "persona_id": pid})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- CRUD
class TestGroupCRUD:
    def test_create_empty(self, client):
        r = client.post("/group/create", json={"group_id": "g1"})
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True

    def test_create_with_members(self, client):
        _mk_persona(client, "v", "V")
        _mk_persona(client, "alpha", "Alpha")
        r = client.post("/group/create", json={"group_id": "mix", "members": ["v", "alpha"]})
        assert r.status_code == 200, r.text
        assert set(r.json()["members"]) == {"v", "alpha"}

    def test_create_idempotent_merges_members(self, client):
        _mk_persona(client, "v", "V")
        _mk_persona(client, "alpha", "Alpha")
        client.post("/group/create", json={"group_id": "mix", "members": ["v"]})
        r = client.post("/group/create", json={"group_id": "mix", "members": ["alpha"]})
        assert set(r.json()["members"]) == {"v", "alpha"}  # 幂等合并，不覆盖

    def test_create_invalid_member_404(self, client):
        r = client.post("/group/create", json={"group_id": "g1", "members": "ghost"})
        assert r.status_code == 422  # members 必须是 list

    def test_create_member_not_exist_404(self, client):
        r = client.post("/group/create", json={"group_id": "g1", "members": ["ghost"]})
        assert r.status_code == 404

    def test_join_and_leave(self, client):
        _mk_persona(client, "v", "V")
        client.post("/group/create", json={"group_id": "g1"})
        r = client.post("/group/join", json={"group_id": "g1", "persona_id": "v"})
        assert r.status_code == 200
        assert "v" in r.json()["members"]
        r = client.post("/group/leave", json={"group_id": "g1", "persona_id": "v"})
        assert r.json()["removed"] is True
        assert "v" not in r.json()["members"]

    def test_join_nonexistent_group_404(self, client):
        _mk_persona(client, "v", "V")
        r = client.post("/group/join", json={"group_id": "nope", "persona_id": "v"})
        assert r.status_code == 404

    def test_multi_group_membership(self, client):
        """一个人格可同时在多个讨论组（与 team 单归属不同）。"""
        _mk_persona(client, "v", "V")
        client.post("/group/create", json={"group_id": "g1"})
        client.post("/group/create", json={"group_id": "g2"})
        client.post("/group/join", json={"group_id": "g1", "persona_id": "v"})
        client.post("/group/join", json={"group_id": "g2", "persona_id": "v"})
        r = client.get("/group/list")
        assert "v" in r.json()["groups"]["g1"]["members"]
        assert "v" in r.json()["groups"]["g2"]["members"]

    def test_delete_group(self, client):
        client.post("/group/create", json={"group_id": "g1"})
        r = client.post("/group/delete", json={"group_id": "g1"})
        assert r.json()["deleted"] is True
        assert "g1" not in client.get("/group/list").json()["groups"]

    def test_guest_forbidden(self, client):
        """guest 碰组管理/对话 → 403（撞系统/算力）。"""
        tok = client.post("/auth/session", json={"account_id": "acc-g"}).json()["token"]
        g = {"X-Session-Token": tok}
        assert client.post("/group/create",
                           json={"group_id": "g1"}, headers=g).status_code == 403
        assert client.post("/group/chat",
                           json={"group_id": "g1", "text": "hi"}, headers=g).status_code == 403


# ---------------------------------------------------------------- 智能选人 + 智能接话
class TestGroupSmartPick:
    """智能选人：记忆相关度打分 + 随机扰动；智能接话：该不该有人接。"""

    def _setup_group(self, client, gid="g1", members=("v", "alpha")):
        for pid in members:
            _mk_persona(client, pid, pid)
        client.post("/group/create", json={"group_id": gid, "members": list(members)})

    def test_smart_pick_prefers_relevant_persona(self, client):
        """智能选人：话题命中某人格的记忆，应优先选它。"""
        self._setup_group(client, members=("v", "alpha"))
        import services.api.main as api_main
        mem = api_main._mem()
        # 给 alpha 灌一条和「死亡」相关的私密记忆（team_id=None，智能选人只看私密记忆）
        mem.add_fact("Alpha", "思考", "死亡与轮回", confidence=0.9,
                     persona_id="alpha", team_id=None)
        # 智能选人：问「死亡是什么」，应优先选 alpha（记忆命中）
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "死亡是什么", "smart": True, "n": 1})
        d = r.json()
        assert d["smart"] is True
        # 由于有 jitter 扰动，不是 100% 确定，但 alpha 被选中的概率应显著高于随机
        # 跑多次统计：10 次里 alpha 至少被选中 5 次
        hits = sum(1 for _ in range(10)
                   if client.post("/group/chat", json={
                       "group_id": "g1", "text": "死亡是什么", "smart": True, "n": 1
                   }).json()["responders"][0] == "alpha")
        assert hits >= 5, f"智能选人 10 次只命中 {hits} 次 alpha，期望 >=5"

    def test_smart_pick_fallback_to_random(self, client):
        """全部候选人记忆 miss 时，智能选人退化成纯随机。"""
        self._setup_group(client, members=("v", "alpha"))
        # 不灌任何记忆，问一个完全无关的话题
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "xyz123abc", "smart": True, "n": 1})
        d = r.json()
        assert d["smart"] is True
        assert d["responders"][0] in ("v", "alpha")  # 纯随机也能出结果

    def test_smart_pick_jitter_keeps_surprise(self, client):
        """随机扰动保留意外感：即使某人格分高，也不保证 100% 选中。"""
        self._setup_group(client, members=("v", "alpha"))
        import services.api.main as api_main
        mem = api_main._mem()
        # 给 alpha 灌一条高分私密记忆（team_id=None，智能选人只看私密记忆）
        mem.add_fact("Alpha", "思考", "存在主义", confidence=0.95,
                     persona_id="alpha", team_id=None)
        # 给 v 也灌一条相关记忆，让两人分数接近，扰动才有机会爆冷
        mem.add_fact("V", "思考", "存在主义", confidence=0.9,
                     persona_id="v", team_id=None)
        # 跑 50 次，v 至少被选中 1 次（扰动生效，不是纯 top-k）
        v_hits = sum(1 for _ in range(50)
                     if client.post("/group/chat", json={
                         "group_id": "g1", "text": "存在主义", "smart": True, "n": 1
                     }).json()["responders"][0] == "v")
        assert v_hits >= 1, f"50 次里 v 被选中 {v_hits} 次，扰动似乎没生效"

    def test_chain_reply_on_question_unanswered(self, client):
        """智能接话：问题悬而未决时，触发接话。"""
        self._setup_group(client, members=("v", "alpha"))
        import services.api.main as api_main
        mem = api_main._mem()
        # 灌一条私密记忆让 v 被智能选中（team_id=None，智能选人只看私密记忆）
        mem.add_fact("V", "说", "不知道", confidence=0.9,
                     persona_id="v", team_id=None)
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "生命是什么？", "smart": True, "n": 1})
        d = r.json()
        # 如果首轮回复很短/含糊，且组里还有人没说话，应触发接话
        if d.get("chain_reply"):
            assert d["chain_reply"]["persona_id"] != d["responders"][0]
            assert d["chain_reply"]["is_chain"] is True

    def test_chain_reply_on_mention(self, client):
        """智能接话：回复里点了剩下某成员的名字，触发接话。"""
        self._setup_group(client, members=("v", "alpha"))
        # 指定 v 先回复（内容里可能提到 alpha）
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "你们觉得生命是什么", "smart": True,
            "persona_id": "v", "n": 1})
        d = r.json()
        # 如果 v 的回复里提到了 alpha，且 smart=True，应触发接话
        if d.get("chain_reply"):
            assert d["chain_reply"]["persona_id"] == "alpha"

    def test_chain_reply_not_triggered_when_all_spoke(self, client):
        """智能接话：所有人都说过了，不再接话。"""
        self._setup_group(client, members=("v", "alpha"))
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "生命是什么？", "smart": True, "n": 2})
        d = r.json()
        # n=2 两人都说了，没有 remaining，不应有 chain_reply
        assert d.get("chain_reply") is None

    def test_smart_false_uses_pure_random(self, client):
        """smart=False 时回退纯随机，不触发智能接话。"""
        self._setup_group(client, members=("v", "alpha"))
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "生命是什么？", "smart": False, "n": 1})
        d = r.json()
        assert d["smart"] is False
        assert d.get("chain_reply") is None

    def test_chain_reply_writes_to_group_memory(self, client):
        """智能接话的回复也写进组共享记忆。"""
        self._setup_group(client, members=("v", "alpha"))
        import services.api.main as api_main
        from libs.groups import memory_team_id
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "生命是什么？", "smart": True, "n": 1})
        d = r.json()
        if d.get("chain_reply"):
            mem = api_main._mem()
            gid_team = memory_team_id("g1")
            r2 = mem.recall("生命", top_k=5, persona_id="alpha", team_id=gid_team)
            assert any("生命" in it.text for it in r2.facts + r2.episodes)
class TestGroupChat:
    def _setup_group(self, client, gid="g1", members=("v", "alpha")):
        for pid in members:
            _mk_persona(client, pid, pid)
        client.post("/group/create", json={"group_id": gid, "members": list(members)})

    def test_chat_random_one(self, client):
        self._setup_group(client)
        r = client.post("/group/chat", json={"group_id": "g1", "text": "你好"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["n"] == 1
        assert d["replies"][0]["persona_id"] in ("v", "alpha")
        assert d["replies"][0]["ok"] is True
        assert d["replies"][0]["reply"]

    def test_chat_specific_persona(self, client):
        self._setup_group(client)
        r = client.post("/group/chat",
                        json={"group_id": "g1", "text": "你好", "persona_id": "v"})
        assert r.json()["responders"] == ["v"]

    def test_chat_persona_not_in_group_400(self, client):
        self._setup_group(client)
        _mk_persona(client, "beta", "Beta")
        r = client.post("/group/chat",
                        json={"group_id": "g1", "text": "你好", "persona_id": "beta"})
        assert r.status_code == 400

    def test_chat_n_multiple(self, client):
        self._setup_group(client, members=("v", "alpha", "beta"))
        r = client.post("/group/chat", json={"group_id": "g1", "text": "你们怎么看", "n": 2})
        d = r.json()
        assert d["n"] == 2
        assert len(d["replies"]) == 2
        assert len({x["persona_id"] for x in d["replies"]}) == 2  # 两人不重复

    def test_chat_n_capped_by_members(self, client):
        self._setup_group(client, members=("v", "alpha"))
        r = client.post("/group/chat", json={"group_id": "g1", "text": "hi", "n": 99})
        assert r.json()["n"] == 2  # 顶到成员数

    def test_chat_empty_group_400(self, client):
        client.post("/group/create", json={"group_id": "g1"})
        r = client.post("/group/chat", json={"group_id": "g1", "text": "hi"})
        assert r.status_code == 400

    def test_chat_nonexistent_group_404(self, client):
        r = client.post("/group/chat", json={"group_id": "nope", "text": "hi"})
        assert r.status_code == 404

    def test_chat_restores_active_persona(self, client):
        """讨论组是临时会话，聊完还原激活人格。"""
        self._setup_group(client)
        import libs.personas as ps
        prev = ps.read_active()
        client.post("/group/chat", json={"group_id": "g1", "text": "你好", "persona_id": "v"})
        assert ps.read_active() == prev

    def test_group_memory_written(self, client):
        """组共享记忆写入：team_id=group:<gid> + persona_id=_default。"""
        self._setup_group(client)
        import services.api.main as api_main
        from libs.groups import memory_team_id
        client.post("/group/chat",
                    json={"group_id": "g1", "text": "今天聊聊存在主义", "persona_id": "v"})
        mem = api_main._mem()
        # 组共享视角：任意组成员 + team_id=group:g1 应能看到这条
        r = mem.recall("存在主义", top_k=5, persona_id="v", team_id=memory_team_id("g1"))
        assert any("存在主义" in it.text for it in r.facts + r.episodes) or "存在主义" in r.text

    def test_cross_persona_context(self, client):
        """跨人格上下文：v 说完后，alpha 在同一组里 recall 应能看到 v 说过的内容。"""
        self._setup_group(client)
        import services.api.main as api_main
        from libs.groups import memory_team_id
        client.post("/group/chat",
                    json={"group_id": "g1", "text": "死亡是什么", "persona_id": "v"})
        mem = api_main._mem()
        r = mem.recall("死亡", top_k=5, persona_id="alpha", team_id=memory_team_id("g1"))
        # alpha 也能看到（组共享），即使当时是 v 在说话
        assert any("死亡" in it.text for it in r.facts + r.episodes) or "死亡" in r.text

    def test_group_memory_isolated_from_ip_team(self, client):
        """组记忆不污染 IP 团队：group:g1 的内容不会出现在 team_id=team_a 视角。"""
        self._setup_group(client)
        import services.api.main as api_main
        client.post("/group/chat",
                    json={"group_id": "g1", "text": "组里说的话 xyz123", "persona_id": "v"})
        mem = api_main._mem()
        r = mem.recall("xyz123", top_k=8, persona_id="v", team_id="team_a")
        assert not any("xyz123" in it.text for it in r.facts + r.episodes)
        assert "xyz123" not in r.text
