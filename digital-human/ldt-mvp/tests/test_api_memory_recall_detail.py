"""召回明细契约：`/memory/recall/detail` 必须说清「为什么是这一条」。

钉住三件事：
1. 空库也返回结构完整的 200（页面不用为「没命中」写特判）；
2. 语义命中带 `语义相似` 理由与分数，且 `why` 是可直接显示的一句话；
3. 近期兜底的事件带 `近期高显著度` 理由，不会被误标成语义命中。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    import libs.personas as ps

    root = tmp_path / "personas"
    root.mkdir()
    monkeypatch.setattr(ps, "PERSONAS_DIR", root)
    monkeypatch.setattr(ps, "_pg_available", lambda root=None: False)

    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    api_main._state["cortex"] = None
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    monkeypatch.setattr(api_main, "_is_local", lambda request: True)

    with TestClient(api_main.app) as c:
        yield c


def _detail(client, query: str, persona_id: str = "p_recall") -> dict:
    r = client.get("/memory/recall/detail",
                   params={"query": query, "top_k": 5, "persona_id": persona_id})
    assert r.status_code == 200
    return r.json()


def test_empty_store_returns_full_shape(client):
    d = _detail(client, "随便问点什么")
    assert d["counts"]["total"] == len(d["items"]) == 0
    assert d["summary"] == []
    assert d["scope"]["persona_id"] == "p_recall"
    assert isinstance(d["relational"], dict)


def test_fact_hit_carries_semantic_reason(client):
    import services.api.main as api_main

    api_main._mem().add_fact("她", "喜欢", "旧书店", persona_id="p_recall")
    d = _detail(client, "旧书店")
    assert d["counts"]["semantic"] >= 1
    hit = next(i for i in d["items"] if "旧书店" in i["text"])
    assert "语义相似" in hit["reasons"]
    assert hit["score"] > 0
    assert hit["why"]
    assert hit["age_days"] >= 0


def test_recent_fallback_is_not_labelled_semantic(client):
    import services.api.main as api_main

    api_main._mem().write_episode(
        session_id="s1", user_text="今天在码头看了一下午的船",
        reply_text="记住了，你喜欢船。", salience=0.95, persona_id="p_recall")
    d = _detail(client, "完全无关的关键词 zzz")
    ep = [i for i in d["items"] if i["kind"] == "episodic"]
    assert ep, "近期事件应被召回（语义或近期兜底都算）"
    # 理由必须与来源一致：有分数才是语义命中，零分只能是近期兜底
    for it in d["items"]:
        if it["score"] > 0:
            assert "语义相似" in it["reasons"], it
            assert "近期高显著度" not in it["reasons"], it
        else:
            assert "近期高显著度" in it["reasons"], it
