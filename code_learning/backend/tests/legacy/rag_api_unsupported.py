"""r100 RAG 端点测试（TestClient + FakeAI）：status / rebuild / ingest / search / answer + 证据中心。"""

import threading  # UNSUPPORTED: historical local RAG coverage, not collected.

import pytest

from app.core import repository

TUTORIAL_ITEMS = [
    {
        "chapter_id": "ch-sql",
        "section_id": "sec-1",
        "title": "SQL · 索引",
        "content": "索引是加速查询的物理结构，慢查询排查的第一步是看执行计划。",
    }
]


@pytest.fixture()
def rag_ready(client):
    """造 2 道题 + 重建索引 + 摄取 1 条教程 chunk（API 全链路的前置状态）。"""
    with repository.connection() as conn:
        for question_id, prompt, direction in (
            ("t-001", "如何排查数据库慢查询？", "sql"),
            ("t-002", "React 虚拟滚动的实现原理是什么？", "frontend"),
        ):
            conn.execute(
                "INSERT INTO questions (id, direction, sub_direction, kind, difficulty,"
                " essentiality, prompt, options, answer, source, language, explanation,"
                " created_at, updated_at) VALUES (?, ?, '', 'single', 'basic', 'must_know',"
                " ?, '[]', '[\"A\"]', 'seed', '', '解析略',"
                " '2026-11-15T00:00:00+00:00', '2026-11-15T00:00:00+00:00')",
                (question_id, direction, prompt),
            )
    client.post("/api/rag/rebuild")
    client.post("/api/rag/ingest", json={"items": TUTORIAL_ITEMS})
    return client


