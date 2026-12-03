"""融合模式的两条链路：召回反馈回写 `/v1/feedback`、跃迁诊断工作流。

全部零外网：`nexusflow` 的异步函数被替换成记录器，只验证路由层的契约与降级口径。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from app.core.config import get_settings
from app.core.errors import FORBIDDEN, AppError
from app.services import nexusflow


@pytest.fixture()
def fusion_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("NEXUSFLOW_BASE_URL", "http://nexusflow-gateway:8080")
    monkeypatch.setenv("JWT_SECRET", "x" * 64)
    monkeypatch.setenv("NEXUSFLOW_LEAP_WORKFLOW_ID", "wf-test")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_feedback_forwards_trace_in_fusion(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """带 trace 的投票：本地票照常落库，同时把同一票回写后厂。"""
    seen: dict[str, Any] = {}

    async def fake_feedback(access_token: str, **kwargs: Any) -> None:
        seen["token"] = access_token
        seen.update(kwargs)

    monkeypatch.setattr(nexusflow, "feedback", fake_feedback)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/rag/feedback",
        json={
            "query": "Redis 持久化",
            "chunk_id": "question:fe-event-loop",
            "verdict": "down",
            "surface": "search",
            "trace_id": "tr-9",
        },
    )

    assert response.status_code == 200, response.text
    assert seen == {
        "token": "user-jwt",
        "trace_id": "tr-9",
        "rating": -1,
        "query": "Redis 持久化",
        "chunk_id": "question:fe-event-loop",
        "surface": "search",
    }


def test_feedback_skips_trace_when_absent(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有 trace（本地检索）时只落本地票，不向后厂发请求。"""
    called = {"count": 0}

    async def fake_feedback(*_args: Any, **_kwargs: Any) -> None:
        called["count"] += 1

    monkeypatch.setattr(nexusflow, "feedback", fake_feedback)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/rag/feedback",
        json={
            "query": "Redis 持久化",
            "chunk_id": "question:fe-event-loop",
            "verdict": "up",
        },
    )

    assert response.status_code == 200
    assert called["count"] == 0


