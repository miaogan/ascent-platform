"""epic/blend 阶段 3：NexusFlow 客户端契约（检索 / 个人库 / 上传）。

异步用例统一 `asyncio.run`（与 `tests/test_r83_taifu_agent.py` 同一写法）：
本项目没装 anyio / pytest-asyncio 插件。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator

import httpx
import pytest

from app.core.config import get_settings
from app.core.errors import (
    CAPABILITY_UNAVAILABLE,
    FORBIDDEN,
    VALIDATION_ERROR,
    AppError,
)
from app.services import nexusflow

BASE = "http://nexusflow-gateway:8080"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("NEXUSFLOW_BASE_URL", BASE)
    monkeypatch.setenv("NEXUSFLOW_TIMEOUT_S", "5")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _install_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    transport = httpx.MockTransport(handler)

    def factory(timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, timeout=timeout)

    monkeypatch.setattr(nexusflow, "_new_client", factory)


def test_search_normalizes_results_and_forwards_contract_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content or b"{}")
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "content": "Redis 持久化",
                        "score": 0.87,
                        "metadata": {
                            "source_type": "question",
                            "question_id": "q-1",
                            "direction": "中间件与运维",
                        },
                    },
                    {"content": "无元数据命中", "score": "0.5"},
                ]
            },
        )

    _install_transport(monkeypatch, handler)

    hits = asyncio.run(
        nexusflow.search(
            "jwt-token",
            "Redis",
            kb_id="kb_sys_questions",
            top_k=5,
            filters={"direction": "中间件与运维"},
        )
    )

    assert seen["method"] == "POST"
    assert seen["path"] == "/v1/search"
    assert seen["auth"] == "Bearer jwt-token"
    assert seen["body"]["routes"] == [
        {"type": "vector", "top_k": 5},
        {"type": "bm25", "top_k": 5},
    ]
    seen["body"].pop("routes")
    assert seen["body"] == {
        "query": "Redis",
        "final_top_n": 5,
        "kb_id": "kb_sys_questions",
        "filters": {"direction": "中间件与运维"},
    }
    assert hits[0]["metadata"]["source_type"] == "question"
    assert hits[0]["metadata"]["question_id"] == "q-1"
    assert hits[0]["score"] == pytest.approx(0.87)
    assert hits[1]["metadata"] == {}
    assert hits[1]["score"] == pytest.approx(0.5)


def test_capability_calls_uses_personal_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["query"] = request.url.query.decode()
        return httpx.Response(200, json={"calls": [{"capability": "llm"}]})

    _install_transport(monkeypatch, handler)
    calls = asyncio.run(nexusflow.capability_calls("jwt", days=7, limit=50))

    assert seen["path"] == "/v1/capability-calls/me"
    assert seen["query"] == "days=7&limit=50"
    assert calls == [{"capability": "llm"}]


def test_memory_contract_uses_gateway_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str, dict[str, object] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((request.method, request.url.path, body))
        if request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "m1",
                        "content": "只能周末学习",
                        "kind": "preference",
                    }
                ],
            )
        if request.method == "DELETE":
            return httpx.Response(200, json={"deleted": True})
        return httpx.Response(
            200,
            json={
                "created": 1,
                "merged": 0,
                "memories": [{"id": "m2", "content": "更想留在杭州"}],
            },
        )

    _install_transport(monkeypatch, handler)

    rows = asyncio.run(nexusflow.list_memories("jwt", limit=10))
    extracted = asyncio.run(
        nexusflow.extract_memories(
            "jwt", [{"role": "user", "content": "我更想留在杭州"}]
        )
    )
    deleted = asyncio.run(nexusflow.delete_memory("jwt", "m2"))

    assert rows[0]["id"] == "m1"
    assert extracted["created"] == 1
    assert deleted is True
    assert seen == [
        ("GET", "/v1/memories", {}),
        (
            "POST",
            "/v1/memories/extract",
            {"messages": [{"role": "user", "content": "我更想留在杭州"}]},
        ),
        ("DELETE", "/v1/memories/m2", {}),
    ]


def test_search_accepts_internal_chunks_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "chunks": [
                    {
                        "chunk_id": "c1",
                        "content": "教程正文",
                        "score": 1.2,
                        "meta": {"source_type": "tutorial", "chapter_id": "ch-1"},
                    }
                ]
            },
        )

    _install_transport(monkeypatch, handler)
    hits = asyncio.run(nexusflow.search("jwt", "教程"))

    assert len(hits) == 1
    assert hits[0]["metadata"]["source_type"] == "tutorial"
    assert hits[0]["metadata"]["chapter_id"] == "ch-1"


def test_ensure_personal_kb_reuses_existing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(
            200,
            json={
                "knowledge_bases": [
                    {"id": "kb-1", "name": nexusflow.personal_kb_name("u-1")}
                ]
            },
        )

    _install_transport(monkeypatch, handler)
    kb = asyncio.run(nexusflow.ensure_personal_kb("jwt", "u-1"))

    assert kb["id"] == "kb-1"
    assert calls == ["GET"]


def test_ensure_personal_kb_creates_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"knowledge_bases": []})
        body = json.loads(request.content or b"{}")
        assert body["name"] == nexusflow.personal_kb_name("u-2")
        return httpx.Response(
            200, json={"knowledge_base": {"id": "kb-2", "name": body["name"]}}
        )

    _install_transport(monkeypatch, handler)
    kb = asyncio.run(nexusflow.ensure_personal_kb("jwt", "u-2"))

    assert kb["id"] == "kb-2"
    assert calls == ["GET", "POST"]


def test_upload_file_sends_metadata_as_form_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        seen["path"] = request.url.path
        seen["content_type"] = request.headers.get("Content-Type", "")
        seen["body"] = request.content
        return httpx.Response(202, json={"task_id": "t-1", "status": "queued"})

    transport = httpx.MockTransport(handler)

    def factory(timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, timeout=timeout)

    monkeypatch.setattr(nexusflow, "_new_client", factory)

    result = asyncio.run(
        nexusflow.upload_file(
            "jwt",
            "kb-1",
            "resume.pdf",
            b"%PDF-1.7",
            metadata={"source_type": "resume", "provenance": "self"},
            content_type="application/pdf",
        )
    )

    assert seen["path"] == "/v1/files"
    assert "multipart/form-data" in str(seen["content_type"])
    body = bytes(seen["body"])
    assert b'name="kb_id"' in body and b"kb-1" in body
    assert b'name="source_type"' in body and b"resume" in body
    assert result == {"task_id": "t-1", "status": "queued", "created": False}


def test_error_mapping_and_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"count": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(503, json={"error": "down"})

    _install_transport(monkeypatch, handler)
    with pytest.raises(AppError) as exc_info:
        asyncio.run(nexusflow.search("jwt", "q"))
    assert exc_info.value.code == CAPABILITY_UNAVAILABLE
    assert exc_info.value.status == 503
    # 检索按契约重试 2 次（共 3 次请求）后返回 503。
    assert attempts["count"] == 3

    def forbidden(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "no kb"})

    _install_transport(monkeypatch, forbidden)
    with pytest.raises(AppError) as forbidden_exc:
        asyncio.run(nexusflow.search("jwt", "q"))
    assert forbidden_exc.value.code == FORBIDDEN


def test_bad_request_maps_to_validation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_transport(monkeypatch, lambda _: httpx.Response(400, json={"error": "bad"}))
    with pytest.raises(AppError) as exc_info:
        asyncio.run(nexusflow.search("jwt", "q"))
    assert exc_info.value.code == VALIDATION_ERROR


def test_search_with_trace_returns_trace_id(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "trace_id": "trace-1",
                "results": [
                    {
                        "chunk_id": "c1",
                        "content": "正文",
                        "score": 0.5,
                        "metadata": {"source_type": "tutorial", "chapter_id": "ch-1"},
                    }
                ],
            },
        )

    _install_transport(monkeypatch, handler)
    hits, trace_id = asyncio.run(nexusflow.search_with_trace("jwt", "事件循环"))

    assert trace_id == "trace-1"
    assert hits[0]["metadata"]["chapter_id"] == "ch-1"


def test_get_task_forwards_kb_id(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["query"] = request.url.query.decode()
        return httpx.Response(200, json={"task_id": "t-1", "status": "INDEXED"})

    _install_transport(monkeypatch, handler)
    task = asyncio.run(nexusflow.get_task("jwt", "t-1", kb_id="kb_user_u-1"))

    assert seen["path"] == "/v1/tasks/t-1"
    assert seen["query"] == "kb_id=kb_user_u-1"
    assert task["status"] == "INDEXED"


def test_search_knowledge_bases_merges_by_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if body.get("kb_id") == "kb_sys_tutorials":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"chunk_id": "t1", "content": "教程", "score": 0.4,
                         "metadata": {"source_type": "tutorial", "chapter_id": "ch-1"}},
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "results": [
                    {"chunk_id": "q1", "content": "题目", "score": 0.9,
                     "metadata": {"source_type": "question", "question_id": "q-1"}},
                    {"chunk_id": "q2", "content": "题目2", "score": 0.2,
                     "metadata": {"source_type": "question", "question_id": "q-2"}},
                ]
            },
        )

    _install_transport(monkeypatch, handler)
    hits = asyncio.run(
        nexusflow.search_knowledge_bases(
            "jwt", "Redis", ["kb_sys_tutorials", "kb_sys_questions"], top_k=3
        )
    )

    assert [hit["chunk_id"] for hit in hits] == ["q1", "t1", "q2"]


def test_jd_evidence_queries_both_system_kbs_per_unique_term(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """JD 补料：去重、限流（≤6 词），每个技术词并发查教程库 + 题库两个系统库。"""
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((str(body.get("query")), str(body.get("kb_id"))))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "chunk_id": f"{body.get('query')}-{body.get('kb_id')}",
                        "content": "# 标题\n正文",
                        "score": 0.5,
                        "metadata": {"source_type": "tutorial"},
                    }
                ]
            },
        )

    _install_transport(monkeypatch, handler)
    terms = ["Redis", "Docker", "Redis", *[f"term{i}" for i in range(10)]]
    result = asyncio.run(nexusflow.jd_evidence("jwt", terms))

    expected = ["Redis", "Docker", "term0", "term1", "term2", "term3"]
    assert len(expected) == nexusflow.JD_EVIDENCE_MAX_TERMS
    assert list(result) == expected
    assert len(seen) == len(expected) * 2
    assert {kb for _, kb in seen} == {
        nexusflow.SYS_TUTORIAL_KB,
        nexusflow.SYS_QUESTION_KB,
    }


def test_rag_items_keep_evidence_fields_and_skip_resumes() -> None:
    from app.routers.rag import _nexusflow_rag_items

    items = _nexusflow_rag_items(
        [
            {
                "chunk_id": "c1",
                "content": "# 事件循环\n\n正文",
                "score": 0.8,
                "metadata": {
                    "source_type": "tutorial",
                    "chapter_id": "fe-event-loop",
                    "section_id": "why",
                },
            },
            {
                "chunk_id": "c2",
                "content": "# 题目 q-1\n题干",
                "score": 0.7,
                "metadata": {
                    "source_type": "question",
                    "question_id": "q-1",
                    "direction": "前端",
                },
            },
            {
                "chunk_id": "c3",
                "content": "个人简历",
                "score": 0.9,
                "metadata": {"source_type": "resume"},
            },
        ]
    )

    assert [item.kind for item in items] == ["tutorial", "question"]
    assert items[0].ref_id == "fe-event-loop"
    assert items[0].section_id == "why"
    assert items[0].title == "事件循环"
    assert items[1].ref_id == "q-1"
    assert items[0].snippet == "# 事件循环\n\n正文"


def test_chat_complete_forwards_openai_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "答案"}}],
                "citations": [
                    {
                        "chunk_id": "c1",
                        "content": "材料",
                        "score": 0.9,
                        "meta": {"source_type": "tutorial", "chapter_id": "ch-1"},
                    }
                ],
                "trace_id": "tr-1",
            },
        )

    _install_transport(monkeypatch, handler)
    result = asyncio.run(
        nexusflow.chat_complete(
            "jwt",
            message="问题",
            system_prompt="系统提示",
            kb_id="kb_sys_tutorials",
            top_k=3,
        )
    )

    body = seen["body"]
    assert isinstance(body, dict)
    assert body["stream"] is False
    assert body["messages"][0] == {"role": "system", "content": "系统提示"}
    assert body["messages"][-1] == {"role": "user", "content": "问题"}
    assert body["metadata"] == {"kb_id": "kb_sys_tutorials"}
    assert result["answer"] == "答案"
    assert result["trace_id"] == "tr-1"
    assert result["citations"][0]["chunk_id"] == "c1"


def test_chat_stream_events_parses_openai_sse(monkeypatch: pytest.MonkeyPatch) -> None:
    sse = (
        'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"你"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"好"}}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
        '"citations":[{"chunk_id":"c1","content":"材料","score":0.5,"meta":{}}],'
        '"trace_id":"tr-1"}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=sse.encode(), headers={"Content-Type": "text/event-stream"}
        )

    _install_transport(monkeypatch, handler)

    async def collect() -> list[dict[str, object]]:
        return [event async for event in nexusflow.chat_stream_events("jwt", message="问")]

    events = asyncio.run(collect())

    tokens = [str(event["delta"]) for event in events if event["type"] == "token"]
    assert tokens == ["你", "好"]
    citations = [event for event in events if event["type"] == "citations"]
    assert citations and citations[0]["items"][0]["chunk_id"] == "c1"
    traces = [event for event in events if event["type"] == "trace"]
    assert traces and traces[0]["trace_id"] == "tr-1"


def test_disabled_switch_never_calls_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "false")
    get_settings.cache_clear()

    called = {"value": False}

    def handler(_: httpx.Request) -> httpx.Response:
        called["value"] = True
        return httpx.Response(200, json={})

    _install_transport(monkeypatch, handler)
    with pytest.raises(AppError) as exc_info:
        asyncio.run(nexusflow.search("jwt", "q"))
    assert exc_info.value.code == CAPABILITY_UNAVAILABLE
    assert called["value"] is False


def test_resume_sync_targets_personal_kb_with_resume_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """简历上传只写本人 kb_user_<user_id>，并带 source_type=resume 供证据回溯。"""
    from app.routers import resume as resume_router
    from app.schemas import ResumeMeta

    calls: dict[str, object] = {}

    monkeypatch.setattr(resume_router, "get_current_user_id", lambda: "u-1")

    async def fake_ensure(token: str, user_id: str) -> dict[str, str]:
        calls["ensure"] = (token, user_id)
        return {"id": "kb-1"}

    async def fake_upload(
        token: str, kb_id: str, file_name: str, content: bytes, **kwargs: object
    ) -> dict[str, str]:
        calls["upload"] = (token, kb_id, file_name, content, kwargs)
        return {"task_id": "t-1"}

    monkeypatch.setattr(nexusflow, "ensure_personal_kb", fake_ensure)
    monkeypatch.setattr(nexusflow, "upload_file", fake_upload)

    meta = ResumeMeta(
        resume_id="r-1", file_name="resume.txt", chars=3, sections=1, source_type="txt"
    )
    asyncio.run(
        resume_router._index_resume_to_nexusflow(  # noqa: SLF001 - 直接验证内部契约
            "jwt", "resume.txt", b"abc", meta, "text/plain"
        )
    )

    assert calls["ensure"] == ("jwt", "u-1")
    _, kb_id, file_name, content, kwargs = calls["upload"]  # type: ignore[misc]
    assert kb_id == "kb-1"
    assert file_name == "resume.txt"
    assert content == b"abc"
    assert kwargs["metadata"] == {
        "source_type": "resume",
        "resume_id": "r-1",
        "provenance": "self",
    }
    assert kwargs["content_type"] == "text/plain"


def test_feedback_posts_trace_and_rating(monkeypatch: pytest.MonkeyPatch) -> None:
    """反馈回写：trace 是幂等键，赞/踩映射成 +1/-1 的 `user.rating`。"""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content or b"{}")
        return httpx.Response(200, json={"ok": True})

    _install_transport(monkeypatch, handler)
    asyncio.run(
        nexusflow.feedback(
            "jwt-token",
            trace_id="tr-1",
            rating=-1,
            query="Redis 持久化",
            chunk_id="c-1",
            surface="search",
        )
    )

    assert seen["path"] == "/v1/feedback"
    assert seen["auth"] == "Bearer jwt-token"
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["trace_id"] == "tr-1"
    assert body["name"] == "user.rating"
    assert body["value"] == -1.0
    assert body["meta"] == {"chunk_id": "c-1", "surface": "search"}


def test_run_definition_posts_input_and_returns_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content or b"{}")
        # 引擎真实返回：运行结果包在 run 字段里。
        return httpx.Response(
            200,
            json={
                "definition": {"id": "wf-1", "name": "跃迁诊断"},
                "run": {
                    "status": "COMPLETED",
                    "run_id": "run-1",
                    "output": {"diagnose.text": "诊断"},
                },
            },
        )

    _install_transport(monkeypatch, handler)
    result = asyncio.run(
        nexusflow.run_definition(
            "jwt-token", definition_id="wf-1", inputs={"archive": "{}"}
        )
    )

    assert seen["path"] == "/v1/workflows/definitions/wf-1/run"
    assert seen["body"] == {"input": {"archive": "{}"}}
    assert result["output"]["diagnose.text"] == "诊断"


def test_execute_sandbox_maps_request_and_response(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content or b"{}")
        return httpx.Response(
            200,
            json={
                "success": True,
                "stdout": "hello\n",
                "stderr": "",
                "output_json": "",
                "sandbox_id": "sbx-1",
                "error_msg": "",
                "scoped": False,
            },
        )

    _install_transport(monkeypatch, handler)
    result = asyncio.run(
        nexusflow.execute_sandbox(
            "jwt-token",
            runtime="python",
            code="print('hello')",
            input_json='{"n": 1}',
            timeout_s=15,
        )
    )

    assert seen["path"] == "/v1/sandbox/execute"
    assert seen["auth"] == "Bearer jwt-token"
    assert seen["body"] == {
        "runtime": "python",
        "code": "print('hello')",
        "input_json": '{"n": 1}',
        "timeout_seconds": 15,
    }
    assert result == {
        "success": True,
        "stdout": "hello\n",
        "stderr": "",
        "output_json": "",
        "sandbox_id": "sbx-1",
        "error": "",
    }