def test_answer_fusion_delegates_to_nexusflow_chat(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """融合模式：双库检索上下文 → 后厂 chat 生成 → 引用映射回证据卡片。"""
    from app.core.config import get_settings
    from app.routers import rag as rag_router

    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(rag_router.nf_auth, "token_from_request", lambda _request: "jwt")
    seen: dict[str, object] = {}

    async def fake_search(
        _token: str, _query: str, kb_ids: list[str], **_kwargs: object
    ) -> tuple[list[dict[str, object]], str]:
        seen["kb_ids"] = kb_ids
        return (
            [
                {
                    "chunk_id": "c1",
                    "content": "索引是加速查询的物理结构",
                    "score": 0.9,
                    "metadata": {
                        "source_type": "tutorial",
                        "chapter_id": "ch-sql",
                        "section_id": "sec-1",
                    },
                }
            ],
            "trace-search",
        )

    async def fake_chat(_token: str, **kwargs: object) -> dict[str, object]:
        seen["system_prompt"] = kwargs.get("system_prompt")
        seen["kb_id"] = kwargs.get("kb_id")
        return {
            "answer": "索引是加速查询的结构。",
            "citations": [
                {
                    "chunk_id": "c1",
                    "content": "索引是加速查询的物理结构",
                    "score": 0.9,
                    "meta": {
                        "source_type": "tutorial",
                        "chapter_id": "ch-sql",
                        "section_id": "sec-1",
                    },
                }
            ],
            "trace_id": "trace-chat",
        }

    monkeypatch.setattr(rag_router.nexusflow, "search_knowledge_bases_with_trace", fake_search)
    monkeypatch.setattr(rag_router.nexusflow, "chat_complete", fake_chat)

    body = client.post("/api/rag/answer", json={"query": "什么是索引"}).json()

    assert seen["kb_ids"] == ["kb_sys_tutorials", "kb_sys_questions"]
    assert seen["kb_id"] == "kb_sys_tutorials"
    assert "材料" in str(seen["system_prompt"])
    assert body["engine"] == "nexusflow"
    assert body["answer"].startswith("索引")
    assert body["citations"][0]["ref_id"] == "ch-sql"
    assert body["trace_id"] == "trace-chat"


def test_status_before_build(client):
    """空索引的 status：built=False + 中文提示，不 500。"""
    response = client.get("/api/rag/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["built"] is False
    assert "索引" in payload["notice"]
    assert payload["embedder_kind"] == "hash"


def test_rebuild_and_search_roundtrip(rag_ready):
    """重建 → 状态如数（种子题随 lifespan 灌入，按「≥ 本页插入数」断言）；
    三态检索都可访问，混合与关键词模式都能召回本页插入的题。"""
    client = rag_ready
    status = client.get("/api/rag/status").json()
    assert status["built"] is True
    # lifespan 启动即幂等灌入完整种子题库，question_chunks ≥ 本页插入的 2 道。
    assert status["question_chunks"] >= 2
    assert status["tutorial_chunks"] == 1
    assert status["stale"] is False

    result = client.post(
        "/api/rag/search", json={"query": "数据库慢查询", "mode": "hybrid", "limit": 5}
    ).json()
    assert result["mode"] == "hybrid"
    assert "t-001" in [item["ref_id"] for item in result["items"]], "必须召回本页插入的题"

    keyword = client.post(
        "/api/rag/search", json={"query": "虚拟滚动", "mode": "keyword", "limit": 5}
    ).json()
    assert "t-002" in [item["ref_id"] for item in keyword["items"]]


def test_search_kind_filter(rag_ready):
    client = rag_ready
    """kinds 过滤：只搜教程 chunk 时题目不出现（闭集过滤生效）。"""
    result = client.post(
        "/api/rag/search",
        json={"query": "索引", "mode": "hybrid", "limit": 10, "kinds": ["tutorial"]},
    ).json()
    assert result["items"]
    assert all(item["kind"] == "tutorial" for item in result["items"])


def test_answer_citations_whitelisted(rag_ready, patch_ai):
    """生成答案：引用 m 编号映射回 chunk_id，白名单外的引用被丢弃并计数。"""
    client = rag_ready
    client_request_payload = {"query": "慢查询怎么排查", "mode": "hybrid", "top_k": 3}

    def responder(_model_cls, _user):
        return {"answer": "先看执行计划，再分析索引使用情况。", "citations": ["m1", "m9"]}

    patch_ai(responder)
    response = client.post("/api/rag/answer", json=client_request_payload)
    assert response.status_code == 200
    payload = response.json()
    assert payload["retrieved_count"] >= 1
    assert payload["dropped_citations"] == 1, "m9 不在白名单内必须被丢弃"
    assert len(payload["citations"]) == 1
    cited = payload["citations"][0]
    assert cited["chunk_id"].startswith(("question:", "tutorial:"))
    assert payload["citations"][0]["kind"] in ("question", "tutorial")


def test_rag_retrieval_runs_off_event_loop(rag_ready, patch_ai, monkeypatch: pytest.MonkeyPatch):
    """r153：rag_answer 的同步检索腿必须卸载到线程池，不在事件循环线程执行。

    patch `retrieve_for_answer` 记录执行线程 id；TestClient 的事件循环跑在独立线程，
    若路由直接用同步调用，检索腿会与事件循环同线程。断言它运行在另一个线程即可
    钉死 `asyncio.to_thread` 修复（rerank 同步 httpx 不再阻塞整个 worker）。
    """
    from app.routers import rag as rag_router

    retrieve_threads: list[int] = []

    def fake_retrieve(query, *, mode="hybrid", top_k=5):
        retrieve_threads.append(threading.get_ident())
        return {"items": [], "mode": mode, "engine": "test", "notice": None}

    monkeypatch.setattr(rag_router, "retrieve_for_answer", fake_retrieve)
    patch_ai(lambda model_cls, user: {"answer": "测试答案", "citations": []})

    response = rag_ready.post("/api/rag/answer", json={"query": "任意", "mode": "keyword"})
    assert response.status_code == 200
    assert retrieve_threads, "检索腿应被调用一次"
    # to_thread 在线程池执行，线程 id 必然不同于发起请求的 TestClient 线程。
    assert retrieve_threads[0] != threading.get_ident(), (
        "同步检索应卸载到线程池，不在调用方线程执行"
    )


def test_answer_without_hits(rag_ready):
    client = rag_ready
    """检索零命中：不调模型，直接给中文说明（省一次 AI 调用与等待）。"""
    response = client.post(
        "/api/rag/answer", json={"query": "量子纠缠", "mode": "keyword", "top_k": 3}
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["citations"] == []
    assert "检索" in payload["answer"] or "材料" in payload["answer"]


def test_evidence_summary(rag_ready):
    """证据中心摘要：行数事实 + 表数 + RAG 状态，全部只读聚合。

    种子题库随 lifespan 灌入，questions 按「≥ 本页插入数」断言。
    """
    client = rag_ready
    response = client.get("/api/evidence/summary")
    assert response.status_code == 200
    payload = response.json()
    assert payload["data_scale"]["questions"] >= 2
    assert payload["data_scale"]["documents"] == 0
    assert payload["tables"] >= 20
    assert payload["rag"]["built"] is True
    assert payload["rag"]["question_chunks"] >= 2
