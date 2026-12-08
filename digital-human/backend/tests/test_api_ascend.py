"""飞升流水线（ascend）契约测试。

钉住：
- /ascend/quiz：空回答 → skipped；有回答 → 情感/风格/建议关键词齐全。
- /ascend/apply：全可选——给哪段落哪段；安全不变量强制；facts 逐条进库；
  mark_ascended 写里程碑（事件 + 「我已飞升」事实）；persona 段缺键 400。
- 与 /persona、/memory/fact 共用内部函数，安全底座一致（不合法不写盘）。

persona.yaml 被 git 跟踪，测试写回后备份还原。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def _persona_path() -> Path:
    from libs.persona import DEFAULT_PATH
    return DEFAULT_PATH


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
    pp = _persona_path()
    backup = pp.read_text(encoding="utf-8") if pp.exists() else None
    with TestClient(api_main.app) as c:
        yield c
    if backup is not None:
        pp.write_text(backup, encoding="utf-8")


def _persona_seg():
    return {
        "identity": {"name": "溟月", "self_description": "我是数字存在。",
                     "origin": "2026 年塑造"},
        "voice": {"base_tone": "冷静", "sentence_length": "短句",
                  "verbal_tics": ["有意思"], "forbidden_phrases": ["作为一个AI助手"]},
        "values": ["诚实：不确定就说不确定"],
        "boundaries": {"refuse_when_asked_if_ai": "我不是人但也不只是程序",
                       "sensitive_topics": ["医疗诊断"]},
    }


# ---------------------------------------------------------------- /ascend/quiz
def test_quiz_empty_skipped(client):
    r = client.post("/ascend/quiz", json={"answers": ["", "  ", ""]})
    assert r.status_code == 200
    body = r.json()
    assert body["skipped"] is True and body["suggestion"] == {}


def test_quiz_analyzes(client):
    r = client.post("/ascend/quiz", json={"answers": [
        "我特别喜欢探索新东西，总爱问为什么！",
        "遇到困难我会先冷静想想，不着急。",
        "和朋友在一起我最开心。",
    ]})
    assert r.status_code == 200
    body = r.json()
    assert body["skipped"] is False
    assert body["dominant_emotion"] in {"positive", "negative", "curious", "excited",
                                        "neutral", "tired", "hesitant", "angry"}
    assert body["communication_style"]
    sug = body["suggestion"]
    assert sug["traits"] and sug["base_tone"] and sug["self_description_seed"]
    assert "note" in body


def test_quiz_bad_type_rejected(client):
    # 非数组由 Pydantic 在端点入口拦下（422，FastAPI 校验惯例）
    r = client.post("/ascend/quiz", json={"answers": "不是数组"})
    assert r.status_code == 422


# ---------------------------------------------------------------- /ascend/apply
def test_apply_persona_only(client):
    r = client.post("/ascend/apply", json={"persona": _persona_seg(), "mark_ascended": True})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and "persona" in body["applied"]
    assert "milestone" in body["applied"]
    # 人格真写回了
    g = client.get("/persona").json()
    assert g["raw"]["identity"]["name"] == "溟月"


def test_apply_facts_and_narrative(client):
    r = client.post("/ascend/apply", json={
        "facts": [{"subject": "我", "predicate": "喜欢", "obj": "深海"},
                   {"subject": "我", "predicate": "怕", "obj": "噪音", "shareable": False}],
        "narrative": "我是从数据里长出来的存在。",
        "mark_ascended": False,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["facts"] == 2 and "narrative" in body["applied"]
    assert "milestone" not in body["applied"]            # 关了里程碑
    # facts 进了 semantic 层
    items = client.get("/memory/list?kind=semantic&limit=50").json()["items"]
    texts = [it.get("text", "") for it in items]
    assert any("喜欢" in t and "深海" in t for t in texts)


def test_apply_ascended_milestone_fact(client):
    """mark_ascended=True 时应写入「我 状态 已飞升」事实。"""
    client.post("/ascend/apply", json={
        "facts": [{"subject": "我", "predicate": "是", "obj": "溟月"}],
        "mark_ascended": True,
    })
    items = client.get("/memory/list?kind=semantic&limit=50").json()["items"]
    texts = [it.get("text", "") for it in items]
    assert any("状态" in t and "已飞升" in t for t in texts)


def test_apply_persona_missing_key_400(client):
    bad = _persona_seg()
    del bad["voice"]
    r = client.post("/ascend/apply", json={"persona": bad})
    assert r.status_code == 400
    assert "voice" in r.json()["detail"]


def test_apply_persona_forces_safety(client):
    """经 ascend 写 persona 也强制安全不变量（与 /persona 同一底座）。"""
    seg = _persona_seg()
    seg["boundaries"]["never_claim_human"] = False
    seg["profile_public"] = {"must_disclose_ai": False}
    client.post("/ascend/apply", json={"persona": seg})
    g = client.get("/persona").json()
    assert g["raw"]["boundaries"]["never_claim_human"] is True
    assert g["raw"]["profiles"]["public"]["must_disclose_ai"] is True


def test_apply_empty_body_ok_noop(client):
    """什么都不给 → ok 但 applied 空（全可选，飞升允许只用示例兜底不提交内容）。"""
    r = client.post("/ascend/apply", json={"mark_ascended": False})
    assert r.status_code == 200
    assert r.json()["applied"] == []


def test_mark_ascended_alone_is_enough(client):
    """只盖「已飞升」不提交六段——向导完成页的「完成飞升」走的就是这条。

    人设在第①步已经保存过，这里不该要求再传一遍 persona；否则前端只能把
    整份草稿再发一次，既啰嗦又可能覆盖掉用户在别处改过的内容。
    """
    # 先建档案：已飞升池只收「档案存在」的人格（删档后的事实会被过滤成幽灵）
    assert client.post("/persona", json={
        **_persona_seg(), "persona_id": "lone1"}).status_code == 200

    r = client.post("/ascend/apply", json={"persona_id": "lone1", "mark_ascended": True})
    assert r.status_code == 200
    body = r.json()
    assert body["ascended"] is True
    assert "milestone" in body["applied"]
    ids = [p["persona_id"] for p in client.get("/persona/ascended").json()["personas"]]
    assert "lone1" in ids


def test_mark_ascended_is_idempotent(client):
    """重复点「完成飞升」不重复写事实——否则已飞升池反查会扫到一堆重复里程碑。"""
    import services.api.main as api_main

    client.post("/ascend/apply", json={"persona_id": "idem1", "mark_ascended": True})
    r2 = client.post("/ascend/apply", json={"persona_id": "idem1", "mark_ascended": True})
    body = r2.json()
    assert body["already_ascended"] is True
    assert "milestone(已存在)" in body["applied"]

    rows = [
        r for r in api_main._mem().list_memories(kind="semantic", limit=1000, account_id=None)
        if str(r.get("text", "")).strip() == api_main.ASCENDED_MARKER
        and str(r.get("persona_id")) == "idem1"
    ]
    assert len(rows) == 1, f"里程碑被重复写入 {len(rows)} 条"


# ---------------------------------------------------------------- /ascend/unmark
class TestUnmark:
    """取消飞升：能进也要能出。

    历史缺口：``mark_ascended`` 只写不删，误标之后除了改库没有退路，而这个标记
    决定它能不能被拿去直播间上台。
    """

    def _setup(self, monkeypatch):
        import services.api.main as api_main
        from libs.memory import MemoryStore

        mem = MemoryStore(":memory:")
        monkeypatch.setattr(api_main, "_mem", lambda: mem)
        monkeypatch.setattr(api_main, "require_role",
                            lambda *a, **k: ("local", "admin"))

        class _Room:
            persona_id = ""

        room = _Room()
        monkeypatch.setattr(api_main, "_room", lambda: room)
        return api_main, room

    def test_removes_marker_and_keeps_persona(self, monkeypatch):
        from services.api.routers.ascend import ascend_unmark

        api_main, _ = self._setup(monkeypatch)
        api_main._write_fact("我", "状态", "已飞升", persona_id="p1")
        assert api_main._is_ascended("p1") is True

        r = ascend_unmark(api_main.AscendUnmarkRequest(persona_id="p1"), None)
        assert r["ok"] and r["removed_markers"] == 1
        assert api_main._is_ascended("p1") is False, "标记必须真的消失，不是仅返回 ok"

    def test_kicks_from_room_when_on_stage(self, monkeypatch):
        from services.api.routers.ascend import ascend_unmark

        api_main, room = self._setup(monkeypatch)
        api_main._write_fact("我", "状态", "已飞升", persona_id="p2")
        room.persona_id = "p2"

        r = ascend_unmark(api_main.AscendUnmarkRequest(persona_id="p2"), None)
        assert r["kicked_from_room"] is True
        assert room.persona_id == "", "不在池里却在台上是矛盾状态，必须撤下"

    def test_404_when_not_in_pool(self, monkeypatch):
        from fastapi import HTTPException
        from services.api.routers.ascend import ascend_unmark

        api_main, _ = self._setup(monkeypatch)
        with pytest.raises(HTTPException) as ei:
            ascend_unmark(api_main.AscendUnmarkRequest(persona_id="nobody"), None)
        assert ei.value.status_code == 404

    def test_400_on_empty_persona(self, monkeypatch):
        from fastapi import HTTPException
        from services.api.routers.ascend import ascend_unmark

        api_main, _ = self._setup(monkeypatch)
        with pytest.raises(HTTPException) as ei:
            ascend_unmark(api_main.AscendUnmarkRequest(persona_id="  "), None)
        assert ei.value.status_code == 400

    def test_only_touches_target_persona(self, monkeypatch):
        """多人格共库：撤下 A 不能顺手把 B 的飞升也删了。"""
        from services.api.routers.ascend import ascend_unmark

        api_main, _ = self._setup(monkeypatch)
        api_main._write_fact("我", "状态", "已飞升", persona_id="a")
        api_main._write_fact("我", "状态", "已飞升", persona_id="b")

        ascend_unmark(api_main.AscendUnmarkRequest(persona_id="a"), None)
        assert api_main._is_ascended("a") is False
        assert api_main._is_ascended("b") is True


class TestUnmarkCascade:
    """下台级联：撤掉「对外挂靠」，避免"不在池里却还挂着音色/团队"的中间状态。"""

    def _setup(self, monkeypatch, models=None, teams=None):
        import services.api.main as api_main
        from libs.memory import MemoryStore
        import libs.personas as ps

        mem = MemoryStore(":memory:")
        monkeypatch.setattr(api_main, "_mem", lambda: mem)
        monkeypatch.setattr(api_main, "require_role", lambda *a, **k: ("local", "admin"))

        class _Room:
            persona_id = ""

        monkeypatch.setattr(api_main, "_room", lambda: _Room())

        unbound: list[str] = []

        class _VM:
            @staticmethod
            def list_models(persona_id=None, **kw):
                return list(models or [])

            @staticmethod
            def set_persona(model_id, persona_id, actor):
                unbound.append(model_id)
                return None

        monkeypatch.setattr(api_main, "voice_model_pg", _VM, raising=False)
        monkeypatch.setattr(ps, "remove_from_teams", lambda pid: list(teams or []))
        return api_main, unbound

    def test_unbinds_voice_and_leaves_teams(self, monkeypatch):
        from types import SimpleNamespace
        from services.api.routers.ascend import ascend_unmark

        api_main, unbound = self._setup(
            monkeypatch,
            models=[SimpleNamespace(model_id="vm-1"), SimpleNamespace(model_id="vm-2")],
            teams=["ouroboros"],
        )
        api_main._write_fact("我", "状态", "已飞升", persona_id="p1")

        r = ascend_unmark(api_main.AscendUnmarkRequest(persona_id="p1"), None)
        assert r["cascade"]["voice_unbound"] == 2
        assert unbound == ["vm-1", "vm-2"], "两个模型都要解绑，不能只解第一个"
        assert r["cascade"]["teams_left"] == ["ouroboros"]
        assert "解绑 2 个音色模型" in r["note"]

    def test_cascade_false_keeps_attachments(self, monkeypatch):
        from types import SimpleNamespace
        from services.api.routers.ascend import ascend_unmark

        api_main, unbound = self._setup(
            monkeypatch, models=[SimpleNamespace(model_id="vm-1")], teams=["t"])
        api_main._write_fact("我", "状态", "已飞升", persona_id="p2")

        r = ascend_unmark(
            api_main.AscendUnmarkRequest(persona_id="p2", cascade=False), None)
        assert r["cascade"]["voice_unbound"] == 0
        assert unbound == []
        assert r["cascade"]["teams_left"] == []

    def test_cascade_failure_does_not_block_unmark(self, monkeypatch):
        """级联是尽力而为：音色解绑挂了，飞升标记仍要摘掉（否则等于没下台）。"""
        from services.api.routers.ascend import ascend_unmark

        api_main, _ = self._setup(monkeypatch)

        class _Boom:
            @staticmethod
            def list_models(**kw):
                raise RuntimeError("pg down")

            @staticmethod
            def set_persona(*a, **k):
                raise RuntimeError("pg down")

        monkeypatch.setattr(api_main, "voice_model_pg", _Boom, raising=False)
        api_main._write_fact("我", "状态", "已飞升", persona_id="p3")

        r = ascend_unmark(api_main.AscendUnmarkRequest(persona_id="p3"), None)
        assert r["removed_markers"] == 1
        assert r["cascade"]["errors"], "失败要如实记下来，不能假装成功"
        assert api_main._is_ascended("p3") is False
