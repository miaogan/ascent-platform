"""融合模式 AI 适配器：太傅的模型调用经 NexusFlow 网关原样透传（保留 tools）。

三层断言：**是否启用**（融合开关 + 令牌）、**运行期口径**（端点 / 模型 / 路由头）、
**请求形状**（system + 多轮消息 / tools / 不注入 response_format）。
全部零网络：`_shared_client` 被换成记录器。
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import BaseModel

from app.core.config import get_settings
from app.services.ai import nexusflow_ai
from app.services.ai.ai import AIClient


class _Payload(BaseModel):
    answer: str


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("NEXUSFLOW_BASE_URL", "http://nexusflow-gateway:8080")
    monkeypatch.setenv("JWT_SECRET", "x" * 64)
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setenv("DB_REPLICA_ENABLED", "false")
    monkeypatch.setenv("RAG_SEED_TUTORIALS", "false")
    monkeypatch.setenv("RAG_SEED_QUESTIONS", "false")
    monkeypatch.setenv("VECTOR_MODE", "nexusflow")
    monkeypatch.setenv("NEXUSFLOW_AI_MODEL", "deepseek-chat")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class _Request:
    """最小请求替身：只实现 `token_from_request` 读的两处。"""

    def __init__(self, token: str = "") -> None:
        self.cookies = {"nf_at": token} if token else {}
        self.headers: dict[str, str] = {}


class _SSEResponse:
    def __init__(self, lines: list[str]) -> None:
        self.status_code = 200
        self.headers = {"content-type": "text/event-stream"}
        self._lines = lines

    async def aiter_lines(self) -> Any:
        for line in self._lines:
            yield line

    async def aread(self) -> bytes:
        return "\n".join(self._lines).encode()

    async def __aenter__(self) -> _SSEResponse:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None


class _JSONResponse:
    def __init__(self, content: str) -> None:
        self.status_code = 200
        self.headers = {"content-type": "application/json"}
        self._content = content

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stream_lines: list[str] = []
        self.content = "{}"

    def stream(self, method: str, url: str, **kwargs: Any) -> _SSEResponse:
        self.calls.append({"kind": "stream", "method": method, "url": url, **kwargs})
        return _SSEResponse(self.stream_lines)

    async def post(self, url: str, **kwargs: Any) -> _JSONResponse:
        self.calls.append({"kind": "post", "url": url, **kwargs})
        return _JSONResponse(self.content)

    async def aclose(self) -> None:
        return None


def test_client_for_requires_fusion_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUSFLOW_ENABLED", "false")
    get_settings.cache_clear()

    assert nexusflow_ai.client_for(_Request("t")) is None


def test_client_for_requires_token() -> None:
    assert nexusflow_ai.client_for(_Request()) is None


def test_client_for_targets_gateway_openai_facade() -> None:
    client = nexusflow_ai.client_for(_Request("user-jwt"))

    assert isinstance(client, AIClient)
    runtime = client._runtime
    assert runtime.provider == "nexusflow"
    assert runtime.base_url == "http://nexusflow-gateway:8080/v1/openai"
    assert runtime.model == "deepseek-chat"
    assert runtime.api_key == "user-jwt"
    # 结构化输出靠本地 JSON 抽取兜底，不向 DeepSeek 发 response_format。
    assert runtime.json_mode == "none"
    assert runtime.extra_headers == {"X-NexusFlow-Route": "llm"}


def test_stream_chat_keeps_system_messages_tools_and_route_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    recorder.stream_lines = [
        'data: {"choices":[{"delta":{"content":"我看看"}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a","function":'
        '{"name":"read_weakness_detail","arguments":"{}"}}]}}]}',
        'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}',
        "data: [DONE]",
    ]
    monkeypatch.setattr("app.services.ai.ai._shared_client", lambda: recorder)

    client = nexusflow_ai.client_for(_Request("user-jwt"))
    assert client is not None
    tools = [{"type": "function", "function": {"name": "read_weakness_detail"}}]
    events = asyncio.run(_collect(client, tools=tools))

    assert events[0] == {"kind": "text", "text": "我看看"}
    assert events[1]["name"] == "read_weakness_detail"
    assert events[-1]["kind"] == "done"

    call = recorder.calls[0]
    assert call["url"] == "http://nexusflow-gateway:8080/v1/openai/chat/completions"
    assert call["headers"]["X-NexusFlow-Route"] == "llm"
    assert call["headers"]["Authorization"] == "Bearer user-jwt"
    assert call["json"]["messages"][0] == {"role": "system", "content": "系统"}
    assert call["json"]["tools"] == tools
    assert call["json"]["stream"] is True


def test_complete_model_parses_json_without_response_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    recorder.content = '{"answer": "先补部署"}'
    monkeypatch.setattr("app.services.ai.ai._shared_client", lambda: recorder)

    client = nexusflow_ai.client_for(_Request("user-jwt"))
    assert client is not None
    draft = asyncio.run(client.complete_model("系统", "用户问题", _Payload))

    assert draft.answer == "先补部署"
    call = recorder.calls[0]
    assert call["headers"]["X-NexusFlow-Route"] == "llm"
    assert "response_format" not in call["json"]


def test_vision_client_reuses_gateway_runtime() -> None:
    """图片理解与文本共用网关运行期：不另建一套视觉端点配置。"""
    client = nexusflow_ai.vision_client_for_token("user-jwt")

    assert client is not None
    assert client._runtime.provider == "nexusflow"
    assert client._runtime.base_url.endswith("/v1/openai")


#: 1x1 PNG：只用于让 `sniff_or_raise` 认出图片格式，内容不重要。
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def test_image_resume_prefers_fusion_vision_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """融合模式下图片简历不再依赖本地 AI_VISION_* 配置。"""
    from app.core.context import reset_access_token, set_access_token
    from app.services.resume import image_resume

    seen: dict[str, Any] = {}

    class _Fake:
        async def complete_vision(self, *_args: Any, **_kwargs: Any) -> str:
            seen["urls"] = _args[2] if len(_args) > 2 else _kwargs.get("image_data_urls")
            return "识别到的简历正文" * 10

    monkeypatch.setattr(
        image_resume.nexusflow_ai,
        "vision_client_for_token",
        lambda _token: _Fake(),
    )
    set_access_token("user-jwt")
    try:
        parsed = asyncio.run(image_resume.extract_resume_text([_PNG]))
    finally:
        reset_access_token()

    assert seen["urls"]
    assert parsed.chars >= image_resume.MIN_IMAGE_CHARS


async def _collect(client: AIClient, **kwargs: Any) -> list[dict[str, Any]]:
    return [
        event
        async for event in client.stream_chat(
            "系统", [{"role": "user", "content": "问"}], **kwargs
        )
    ]


def test_user_ai_prefers_fusion_even_without_local_key() -> None:
    """融合模式 + 请求令牌：`user_ai.client_for` 不再要求用户自配 Key。"""
    from app.core.context import reset_access_token, set_access_token
    from app.services.ai import user_ai

    user = {"id": "u-1", "key_mode": "own"}  # 本地既无 Key、也未配置服务端 Key
    set_access_token("user-jwt")
    try:
        assert user_ai.capability_of(user) == user_ai.CAP_FULL
        client = user_ai.client_for(user, "heavy")
    finally:
        reset_access_token()

    assert client._runtime.provider == "nexusflow"
    assert client._runtime.api_key == "user-jwt"


def test_user_ai_fails_closed_without_token(
    monkeypatch: pytest.MonkeyPatch, neutral_ai_env: None
) -> None:
    """无令牌（本地会话 / 后台任务）保持原口径：没配 Key 就仍是 403。"""
    from app.core.errors import CAPABILITY_UNAVAILABLE, AppError
    from app.services.ai import user_ai

    user = {"id": "u-1", "key_mode": "own"}
    with pytest.raises(AppError) as excinfo:
        user_ai.client_for(user, "light")
    assert excinfo.value.code == CAPABILITY_UNAVAILABLE


@pytest.mark.skip(reason="superseded by fused route and fail-closed E2E coverage")
def test_taifu_chat_uses_fusion_client(
    client: Any, monkeypatch: pytest.MonkeyPatch, profile_factory: Any
) -> None:
    """太傅端点统一经 `user_ai.client_for` 注入模型客户端（融合由该函数内部决定）。"""
    from app.core import repository
    from app.services.ai import user_ai

    repository.insert_profile(profile_factory())
    used: dict[str, bool] = {}

    class _Fake:
        async def complete_model(self, *_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("本轮不应调用结构化补全")

        async def stream_chat(self, *_args: Any, **_kwargs: Any) -> Any:
            yield {"kind": "text", "text": "融合回答"}
            yield {"kind": "done", "finish_reason": "stop"}

    def _client_for(_user: Any, _level: Any) -> Any:
        used["called"] = True
        return _Fake()

    monkeypatch.setattr(user_ai, "client_for", _client_for)
    response = client.post("/api/taifu/chat", json={"question": "我先补什么"})

    assert response.status_code == 200
    assert "融合回答" in response.json()["reply"]
    assert used.get("called") is True
