"""epic/blend 阶段 3：NexusFlow 能力客户端（检索 / 知识库 / 文件）。

三条硬边界：

- **只在 `NEXUSFLOW_ENABLED=true` 时调用**：关闭时调用方继续走现有本地实现，
  本模块不会初始化连接，也不会因为缺少 `NEXUSFLOW_BASE_URL` 影响单机与 CI；
- **透传学员 JWT**：不做服务端 token 交换，权限与知识库隔离仍由 NexusFlow 判定；
- **失败不静默回退**：下游不可达 / 5xx 统一抛 `503 NEXUSFLOW_UNAVAILABLE`（可重试），
  避免同一请求在本地与后厂各写一份。

检索响应同时兼容 NexusFlow 的 `results[]`（契约字段）与 `chunks[] + meta`（内部字段），
统一整理成 `{content, score, metadata}`，调用方不需要感知后厂 schema 变化。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.core.errors import (
    AUTH_REQUIRED,
    CAPABILITY_UNAVAILABLE,
    FORBIDDEN,
    HTTP_ERROR,
    NOT_FOUND,
    SERVICE_BUSY,
    VALIDATION_ERROR,
    AppError,
)
from app.core.observability import REQUEST_ID_HEADER, get_request_id

#: 固定租户（与 NexusFlow seed / JWT claims 一致）。
TENANT_ID = "code_learning"
#: 个人简历库命名规则：kb_user_<user_id>（NexusFlow 侧同名文档契约）。
PERSONAL_KB_PREFIX = "kb_user_"
#: 系统知识库固定 ID（与 NexusFlow seed 约定一致）。
SYS_TUTORIAL_KB = "kb_sys_tutorials"
SYS_QUESTION_KB = "kb_sys_questions"
#: 文件上传是长请求：单独放宽到 60s，其余能力使用 `NEXUSFLOW_TIMEOUT_S`。
UPLOAD_TIMEOUT_S = 60.0
#: JD 对位补料规模：只查「画像没证据」的技术词，最多 6 个 × 2 个系统库。
JD_EVIDENCE_MAX_TERMS = 6
JD_EVIDENCE_TOP_K = 2
#: 生成类请求单独放宽：与前端 Nginx 的 1300s 读超时同档（长回答 + 后厂检索）。
CHAT_TIMEOUT_S = 1300.0
#: 沙箱单次执行：网关默认 30s 硬上限，这里留出排队与镜像启动的余量。
SANDBOX_TIMEOUT_S = 90.0


def unavailable() -> AppError:
    return AppError(
        CAPABILITY_UNAVAILABLE,
        "检索与知识库服务暂时不可用，请稍后重试",
        status=503,
        retryable=True,
    )


def personal_kb_name(user_id: str) -> str:
    return f"{PERSONAL_KB_PREFIX}{user_id}"


def _new_client(timeout: float) -> httpx.AsyncClient:
    """测试注入点：默认按超时新建客户端，单测可替换为 MockTransport。"""
    return httpx.AsyncClient(timeout=timeout)


async def _request(
    method: str,
    path: str,
    *,
    access_token: str,
    json_body: dict[str, Any] | None = None,
    data: dict[str, str] | None = None,
    files: dict[str, Any] | None = None,
    timeout: float | None = None,
    retries: int = 0,
) -> httpx.Response:
    settings = get_settings()
    if not settings.nexusflow_enabled:
        raise unavailable()
    base = settings.nexusflow_base_url.rstrip("/")
    headers = {"Accept": "application/json"}
    request_id = get_request_id()
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    effective_timeout = timeout or settings.nexusflow_timeout_s

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            async with _new_client(effective_timeout) as client:
                response = await client.request(
                    method,
                    base + path,
                    json=json_body,
                    data=data,
                    files=files,
                    headers=headers,
                )
        except httpx.HTTPError as exc:  # 连接 / 超时：按重试次数决定是否继续
            last_error = exc
            if attempt < retries:
                continue
            raise unavailable() from exc
        if response.status_code >= 500 and attempt < retries:
            continue
        _raise_for_status(response)
        return response
    raise unavailable() from last_error


def _raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    if status == 401:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    if status == 403:
        raise AppError(FORBIDDEN, "没有访问该知识库的权限", status=403)
    if status == 404:
        raise AppError(NOT_FOUND, "请求的资源不存在", status=404)
    if status == 429:
        raise AppError(
            SERVICE_BUSY, "服务繁忙，请稍后重试", status=429, retryable=True
        )
    if status >= 500:
        raise unavailable()
    if status == 400 or status == 422:
        raise AppError(VALIDATION_ERROR, "请求参数不合法", status=status)
    raise AppError(HTTP_ERROR, "检索与知识库服务返回异常", status=status)


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as exc:
        raise unavailable() from exc
    if not isinstance(body, dict):
        raise unavailable()
    return body


def _normalize_hit(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    metadata = item.get("metadata")
    if not isinstance(metadata, dict):
        metadata = item.get("meta")
    if not isinstance(metadata, dict):
        metadata = {}
    try:
        score = float(item.get("score", 0.0))
    except (TypeError, ValueError):
        score = 0.0
    return {
        "chunk_id": str(item.get("chunk_id") or item.get("id") or ""),
        "content": str(item.get("content") or ""),
        "score": score,
        "metadata": {str(key): str(value) for key, value in metadata.items()},
    }


async def search(
    access_token: str,
    query: str,
    *,
    kb_id: str = "",
    top_k: int = 8,
    filters: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """调用 `POST /v1/search`，返回带 `metadata` 的命中列表（保持后厂顺序）。"""
    hits, _trace = await search_with_trace(
        access_token, query, kb_id=kb_id, top_k=top_k, filters=filters
    )
    return hits


async def search_with_trace(
    access_token: str,
    query: str,
    *,
    kb_id: str = "",
    top_k: int = 8,
    filters: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """同 `search`，额外返回后厂的 `trace_id`（反馈回写与排障共用）。"""
    body: dict[str, Any] = {
        "query": query,
        "final_top_n": max(1, int(top_k)),
        "routes": [
            {"type": "vector", "top_k": max(1, int(top_k))},
            {"type": "bm25", "top_k": max(1, int(top_k))},
        ],
    }
    if kb_id:
        body["kb_id"] = kb_id
    if filters:
        body["filters"] = dict(filters)
    response = await _request(
        "POST", "/v1/search", access_token=access_token, json_body=body, retries=2
    )
    payload = _json_object(response)
    trace_id = str(payload.get("trace_id") or "")
    items = payload.get("results")
    if not isinstance(items, list):
        items = payload.get("chunks")
    if not isinstance(items, list):
        return [], trace_id
    hits: list[dict[str, Any]] = []
    for item in items:
        hit = _normalize_hit(item)
        if hit is not None:
            hits.append(hit)
    return hits, trace_id


async def search_knowledge_bases(
    access_token: str,
    query: str,
    kb_ids: list[str],
    *,
    top_k: int = 8,
    filters: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """并发查询多个知识库并按分数归并（系统教程库 / 题库分属两个 KB）。"""
    hits, _trace = await search_knowledge_bases_with_trace(
        access_token, query, kb_ids, top_k=top_k, filters=filters
    )
    return hits


async def search_knowledge_bases_with_trace(
    access_token: str,
    query: str,
    kb_ids: list[str],
    *,
    top_k: int = 8,
    filters: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """同 `search_knowledge_bases`，额外返回首个非空 `trace_id`（供反馈回写）。"""
    if not kb_ids:
        return [], ""
    groups = await asyncio.gather(
        *(
            search_with_trace(access_token, query, kb_id=kb_id, top_k=top_k, filters=filters)
            for kb_id in kb_ids
        )
    )
    merged = [hit for hits, _trace in groups for hit in hits]
    merged.sort(key=lambda hit: hit["score"], reverse=True)
    trace_id = next((trace for _hits, trace in groups if trace), "")
    return merged[: max(1, int(top_k))], trace_id


async def jd_evidence(
    access_token: str,
    terms: list[str],
    *,
    top_k: int = JD_EVIDENCE_TOP_K,
) -> dict[str, list[dict[str, Any]]]:
    """按技术词并发查询两个系统库，返回 `{技术词: 命中列表}`（保持输入顺序）。

    只用于 JD 对位的「补课材料」：数量与并发都做了硬上限（6 词 × 2 库），
    失败按现有口径抛 503，不做静默空结果。
    """
    cleaned: list[str] = []
    for term in terms:
        text = str(term).strip()
        if text and text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= JD_EVIDENCE_MAX_TERMS:
            break
    if not cleaned:
        return {}
    groups = await asyncio.gather(
        *(
            search_knowledge_bases(
                access_token,
                term,
                [SYS_TUTORIAL_KB, SYS_QUESTION_KB],
                top_k=top_k,
            )
            for term in cleaned
        )
    )
    return {term: hits for term, hits in zip(cleaned, groups, strict=True)}


async def list_knowledge_bases(access_token: str) -> list[dict[str, Any]]:
    response = await _request("GET", "/v1/knowledge-bases", access_token=access_token)
    payload = _json_object(response)
    items = payload.get("knowledge_bases")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


async def models(access_token: str) -> list[dict[str, Any]]:
    """`GET /v1/models`：平台当前可路由的模型别名列表。"""
    response = await _request("GET", "/v1/models", access_token=access_token, retries=1)
    payload = _json_object(response)
    items = payload.get("data")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


async def usage_me(access_token: str, *, days: int = 7) -> dict[str, Any]:
    """`GET /v1/usage/me`：当前用户在窗口内的能力用量聚合。"""
    window = max(1, min(int(days), 90))
    response = await _request(
        "GET", f"/v1/usage/me?days={window}", access_token=access_token, retries=1
    )
    payload = _json_object(response)
    usage = payload.get("usage")
    return usage if isinstance(usage, dict) else {}


async def capability_calls(
    access_token: str,
    *,
    days: int = 7,
    capability: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    """`GET /v1/capability-calls/me`：当前用户的原始调用记录（按时间倒序）。"""
    window = max(1, min(int(days), 90))
    size = max(1, min(int(limit), 500))
    query = [f"days={window}", f"limit={size}"]
    if capability:
        query.append("capability=" + quote(capability, safe=""))
    response = await _request(
        "GET",
        "/v1/capability-calls/me?" + "&".join(query),
        access_token=access_token,
        retries=1,
    )
    payload = _json_object(response)
    items = payload.get("calls")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


async def ensure_personal_kb(access_token: str, user_id: str) -> dict[str, Any]:
    """确保 `kb_user_<user_id>` 存在并返回知识库信息。

    先查列表再创建：NexusFlow 的 KB 名唯一，重复创建会返回 409；并发首次上传时
    也通过重新列表收敛到同一个库，不产生第二个个人库。
    """
    name = personal_kb_name(user_id)
    for item in await list_knowledge_bases(access_token):
        if str(item.get("name") or "") == name:
            return item
    try:
        response = await _request(
            "POST",
            "/v1/knowledge-bases",
            access_token=access_token,
            json_body={"name": name, "description": "个人简历库"},
        )
    except AppError as exc:
        if exc.status != 409:
            raise
        for item in await list_knowledge_bases(access_token):
            if str(item.get("name") or "") == name:
                return item
        raise
    payload = _json_object(response)
    kb = payload.get("knowledge_base")
    if not isinstance(kb, dict) or not kb.get("id"):
        raise unavailable()
    return kb


async def list_memories(
    access_token: str, *, limit: int = 20
) -> list[dict[str, Any]]:
    size = max(1, min(int(limit), 100))
    response = await _request(
        "GET", f"/v1/memories?limit={size}", access_token=access_token, retries=1
    )
    try:
        payload = response.json()
    except ValueError as exc:
        raise unavailable() from exc
    if not isinstance(payload, list):
        raise unavailable()
    return [item for item in payload if isinstance(item, dict)]


async def search_memories(
    access_token: str, query: str, *, top_k: int = 8
) -> list[dict[str, Any]]:
    body = {"query": query, "top_k": max(1, min(int(top_k), 20))}
    response = await _request(
        "POST", "/v1/memories/search", access_token=access_token, json_body=body
    )
    payload = _json_object(response)
    items = payload.get("memories")
    if not isinstance(items, list):
        raise unavailable()
    return [item for item in items if isinstance(item, dict)]


async def extract_memories(
    access_token: str, messages: list[dict[str, str]]
) -> dict[str, Any]:
    response = await _request(
        "POST",
        "/v1/memories/extract",
        access_token=access_token,
        json_body={"messages": messages},
    )
    payload = _json_object(response)
    memories = payload.get("memories")
    if not isinstance(memories, list):
        raise unavailable()
    return {
        "created": int(payload.get("created") or 0),
        "merged": int(payload.get("merged") or 0),
        "memories": [item for item in memories if isinstance(item, dict)],
    }


async def delete_memory(access_token: str, memory_id: str) -> bool:
    response = await _request(
        "DELETE",
        "/v1/memories/" + quote(memory_id, safe=""),
        access_token=access_token,
    )
    payload = _json_object(response)
    return bool(payload.get("deleted"))


async def upload_file(
    access_token: str,
    kb_id: str,
    file_name: str,
    content: bytes,
    *,
    metadata: dict[str, str] | None = None,
    content_type: str = "application/octet-stream",
) -> dict[str, Any]:
    """以 multipart 上传文件；`metadata` 作为表单字段透传给 ingestion。"""
    form: dict[str, str] = {str(k): str(v) for k, v in (metadata or {}).items()}
    form["kb_id"] = kb_id
    response = await _request(
        "POST",
        "/v1/files",
        access_token=access_token,
        data=form,
        files={"file": (file_name, content, content_type)},
        timeout=UPLOAD_TIMEOUT_S,
    )
    payload = _json_object(response)
    return {
        "task_id": str(payload.get("task_id") or ""),
        "status": str(payload.get("status") or ""),
        "created": bool(payload.get("created")),
    }


async def get_task(
    access_token: str, task_id: str, *, kb_id: str = ""
) -> dict[str, Any]:
    """任务状态；个人库任务必须带 `kb_id`，否则后厂会按默认库校验权限。"""
    path = f"/v1/tasks/{quote(task_id, safe='')}"
    if kb_id:
        path += f"?kb_id={quote(kb_id, safe='')}"
    response = await _request("GET", path, access_token=access_token, retries=2)
    return _json_object(response)


def _chat_body(
    message: str,
    *,
    history: list[dict[str, str]] | None,
    system_prompt: str,
    kb_id: str,
    top_k: int,
    stream: bool,
) -> dict[str, Any]:
    """OpenAI 兼容请求体：system → history → 最后一条 user（后厂按此顺序解析）。"""
    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.extend(history or [])
    messages.append({"role": "user", "content": message})
    body: dict[str, Any] = {"model": "nexusflow", "messages": messages, "stream": stream}
    if kb_id:
        body["metadata"] = {"kb_id": kb_id}
    if top_k > 0:
        body["top_k"] = top_k
    return body


async def chat_complete(
    access_token: str,
    *,
    message: str,
    history: list[dict[str, str]] | None = None,
    system_prompt: str = "",
    kb_id: str = "",
    top_k: int = 0,
) -> dict[str, Any]:
    """`POST /v1/openai/chat/completions`（非流式）：返回答案 / 引用 / trace_id。"""
    body = _chat_body(
        message,
        history=history,
        system_prompt=system_prompt,
        kb_id=kb_id,
        top_k=top_k,
        stream=False,
    )
    response = await _request(
        "POST",
        "/v1/openai/chat/completions",
        access_token=access_token,
        json_body=body,
        timeout=CHAT_TIMEOUT_S,
    )
    payload = _json_object(response)
    answer = str(payload.get("answer") or "")
    choices = payload.get("choices")
    if not answer and isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message_obj = choices[0].get("message")
        if isinstance(message_obj, dict):
            answer = str(message_obj.get("content") or "")
    citations = payload.get("citations")
    if not isinstance(citations, list):
        citations = []
    return {
        "answer": answer,
        "citations": [item for item in citations if isinstance(item, dict)],
        "trace_id": str(payload.get("trace_id") or ""),
    }


async def chat_stream_events(
    access_token: str,
    *,
    message: str,
    history: list[dict[str, str]] | None = None,
    system_prompt: str = "",
    kb_id: str = "",
    top_k: int = 0,
) -> AsyncIterator[dict[str, Any]]:
    """流式透传 `openai/chat/completions`，统一产出内部事件。

    事件形态与 taifu 图一致：`{"type": "token", "delta"}` / `{"type": "citations", "items"}` /
    `{"type": "trace", "trace_id"}`；调用方按自己的协议编码（AI SDK 或其他）。
    """
    settings = get_settings()
    if not settings.nexusflow_enabled:
        raise unavailable()
    base = settings.nexusflow_base_url.rstrip("/")
    headers = {"Accept": "text/event-stream"}
    request_id = get_request_id()
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    body = _chat_body(
        message,
        history=history,
        system_prompt=system_prompt,
        kb_id=kb_id,
        top_k=top_k,
        stream=True,
    )
    try:
        async with (
            _new_client(settings.nexusflow_stream_timeout_s) as client,
            client.stream(
                "POST", base + "/v1/openai/chat/completions", json=body, headers=headers
            ) as response,
        ):
            if response.status_code >= 400:
                _raise_for_status(response)
            async for line in response.aiter_lines():
                text = line.strip()
                if not text.startswith("data:"):
                    continue
                data = text[len("data:") :].strip()
                if data == "" or data == "[DONE]":
                    continue
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                error = event.get("error")
                if error:
                    message_text = error.get("message") if isinstance(error, dict) else str(error)
                    raise AppError(
                        HTTP_ERROR, str(message_text or "生成服务返回异常"), status=502
                    )
                choices = event.get("choices")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    delta = choices[0].get("delta")
                    if isinstance(delta, dict) and delta.get("content"):
                        yield {"type": "token", "delta": str(delta["content"])}
                citations = event.get("citations")
                if isinstance(citations, list) and citations:
                    yield {
                        "type": "citations",
                        "items": [item for item in citations if isinstance(item, dict)],
                    }
                trace_id = event.get("trace_id")
                if trace_id:
                    yield {"type": "trace", "trace_id": str(trace_id)}
    except httpx.HTTPError as exc:
        raise unavailable() from exc


async def feedback(
    access_token: str,
    *,
    trace_id: str,
    rating: int,
    comment: str = "",
    query: str = "",
    chunk_id: str = "",
    surface: str = "",
) -> None:
    """把一次赞 / 踩回写成后厂反馈（`user.rating`），幂等键就是检索 trace。

    `rating > 0` 记 +1，否则 -1；失败由调用方降级为日志，不影响本地投票结果。
    """
    trace = (trace_id or "").strip()
    if not trace:
        return
    body: dict[str, Any] = {
        "trace_id": trace,
        "name": "user.rating",
        "value": 1.0 if rating > 0 else -1.0,
    }
    if comment:
        body["comment"] = comment
    if query:
        body["query"] = query
    meta = {key: value for key, value in (("chunk_id", chunk_id), ("surface", surface)) if value}
    if meta:
        body["meta"] = meta
    await _request(
        "POST", "/v1/feedback", access_token=access_token, json_body=body, retries=1
    )


async def run_definition(
    access_token: str,
    *,
    definition_id: str,
    inputs: dict[str, Any],
    timeout: float = 150.0,
) -> dict[str, Any]:
    """运行已发布的 NexusFlow 工作流定义，返回 `{status, output, run_id}`。

    引擎把运行结果包在 `{"definition": ..., "run": {...}}` 里；这里摊平成
    顶层字段，调用方不必感知两种包装。
    """
    response = await _request(
        "POST",
        f"/v1/workflows/definitions/{definition_id}/run",
        access_token=access_token,
        json_body={"input": inputs},
        timeout=timeout,
    )
    payload = _json_object(response)
    run = payload.get("run")
    if isinstance(run, dict):
        for key in ("status", "run_id", "output"):
            if key in run and key not in payload:
                payload[key] = run[key]
    return payload


async def execute_sandbox(
    access_token: str,
    *,
    runtime: str,
    code: str,
    input_json: str = "",
    timeout_s: int = 20,
) -> dict[str, Any]:
    """`POST /v1/sandbox/execute`：在 NexusFlow 沙箱里运行一段代码。

    契约（与网关 `sandboxReq` 对齐）：`runtime` 只认 python / node；
    输入写成沙箱内的 `/tmp/input.json`（沙箱没有 stdin），输出以
    `success/stdout/stderr/error_msg` 为准。
    """
    response = await _request(
        "POST",
        "/v1/sandbox/execute",
        access_token=access_token,
        json_body={
            "runtime": runtime,
            "code": code,
            "input_json": input_json,
            "timeout_seconds": int(timeout_s),
        },
        timeout=SANDBOX_TIMEOUT_S,
    )
    payload = _json_object(response)
    return {
        "success": bool(payload.get("success")),
        "stdout": str(payload.get("stdout") or ""),
        "stderr": str(payload.get("stderr") or ""),
        "output_json": str(payload.get("output_json") or ""),
        "sandbox_id": str(payload.get("sandbox_id") or ""),
        "error": str(payload.get("error_msg") or ""),
    }
