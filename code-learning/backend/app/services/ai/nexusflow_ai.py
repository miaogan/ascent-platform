"""融合模式的 AI 出网适配器：模型调用经 NexusFlow 网关（llm-gateway）。

与 `user_ai.client_for` 同形（返回 `AIClient`），区别只在运行期口径：

- 端点固定为 `NEXUSFLOW_BASE_URL/v1/openai`（网关的 OpenAI facade）；
- 鉴权用**当前用户的** NexusFlow 访问令牌（`nf_at` / Bearer），因此配额、吊销、
  强制改密等身份口径与其它接口一致，不在本模块另造服务账号；
- 请求头带 `X-NexusFlow-Route: llm`，强制网关走**原样透传**而不是 RAG agent ——
  太傅自带系统提示、工具与多轮 tool 消息，需要完整的 OpenAI 契约；
- `json_mode=none`：结构化输出由 `AIClient` 的 JSON 抽取 / 修复兜底，
  不依赖上游的 `response_format`（DeepSeek 对提示词有额外要求）。

未启用融合或拿不到令牌时返回 `None`，调用方回落到现有的 `user_ai` 逻辑。
"""

from __future__ import annotations

from typing import Any

from app.core.config import AiRuntime, get_settings
from app.core.context import get_access_token
from app.core.nf_auth import token_from_request
from app.services.ai.ai import AIClient


def available() -> bool:
    """当前请求是否具备融合出网条件（开关打开 + 拿到 NexusFlow 令牌）。"""
    return bool(get_settings().nexusflow_enabled and get_access_token())


def client_for_token(raw_token: str) -> AIClient | None:
    """按给定令牌装配模型客户端；未启用融合或令牌为空时返回 None。"""
    settings = get_settings()
    if not settings.nexusflow_enabled:
        return None
    token = (raw_token or "").strip()
    if not token:
        return None
    base = settings.nexusflow_base_url.rstrip("/")
    runtime = AiRuntime(
        provider="nexusflow",
        base_url=f"{base}/v1/openai",
        model=settings.nexusflow_ai_model,
        api_key=token,
        # 结构化补全靠 JSON 抽取兜底，不向 DeepSeek 发 `response_format`。
        json_mode="none",
        timeout_s=settings.nexusflow_stream_timeout_s,
        # 与本地口径一致：结构化输出不合法时由 `complete_model` 重问一次。
        max_retries=settings.ai_max_retries,
        ready=True,
        extra_headers={"X-NexusFlow-Route": "llm"},
    )
    return AIClient(runtime=runtime)


def client_for(request: Any) -> AIClient | None:
    """按当前请求的 NexusFlow 身份装配模型客户端；不可用时返回 None。"""
    return client_for_token(token_from_request(request))


def vision_client_for_token(raw_token: str) -> AIClient | None:
    """图片理解与文本共用同一上游：网关原样透传 `image_url` 内容块。

    上游实测支持图片输入；这里不单独维护一套视觉端点配置。
    """
    return client_for_token(raw_token)
