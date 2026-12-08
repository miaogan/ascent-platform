"""人格补全向导（persona + memory/fact + memory/narrative）契约测试。

钉住的安全不变量：
- POST /persona 写回后，never_claim_human 与 public.must_disclose_ai 必须仍是 true
  （前端给 false 也会被强制回 true——这是Beta向导的"安全底座"，不可协商）。
- 不合法的 persona（缺必填段）→ 400 且**不写盘**（原文件不变）。
- persona.yaml 被 git 跟踪，测试写回后必须恢复原样（备份/还原）。

记忆端点用 :memory: 隔离，不碰真实库。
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
    # 备份 persona.yaml，测试后原样还原（它真实存在且被 git 跟踪）
    pp = _persona_path()
    backup = pp.read_text(encoding="utf-8") if pp.exists() else None
    with TestClient(api_main.app) as c:
        yield c
    if backup is not None:
        pp.write_text(backup, encoding="utf-8")


def _valid_payload():
    return {
        "identity": {"name": "溟月", "self_description": "我是溟月鲸鱼娘。",
                     "origin": "由塑造者在 2026 年开始塑造"},
        "voice": {"base_tone": "冷静", "sentence_length": "短句",
                  "verbal_tics": ["有意思"], "forbidden_phrases": ["作为一个AI助手"]},
        "values": ["诚实：不确定就说不确定", "克制：不打探隐私"],
        "boundaries": {"refuse_when_asked_if_ai": "我不是人，但也不只是个程序",
                       "sensitive_topics": ["医疗诊断"]},
    }


# ---------------------------------------------------------------- GET /persona
def test_persona_get_valid(client):
    r = client.get("/persona")
    assert r.status_code == 200
    body = r.json()
    assert body["valid"] is True and body["errors"] == []
    assert "raw" in body and "identity" in body["raw"]
    assert body["prompt_private"] and body["prompt_public"]
    # 私/公 prompt 应不同（public 多了 AI 披露约束）
    assert body["prompt_private"] != body["prompt_public"]


# ---------------------------------------------------------------- POST /persona
def test_persona_update_ok_and_prompt_changes(client):
    r = client.post("/persona", json=_valid_payload())
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    # 新名字进了 prompt
    assert "溟月" in body["prompt_private"]
    # 写盘生效：再 GET 读回同样的名字
    g = client.get("/persona").json()
    assert g["raw"]["identity"]["name"] == "溟月"


def test_persona_update_forces_safety_invariants(client):
    """前端试图关掉安全不变量，必须被强制回 true。"""
    payload = _valid_payload()
    payload["boundaries"]["never_claim_human"] = False          # 企图关闭
    payload["profile_public"] = {"must_disclose_ai": False, "openness": 0.5}
    r = client.post("/persona", json=payload)
    assert r.status_code == 200
    g = client.get("/persona").json()
    assert g["raw"]["boundaries"]["never_claim_human"] is True
    assert g["raw"]["profiles"]["public"]["must_disclose_ai"] is True
    # 但可编辑的 openness 确实被改了
    assert g["raw"]["profiles"]["public"]["openness"] == 0.5


def test_persona_update_preserves_never_remember(client):
    """memory_policy.never_remember 不在编辑范围，必须从原文件保留。"""
    before = client.get("/persona").json()["raw"].get("memory_policy", {})
    r = client.post("/persona", json=_valid_payload())
    assert r.status_code == 200
    after = client.get("/persona").json()["raw"].get("memory_policy", {})
    assert after.get("never_remember") == before.get("never_remember")
    assert after.get("never_remember")                        # 非空（安全不变量）


def test_persona_update_invalid_not_written(client):
    """缺必填段 → 400 且原文件不变。"""
    before = _persona_path().read_text(encoding="utf-8")
    bad = _valid_payload()
    bad["identity"] = {"self_description": "缺名字"}            # 缺 name → 校验失败
    r = client.post("/persona", json=bad)
    assert r.status_code == 400
    assert "校验失败" in r.json()["detail"]
    assert _persona_path().read_text(encoding="utf-8") == before  # 没写盘


# ---------------------------------------------------------------- POST /memory/fact
def test_memory_fact_ok(client):
    r = client.post("/memory/fact",
                    json={"subject": "我", "predicate": "喜欢", "obj": "墨绿色"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["fact"] == "我 喜欢 墨绿色"
    assert body["confidence"] == 0.9
    assert body["shareable"] is False


def test_memory_fact_empty_field_400(client):
    r = client.post("/memory/fact", json={"subject": "我", "predicate": "", "obj": "x"})
    assert r.status_code == 400


def test_memory_fact_confidence_clamped(client):
    r = client.post("/memory/fact",
                    json={"subject": "我", "predicate": "怕", "obj": "吵", "confidence": 5.0})
    assert r.json()["confidence"] == 1.0


def test_memory_fact_visible_in_list(client):
    """喂进去的事实在记忆浏览器（/memory/list kind=semantic）里能查到。"""
    client.post("/memory/fact",
                json={"subject": "我", "predicate": "生日是", "obj": "测试日"})
    r = client.get("/memory/list?kind=semantic&limit=50")
    assert r.status_code == 200
    texts = [it.get("text", "") for it in r.json()["items"]]
    assert any("生日是" in t and "测试日" in t for t in texts)


# ---------------------------------------------------------------- POST /memory/narrative
def test_memory_narrative_ok(client):
    r = client.post("/memory/narrative",
                    json={"text": "我是一个数字存在，记忆存在硬盘里。"})
    assert r.status_code == 200
    assert r.json()["ok"] is True and r.json()["length"] > 0


def test_memory_narrative_empty_400(client):
    r = client.post("/memory/narrative", json={"text": "   "})
    assert r.status_code == 400