def test_leap_diagnose_runs_configured_workflow(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def fake_run(
        access_token: str,
        *,
        definition_id: str,
        inputs: dict[str, Any],
        timeout: float = 150.0,
    ) -> dict[str, Any]:
        seen["token"] = access_token
        seen["definition_id"] = definition_id
        seen["inputs"] = inputs
        return {
            "status": "succeeded",
            "run_id": "run-9",
            "output": {"diagnose.text": "## 最大短板\nRAG 评测链路"},
        }

    monkeypatch.setattr(nexusflow, "run_definition", fake_run)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post("/api/leap-archive/diagnose")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"].startswith("## 最大短板")
    assert body["run_id"] == "run-9"
    assert seen["token"] == "user-jwt"
    assert seen["definition_id"] == "wf-test"
    assert "archive" in seen["inputs"]


def test_leap_diagnose_reports_unconfigured(client: Any) -> None:
    """未配置工作流：只给中文 notice，看板三块事实不受影响。"""
    response = client.post("/api/leap-archive/diagnose")

    assert response.status_code == 200
    body = response.json()
    assert body["text"] == ""
    assert "NEXUSFLOW_LEAP_WORKFLOW_ID" in (body["notice"] or "")


def test_leap_diagnose_maps_permission_denied_to_notice(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """学员 JWT 没有 workflow:run：给可执行的配置提示，而不是「知识库越权」。"""

    async def fake_run(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise AppError(FORBIDDEN, "没有访问该知识库的权限", status=403)

    monkeypatch.setattr(nexusflow, "run_definition", fake_run)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post("/api/leap-archive/diagnose")

    assert response.status_code == 200
    assert "NEXUSFLOW_SERVICE_TOKEN" in (response.json()["notice"] or "")


def test_sandbox_execute_requires_fusion(client: Any) -> None:
    response = client.post(
        "/api/sandbox/execute", json={"runtime": "python", "code": "print(1)"}
    )

    assert response.status_code == 503
    assert "融合模式" in response.json()["error"]["message"]


def test_sandbox_execute_forwards_to_nexusflow(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def fake_execute(access_token: str, **kwargs: Any) -> dict[str, Any]:
        seen["token"] = access_token
        seen.update(kwargs)
        return {
            "success": True,
            "stdout": "hello\n",
            "stderr": "",
            "output_json": "",
            "sandbox_id": "sbx-1",
            "error": "",
        }

    monkeypatch.setattr(nexusflow, "execute_sandbox", fake_execute)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/sandbox/execute",
        json={
            "runtime": "node",
            "code": "console.log(1)",
            "input_json": '{"n": 1}',
            "timeout_s": 15,
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True and body["stdout"] == "hello\n"
    assert seen == {
        "token": "user-jwt",
        "runtime": "node",
        "code": "console.log(1)",
        "input_json": '{"n": 1}',
        "timeout_s": 15,
    }


def test_sandbox_service_token_takes_priority(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """服务端配置了服务令牌时，学员 JWT 不会被发送给沙箱。"""
    from types import SimpleNamespace

    from app.services import sandbox_judge as sandbox_service

    seen: dict[str, Any] = {}

    async def fake_execute(access_token: str, **_kwargs: Any) -> dict[str, Any]:
        seen["token"] = access_token
        return {
            "success": True,
            "stdout": "",
            "stderr": "",
            "output_json": "",
            "sandbox_id": "",
            "error": "",
        }

    # 直接替换沙箱服务读取的配置，避免依赖 lru_cache 的清理时机。
    monkeypatch.setattr(
        sandbox_service,
        "get_settings",
        lambda: SimpleNamespace(
            nexusflow_enabled=True, nexusflow_service_token="svc-token"
        ),
    )
    monkeypatch.setattr(nexusflow, "execute_sandbox", fake_execute)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/sandbox/execute", json={"runtime": "python", "code": "print(1)"}
    )

    assert response.status_code == 200
    assert seen["token"] == "svc-token"


def test_sandbox_permission_denied_gives_config_hint(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_execute(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise AppError(FORBIDDEN, "没有访问该知识库的权限", status=403)

    monkeypatch.setattr(nexusflow, "execute_sandbox", fake_execute)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/sandbox/execute", json={"runtime": "python", "code": "print(1)"}
    )

    assert response.status_code == 403
    assert "NEXUSFLOW_SERVICE_TOKEN" in response.json()["error"]["message"]


def test_normalize_output_ignores_trailing_whitespace() -> None:
    from app.services.sandbox_judge import normalize_output

    assert normalize_output("a  \r\nb\n\n") == "a\nb"
    assert normalize_output("") == ""
    assert normalize_output("\n\n") == ""


def test_sandbox_judge_scores_cases(
    client: Any, fusion_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """逐条比对标准输出：行尾空白与末尾空行不算差异；运行失败直接判不过。"""
    calls: list[dict[str, Any]] = []
    responses = [
        {
            "success": True,
            "stdout": "6\n",
            "stderr": "",
            "output_json": "",
            "sandbox_id": "s1",
            "error": "",
        },
        {
            "success": True,
            "stdout": "61\n",
            "stderr": "",
            "output_json": "",
            "sandbox_id": "s2",
            "error": "",
        },
        {
            "success": False,
            "stdout": "",
            "stderr": "boom",
            "output_json": "",
            "sandbox_id": "s3",
            "error": "exit 1",
        },
    ]

    async def fake_execute(_token: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return responses[len(calls) - 1]

    monkeypatch.setattr(nexusflow, "execute_sandbox", fake_execute)
    client.cookies.set("nf_at", "user-jwt")

    response = client.post(
        "/api/sandbox/judge",
        json={
            "runtime": "python",
            "code": "print(1)",
            "timeout_s": 10,
            "cases": [
                {"input_json": "{}", "expected_stdout": "6"},
                {"input_json": "{}", "expected_stdout": "60"},
                {"input_json": "{}", "expected_stdout": "1"},
            ],
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["passed"] == 1 and body["total"] == 3 and body["score"] == 33
    assert [item["ok"] for item in body["cases"]] == [True, False, False]
    assert body["cases"][1]["actual"] == "61"
    assert body["cases"][2]["error"] == "exit 1"
    assert calls[0]["timeout_s"] == 10 and calls[0]["input_json"] == "{}"


def test_sandbox_judge_rejects_too_many_cases(
    client: Any, fusion_env: None
) -> None:
    response = client.post(
        "/api/sandbox/judge",
        json={
            "runtime": "python",
            "code": "print(1)",
            "cases": [
                {"input_json": "", "expected_stdout": ""} for _ in range(9)
            ],
        },
    )

    assert response.status_code == 422
