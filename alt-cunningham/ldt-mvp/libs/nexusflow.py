"""Central NexusFlow client for the fused digital-human runtime.

All text generation, embeddings, knowledge retrieval, long-term memory and
platform health checks cross this boundary. The legacy local backends remain
available only when ``nexusflow.enabled`` is false; in fused mode failures are
raised as structured platform errors and are never replaced by local output.
"""
from __future__ import annotations

import contextlib
import contextvars
import http.client
import json
import logging
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any

log = logging.getLogger("nexusflow")

CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
UNAVAILABLE_MESSAGE = "该能力当前不可用，请稍后重试"


@dataclass(frozen=True)
class NexusFlowScope:
    account_id: str
    persona_id: str = "_default"
    team_id: str = "_default"
    profile: str = "private"
    shareable: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "persona_id": self.persona_id or "_default",
            "team_id": self.team_id or "_default",
            "profile": self.profile if self.profile in {"private", "public"} else "private",
            "shareable": bool(self.shareable),
        }


_SCOPE: contextvars.ContextVar[NexusFlowScope | None] = contextvars.ContextVar(
    "nexusflow_scope", default=None
)
_TRACE_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "nexusflow_trace_id", default=None
)


@contextlib.contextmanager
def request_scope(
    *,
    account_id: str,
    persona_id: str | None = None,
    team_id: str | None = None,
    profile: str = "private",
    shareable: bool = False,
    trace_id: str | None = None,
) -> Iterator[None]:
    """Propagate the real end-user identity to every nested client call."""
    scope_token = _SCOPE.set(
        NexusFlowScope(
            account_id=str(account_id or ""),
            persona_id=str(persona_id or "_default"),
            team_id=str(team_id or "_default"),
            profile=profile,
            shareable=bool(shareable),
        )
    )
    trace_token = _TRACE_ID.set(trace_id) if trace_id else None
    try:
        yield
    finally:
        _SCOPE.reset(scope_token)
        if trace_token is not None:
            _TRACE_ID.reset(trace_token)


def current_scope(config: Any = None) -> NexusFlowScope:
    scope = _SCOPE.get()
    if scope is not None:
        return scope
    if config is None:
        return NexusFlowScope(account_id="")
    return NexusFlowScope(
        account_id=str(config.account_id or ""),
        persona_id=str(config.persona_id or "_default"),
        team_id=str(config.team_id or "_default"),
        profile=str(config.profile or "private"),
        shareable=bool(config.shareable),
    )


class NexusFlowError(RuntimeError):
    """Structured error returned by the NexusFlow boundary."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 503,
        retryable: bool = False,
        trace_id: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = int(status)
        self.retryable = bool(retryable)
        self.trace_id = trace_id

    def envelope(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
            }
        }
        if self.trace_id:
            result["error"]["trace_id"] = self.trace_id
        return result


class CapabilityUnavailable(NexusFlowError):
    def __init__(self, message: str = UNAVAILABLE_MESSAGE, *, trace_id: str = "") -> None:
        super().__init__(
            CAPABILITY_UNAVAILABLE,
            message,
            status=503,
            retryable=True,
            trace_id=trace_id,
        )


def _error_from_http(status: int, body: bytes, trace_id: str) -> NexusFlowError:
    message = f"NexusFlow HTTP {status}"
    try:
        parsed = json.loads(body.decode("utf-8"))
        if isinstance(parsed, dict):
            detail = parsed.get("error") or parsed.get("detail")
            if isinstance(detail, dict):
                message = str(detail.get("message") or detail.get("code") or message)
            elif detail:
                message = str(detail)
    except (ValueError, UnicodeDecodeError):
        pass
    if status == 401:
        return NexusFlowError("AUTH_REQUIRED", "NexusFlow 身份无效或已过期",
                              status=401, trace_id=trace_id)
    if status == 403:
        return NexusFlowError("CAPABILITY_FORBIDDEN", message,
                              status=403, trace_id=trace_id)
    if status == 429:
        return NexusFlowError("CAPABILITY_THROTTLED", "该能力已触发限流，请稍后重试",
                              status=429, retryable=True, trace_id=trace_id)
    if status >= 500:
        return CapabilityUnavailable(UNAVAILABLE_MESSAGE, trace_id=trace_id)
    return NexusFlowError("CAPABILITY_REQUEST_REJECTED", message,
                          status=502, trace_id=trace_id)


def _sse_payloads(stream: Any) -> Iterator[str]:
    for line in stream:
        text = line.decode("utf-8", "strict").strip()
        if text.startswith("data:"):
            yield text[len("data:"):].strip()


class NexusFlowClient:
    """Single authenticated client for every NexusFlow capability."""

    def __init__(self, config: Any) -> None:
        self.config = config
        self.base_url = str(config.resolved_base_url()).rstrip("/")
        self._last_failure = ""
        self._last_failure_at = 0.0

    def _trace(self) -> str:
        return _TRACE_ID.get() or uuid.uuid4().hex

    def _scope(self) -> NexusFlowScope:
        return current_scope(self.config)

    def _headers(self, trace_id: str) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Trace-ID": trace_id,
        }
        token = str(self.config.bearer_token or "")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if self.config.tenant_id:
            headers["X-Tenant-ID"] = str(self.config.tenant_id)
        if self.config.auth_mode == "api_key":
            account_id = self._scope().account_id
            if account_id:
                headers["X-User-ID"] = account_id
        return headers

    def _ssl_context(self) -> ssl.SSLContext | None:
        if not self.base_url.lower().startswith("https://"):
            return None
        ctx = ssl.create_default_context()
        if not bool(self.config.verify_tls):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _open(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        trace_id: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> urllib.response.addinfourl:
        trace = trace_id or self._trace()
        url = self.base_url + path
        if params:
            clean = {
                key: value
                for key, value in params.items()
                if value is not None
            }
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request_headers = self._headers(trace)
        request_headers.update(headers or {})
        req = urllib.request.Request(
            url, data=body, headers=request_headers, method=method
        )
        try:
            return urllib.request.urlopen(
                req,
                timeout=float(timeout or self.config.timeout_s),
                context=self._ssl_context(),
            )
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            raise _error_from_http(exc.code, raw, trace) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise CapabilityUnavailable(
                f"{UNAVAILABLE_MESSAGE}（NexusFlow 连接失败）", trace_id=trace
            ) from exc

    def _json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | list[Any]:
        trace = self._trace()
        attempts = max(0, int(self.config.max_retries)) + 1
        last_error: NexusFlowError | None = None
        for attempt in range(attempts):
            try:
                with self._open(
                    method,
                    path,
                    payload=payload,
                    params=params,
                    timeout=timeout,
                    trace_id=trace,
                    headers=headers,
                ) as resp:
                    raw = resp.read()
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as exc:
                    raise CapabilityUnavailable(
                        "NexusFlow 返回了无法解析的响应", trace_id=trace
                    ) from exc
                if not isinstance(parsed, (dict, list)):
                    raise CapabilityUnavailable(
                        "NexusFlow 返回了非法响应", trace_id=trace
                    )
                self._last_failure = ""
                return parsed
            except NexusFlowError as exc:
                last_error = exc
                self._last_failure = exc.message
                self._last_failure_at = time.time()
                retryable = exc.retryable or (
                    exc.code == CAPABILITY_UNAVAILABLE and method.upper() == "GET"
                )
                if attempt + 1 >= attempts or not retryable:
                    raise
                time.sleep(max(0.0, float(self.config.retry_backoff_s)) * (attempt + 1))
        assert last_error is not None
        raise last_error

    def upload_text(
        self,
        filename: str,
        text: str,
        *,
        kb_id: str | None = None,
        metadata: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Upload UTF-8 text as a Markdown file through the tenant KB boundary."""
        trace = self._trace()
        boundary = "----nexusflow-" + uuid.uuid4().hex
        parts: list[bytes] = []

        def add_field(name: str, value: str) -> None:
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode()
            )

        if str(kb_id or "").strip():
            add_field("kb_id", str(kb_id).strip())
        for key, value in (metadata or {}).items():
            add_field(str(key), str(value))
        safe_name = str(filename or "persona-material.md").replace("\\", "_").replace("/", "_")
        if not safe_name.lower().endswith((".md", ".txt")):
            safe_name += ".md"
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
                "Content-Type: text/markdown; charset=utf-8\r\n\r\n"
            ).encode()
        )
        parts.append(str(text or "").encode())
        parts.append(f"\r\n--{boundary}--\r\n".encode("ascii"))
        body = b"".join(parts)
        headers = self._headers(trace)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        request = urllib.request.Request(
            self.base_url + "/v1/files",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=float(timeout or self.config.timeout_s),
                context=self._ssl_context(),
            ) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            raise _error_from_http(exc.code, raw, trace) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise CapabilityUnavailable(
                f"{UNAVAILABLE_MESSAGE} (NexusFlow upload failed)", trace_id=trace
            ) from exc
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise CapabilityUnavailable(
                "NexusFlow returned an invalid upload response", trace_id=trace
            ) from exc
        if not isinstance(parsed, dict):
            raise CapabilityUnavailable(
                "NexusFlow returned an invalid upload response", trace_id=trace
            )
        self._last_failure = ""
        return parsed

    # ------------------------------------------------------------ LLM
    def complete(self, messages: list[dict[str, str]], **kw: Any) -> str:
        payload: dict[str, Any] = {
            "model": str(kw.get("model") or self.config.chat_model),
            "messages": messages,
            "temperature": float(kw.get("temperature", 0.7)),
            "max_tokens": int(kw.get("max_tokens", 256)),
            "kb_id": str(self.config.knowledge_base_id),
        }
        extra = dict(kw.get("extra") or {})
        for key, value in extra.items():
            payload.setdefault(key, value)
        data = self._json(
            "POST",
            "/v1/openai/chat/completions",
            payload=payload,
            timeout=float(kw.get("timeout") or self.config.timeout_s),
            headers=(
                {"X-NexusFlow-Route": "llm"}
                if bool(kw.get("direct"))
                else None
            ),
        )
        if not isinstance(data, dict):
            raise CapabilityUnavailable("NexusFlow 返回了非法聊天响应")
        try:
            content = str(data["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError) as exc:
            raise CapabilityUnavailable("NexusFlow 返回了非法聊天响应") from exc
        if not content.strip():
            raise CapabilityUnavailable("NexusFlow 返回了空生成结果")
        return content

    def stream(self, messages: list[dict[str, str]], **kw: Any) -> Iterator[str]:
        payload: dict[str, Any] = {
            "model": str(kw.get("model") or self.config.chat_model),
            "messages": messages,
            "temperature": float(kw.get("temperature", 0.7)),
            "max_tokens": int(kw.get("max_tokens", 256)),
            "stream": True,
            "kb_id": str(self.config.knowledge_base_id),
        }
        trace = self._trace()
        saw_content = False
        terminated = False
        with self._open(
            "POST",
            "/v1/openai/chat/completions",
            payload=payload,
            timeout=float(kw.get("timeout") or self.config.stream_timeout_s),
            trace_id=trace,
        ) as resp:
            try:
                for payload_text in _sse_payloads(resp):
                    if payload_text == "[DONE]":
                        terminated = True
                        break
                    try:
                        event = json.loads(payload_text)
                    except ValueError as exc:
                        raise CapabilityUnavailable(
                            "NexusFlow 流式响应格式非法", trace_id=trace
                        ) from exc
                    choices = event.get("choices") if isinstance(event, dict) else None
                    if not isinstance(choices, list) or not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    content = delta.get("content") if isinstance(delta, dict) else None
                    if content:
                        saw_content = True
                        yield str(content)
                    if choices[0].get("finish_reason"):
                        terminated = True
            except (UnicodeDecodeError, OSError, http.client.HTTPException) as exc:
                raise CapabilityUnavailable(
                    "NexusFlow 流式响应中断", trace_id=trace
                ) from exc
        if not saw_content or not terminated:
            raise CapabilityUnavailable("NexusFlow 流式响应中断或为空", trace_id=trace)

    def chat_backend(self) -> NexusFlowChat:
        return NexusFlowChat(self)

    # ------------------------------------------------------------ embeddings
    def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        data = self._json(
            "POST",
            "/v1/embeddings",
            payload={
                "model": str(model or self.config.embedding_model),
                "input": texts,
            },
        )
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise CapabilityUnavailable("NexusFlow 返回了非法 Embedding 响应")
        by_index: dict[int, list[float]] = {}
        for item in data["data"]:
            if not isinstance(item, dict):
                raise CapabilityUnavailable("NexusFlow 返回了非法 Embedding 项")
            try:
                by_index[int(item.get("index", len(by_index)))] = [
                    float(value) for value in item["embedding"]
                ]
            except (KeyError, TypeError, ValueError) as exc:
                raise CapabilityUnavailable("NexusFlow 返回了非法 Embedding 项") from exc
        vectors = [by_index[index] for index in range(len(texts))]
        if len(vectors) != len(texts) or any(not vector for vector in vectors):
            raise CapabilityUnavailable("NexusFlow 返回了不完整 Embedding")
        return vectors

    # ------------------------------------------------------------ memory
    def memory_search(self, query: str, *, top_k: int = 5) -> list[dict[str, Any]]:
        data = self._json(
            "POST",
            "/v1/memories/search",
            payload={
                "query": query,
                "top_k": max(1, int(top_k)),
                "scope": self._scope().as_dict(),
            },
        )
        if not isinstance(data, dict) or not isinstance(data.get("memories"), list):
            raise CapabilityUnavailable("NexusFlow 返回了非法记忆检索响应")
        return [dict(item) for item in data["memories"] if isinstance(item, dict)]

    def memory_extract(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        data = self._json(
            "POST",
            "/v1/memories/extract",
            payload={
                "messages": messages,
                "scope": self._scope().as_dict(),
            },
        )
        if not isinstance(data, dict):
            raise CapabilityUnavailable("NexusFlow 返回了非法记忆抽取响应")
        return data

    def memory_list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        scope = self._scope().as_dict()
        data = self._json(
            "GET",
            "/v1/memories",
            params={"limit": max(1, min(int(limit), 100)), **scope},
        )
        if not isinstance(data, list):
            raise CapabilityUnavailable("NexusFlow 返回了非法记忆列表")
        return [dict(item) for item in data if isinstance(item, dict)]

    def memory_delete(self, memory_id: str) -> bool:
        data = self._json(
            "DELETE",
            "/v1/memories/" + urllib.parse.quote(str(memory_id), safe=""),
        )
        return bool(isinstance(data, dict) and data.get("deleted"))

    # ------------------------------------------------------------ knowledge
    def knowledge_search(
        self,
        query: str,
        *,
        top_k: int = 5,
        kb_id: str | None = None,
        filters: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "query": query,
            "kb_id": str(kb_id or self.config.knowledge_base_id),
            "final_top_n": max(1, int(top_k)),
        }
        if filters:
            payload["filters"] = {
                str(key): str(value) for key, value in filters.items()
                if str(value or "").strip()
            }
        data = self._json(
            "POST",
            "/v1/search",
            payload=payload,
        )
        if not isinstance(data, dict):
            raise CapabilityUnavailable("NexusFlow 返回了非法知识检索响应")
        chunks = data.get("results") or data.get("chunks") or []
        if not isinstance(chunks, list):
            raise CapabilityUnavailable("NexusFlow 返回了非法知识检索响应")
        return [dict(item) for item in chunks if isinstance(item, dict)]

    def task_status(self, task_id: str, *, kb_id: str | None = None) -> dict[str, Any]:
        data = self._json(
            "GET",
            "/v1/tasks/" + urllib.parse.quote(str(task_id), safe=""),
            params={"kb_id": str(kb_id or self.config.knowledge_base_id)},
        )
        if not isinstance(data, dict):
            raise CapabilityUnavailable("NexusFlow returned an invalid task response")
        return data

    def capability_calls_me(self, *, limit: int = 20) -> list[dict[str, Any]]:
        data = self._json(
            "GET",
            "/v1/capability-calls/me",
            params={"limit": max(1, min(int(limit), 100))},
        )
        if not isinstance(data, dict) or not isinstance(data.get("calls"), list):
            raise CapabilityUnavailable("NexusFlow returned an invalid trace response")
        return [dict(item) for item in data["calls"] if isinstance(item, dict)]

    # ------------------------------------------------------------ health
    def health(self) -> dict[str, Any]:
        configured = bool(self.base_url and self.config.bearer_token)
        result: dict[str, Any] = {
            "enabled": True,
            "configured": configured,
            "base_url": self.base_url,
            "tenant_id": str(self.config.tenant_id or ""),
            "auth_mode": self.config.auth_mode,
            "reachable": False,
            "authenticated": False,
            "ready": False,
            "last_failure": self._last_failure,
            "last_failure_at": self._last_failure_at,
        }
        if not configured:
            result["last_failure"] = "base_url 或认证凭据未配置"
            return result
        try:
            try:
                health = self._json(
                    "GET", "/health", timeout=min(3.0, float(self.config.timeout_s))
                )
            except NexusFlowError as exc:
                # The gateway exposes /healthz while edge deployments historically
                # exposed /health. Accept both without weakening the authenticated
                # readiness probe below.
                if exc.status != 502:
                    raise
                health = self._json(
                    "GET", "/healthz", timeout=min(3.0, float(self.config.timeout_s))
                )
            result["reachable"] = True
            result["service_status"] = (
                health.get("status") if isinstance(health, dict) else "unknown"
            )
            self._json("GET", "/v1/models", timeout=min(3.0, float(self.config.timeout_s)))
            result["authenticated"] = True
            result["ready"] = True
            self._last_failure = ""
            result["last_failure"] = ""
        except NexusFlowError as exc:
            self._last_failure = exc.message
            self._last_failure_at = time.time()
            result["last_failure"] = exc.message
            result["last_failure_code"] = exc.code
            result["authenticated"] = exc.code not in {"AUTH_REQUIRED", CAPABILITY_UNAVAILABLE}
        return result


class NexusFlowChat:
    """ChatBackend adapter consumed by ``BackendChain`` and Cortex."""

    name = "nexusflow-chat"

    def __init__(self, client: NexusFlowClient) -> None:
        self.client = client

    def available(self) -> bool:
        return True

    def complete(self, messages: list[dict[str, str]], **kw: Any) -> str:
        return self.client.complete(messages, **kw)

    def stream(self, messages: list[dict[str, str]], **kw: Any) -> Iterator[str]:
        return self.client.stream(messages, **kw)


def configure_request_scope(config: Any, **overrides: Any) -> NexusFlowScope:
    """Return the configured scope with optional per-request overrides."""
    current = NexusFlowScope(
        account_id=str(config.account_id or ""),
        persona_id=str(config.persona_id or "_default"),
        team_id=str(config.team_id or "_default"),
        profile=str(config.profile or "private"),
        shareable=bool(config.shareable),
    )
    return replace(current, **overrides)
