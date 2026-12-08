"""后端抽象层：LLM / TTS / ASR 的统一接口 + 云 API 降级链。

为什么单独一层
--------------
上层（dialogue / cortex / reflect）只关心三个动作——"把文本变成回复"
"把文本变成声音""把声音变成文本"，不该关心底下是本地小模型、云 API，
还是零依赖降级。把这三件事收敛到同一组 Protocol + ``BackendChain``：
任何一路挂掉都自动往下退，这样"没有模型也能跑通闭环"这条硬约束在真实运行时
同样成立，而不只是单测里成立。

三档降级链（从近到远）
----------------------
    LLM: 本地 OpenAI 兼容（Ollama / vLLM / llama.cpp）→ 云 API → HeuristicChat（零依赖）
    TTS: 本地引擎（CosyVoice / GPT-SoVITS）→ 云 API → SilentTTS（占位静音）
    ASR: 本地 faster-whisper → 云 API → StubASR（返回空串）

依赖
----
只用标准库（``urllib`` / ``ssl`` / ``wave`` / ``json``）+ numpy。
**不** import ``openai`` / ``requests`` / ``soundfile``——这一层本身就是
"没装那些包时的兜底"，如果它自己还需要那些包，降级就无从谈起。

与 services/audio/tts.py 的关系
-------------------------------
``services/audio/tts.py`` 是"本地引擎适配层"（CosyVoice / GPT-SoVITS 的具体加载代码）；
本模块是"统一接口 + 云通道 + 兜底实现"。两者互补：``build_tts`` 选本地引擎，
选不到时由本模块的 ``SilentTTS`` / ``OpenAICompatTTS`` 顶上。
"""
from __future__ import annotations

import io
import json
import logging
import ssl
import time
import urllib.error
import urllib.request
import uuid
import wave
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Protocol

import numpy as np

log = logging.getLogger("backends")

DEFAULT_TIMEOUT_S = 10.0
_TTS_CHUNK_MS = 100          # 云 TTS 解码后按 100ms 一块吐出，便于下游流式播放


# ================================================================ HTTP 工具
def _ssl_ctx() -> ssl.SSLContext:
    """允许自签证书：本地 Ollama / 内网网关常见，不能因为证书校验把它们拒了。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _headers(api_key: str, content_type: str | None = "application/json") -> dict[str, str]:
    h: dict[str, str] = {}
    if content_type:
        h["Content-Type"] = content_type
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    return h


def _post(url: str, data: bytes, api_key: str = "", timeout: float = DEFAULT_TIMEOUT_S,
          content_type: str | None = "application/json"):
    """POST 并返回响应对象（调用方负责 close）。零依赖，用 urllib。"""
    req = urllib.request.Request(
        url, data=data, headers=_headers(api_key, content_type), method="POST"
    )
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx())


def _iter_sse(resp) -> Iterator[str]:
    """从 OpenAI 兼容的流式响应里逐条抽出 ``data:`` 负载。"""
    for raw in resp:
        line = raw.decode("utf-8", "ignore").strip()
        if not line or not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            break
        yield payload


# ================================================================ 信号工具
def resample_linear(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """线性重采样。TTS 源多为 22.05k/24k，到 48k 的插值误差可忽略。"""
    x = np.asarray(x, dtype="float32").reshape(-1)
    if sr_in == sr_out or x.size == 0:
        return x.astype("float32")
    n_out = int(round(x.size * sr_out / sr_in))
    if n_out <= 0:
        return np.zeros(0, dtype="float32")
    idx = np.linspace(0, x.size - 1, n_out)
    return np.interp(idx, np.arange(x.size), x).astype("float32")


def encode_wav(samples: np.ndarray, sample_rate: int, channels: int = 1) -> bytes:
    """float32 [-1,1] → 16bit PCM WAV 字节流（标准库 wave，零依赖）。"""
    x = np.asarray(samples, dtype="float32")
    if channels > 1:
        x = x.reshape(-1, channels)
    pcm = np.clip(x, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    """16bit PCM WAV → (float32 单声道, sample_rate)。解不出时返回空。"""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            sr = w.getframerate()
            n = w.getnframes()
            ch = w.getnchannels()
            raw = w.readframes(n)
    except (wave.Error, EOFError):
        return np.zeros(0, dtype="float32"), 0
    pcm = np.frombuffer(raw, dtype="<i2").astype("float32") / 32767.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    return pcm, sr


# ================================================================ LLM（Chat）
class ChatBackend(Protocol):
    name: str

    def available(self) -> bool: ...                                    # pragma: no cover
    def complete(self, messages: list[dict[str, str]], **kw) -> str: ...  # pragma: no cover
    def stream(self, messages: list[dict[str, str]], **kw) -> Iterator[str]: ...  # pragma: no cover


# ---------------------------------------------------------------- 降级链的一档
LLM_TIMEOUT_S = 3.0        # 单档 LLM 的首包上限。超时就换下一档，别让观众等


@dataclass
class LLMEndpoint:
    """LLM 降级链上的一档：一个 OpenAI 兼容接入点。

    为什么需要"一档一档"而不是"选一个"
    ----------------------------------
    云 API 一定会挂、一定会限流、一定会有尾延迟。没有降级链，
    直播中途 LLM 一抖，数字人就哑了（见 docs/architecture-v2.md §2.3）。

    实测（2026-10-20，本项目 prompt、3 轮）：
        阿里百炼 qwen-plus-character   TTFT P50 0.52s  P95 0.52s   ← 最稳，人设感最强
        DeepSeek deepseek-chat         TTFT P50 0.62s  P95 1.03s   ← 备用，质量也好
        本地 LM Studio qwen3.5-9b      TTFT P50 0.10s               ← 兜底，不花钱但抢显存
    判据是 P95 < 500ms 且 P95/P50 < 2（§R-1）。

    ``timeout`` 故意比默认的 10s 短：这是"首包上限"，不是"总生成上限"。
    流式响应只要首包到了就会继续吐字，不会因为这个 timeout 被砍断。
    """

    label: str = ""
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    temperature: float = 0.7
    max_tokens: int = 256
    timeout: float = LLM_TIMEOUT_S
    # 额外请求体字段（原样并进 payload）。用于模型私有开关，例如
    # DeepSeek V4.x 的 ``thinking: {type: disabled}``——它默认开「思考」，
    # 200~300 tokens 的预算会被 reasoning 吃光、content 返回空字符串
    # （症状：/chat 明明走的是 LLM，回复却是 "（无 LLM）…"，向导起草报
    # "返回的不是合法 JSON"）。2026-11-21 实测。
    extra: dict[str, Any] = field(default_factory=dict)

    def build(self) -> "OpenAICompatChat":
        if not (self.base_url and self.model):
            raise ValueError(f"LLMEndpoint({self.label or '?'}) 缺少 base_url / model")
        return OpenAICompatChat(
            base_url=self.base_url, model=self.model, api_key=self.api_key,
            temperature=self.temperature, max_tokens=self.max_tokens,
            timeout=self.timeout, extra=dict(self.extra or {}),
        )


def _normalize_endpoint(ep: Any, defaults: dict[str, Any]) -> LLMEndpoint | None:
    """把 dict / LLMEndpoint / 字符串统一成 LLMEndpoint。认不出来的返回 None。"""
    if isinstance(ep, LLMEndpoint):
        return ep
    if isinstance(ep, str):
        # 允许直接写 "https://api.deepseek.com|deepseek-chat" 这种简写
        parts = [p.strip() for p in ep.split("|")]
        if len(parts) >= 2:
            return LLMEndpoint(label=parts[0], base_url=parts[1],
                               model=parts[2] if len(parts) > 2 else "",
                               api_key=defaults.get("api_key", ""))
        return None
    if isinstance(ep, dict):
        d = dict(ep)
        if not (d.get("base_url") and d.get("model")):
            return None
        for k, v in defaults.items():
            d.setdefault(k, v)
        return LLMEndpoint(
            label=str(d.get("label", "")),
            base_url=str(d["base_url"]),
            model=str(d["model"]),
            api_key=str(d.get("api_key", "") or defaults.get("api_key", "")),
            temperature=float(d.get("temperature", 0.7)),
            max_tokens=int(d.get("max_tokens", 256)),
            timeout=float(d.get("timeout", defaults.get("timeout", LLM_TIMEOUT_S))),
            extra=dict(d.get("extra") or {}),
        )
    return None


class HeuristicChat:
    """零依赖降级：没有 LLM 也能给出（笨但稳定的）回复，保证对话闭环不空转。

    它不做任何理解，只是把最后一条用户消息回读一遍——目的不是"答得好"，
    而是"链路跑得通、能在没有模型时验证上下游"。
    """

    name = "heuristic-chat"

    def available(self) -> bool:
        return True

    def complete(self, messages: list[dict[str, str]], **kw) -> str:
        user = _last_user(messages)
        return f"（无 LLM）我听到你说：{user}"

    def stream(self, messages: list[dict[str, str]], **kw) -> Iterator[str]:
        text = self.complete(messages, **kw)
        for ch in text:
            yield ch


class OpenAICompatChat:
    """OpenAI 兼容的 /chat/completions（本地 Ollama / vLLM / 云 API 通用）。

    支持 stream=True（SSE）与一次性两种模式；任何网络异常都往上抛，
    由 ``BackendChain`` 决定是否降级到下一个后端。
    """

    name = "openai-compat-chat"

    def __init__(self, *, base_url: str, model: str, api_key: str = "",
                 temperature: float = 0.7, max_tokens: int = 256,
                 timeout: float = DEFAULT_TIMEOUT_S,
                 extra: dict[str, Any] | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.extra = dict(extra or {})

    def available(self) -> bool:
        return bool(self.base_url and self.model)

    def _endpoint(self) -> str:
        # 允许传入已经带 /chat/completions 的完整地址
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return self.base_url + "/chat/completions"

    def _body(self, messages, stream: bool) -> bytes:
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": messages,
            **({"stream": True} if stream else {}),
        }
        # 模型私有开关（如 thinking 关闭）原样透传；显式字段优先，避免被
        # extra 误改 model/messages 这类结构性字段。
        for k, v in self.extra.items():
            payload.setdefault(k, v)
        return json.dumps(payload).encode()

    def complete(self, messages: list[dict[str, str]], **kw) -> str:
        with _post(self._endpoint(), self._body(messages, False),
                   self.api_key, self.timeout) as resp:
            data = json.loads(resp.read())
        return str(data["choices"][0]["message"]["content"])

    def stream(self, messages: list[dict[str, str]], **kw) -> Iterator[str]:
        resp = _post(self._endpoint(), self._body(messages, True),
                     self.api_key, self.timeout)
        try:
            for payload in _iter_sse(resp):
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                content = (choices[0].get("delta") or {}).get("content")
                if content:
                    yield content
        finally:
            resp.close()


# ================================================================ TTS
class TTSBackend(Protocol):
    name: str

    def available(self) -> bool: ...                                       # pragma: no cover
    def synthesize(self, text: str, sample_rate: int, **kw) -> Iterator[np.ndarray]: ...  # pragma: no cover


class SilentTTS:
    """零依赖降级：按 4 字/秒估算时长，输出等长静音，保证链路不崩、可调试下游。"""

    name = "silent-tts"

    def available(self) -> bool:
        return True

    def synthesize(self, text: str, sample_rate: int, **kw) -> Iterator[np.ndarray]:
        n = int(sample_rate * max(0.5, len(text) / 4.0))
        step = int(sample_rate * _TTS_CHUNK_MS / 1000)
        for i in range(0, n, step):
            yield np.zeros(min(step, n - i), dtype="float32")


class OpenAICompatTTS:
    """OpenAI 兼容的 /audio/speech：POST 返回 WAV，本地解码成 float32 流。

    ``voice_map`` 可选——按语言路由不同音色（如 {"zh": "alloy", "en": "echo"}），
    与 libs/expression.py 的多语言路由配合。
    """

    name = "openai-compat-tts"

    def __init__(self, *, base_url: str, model: str = "tts-1", voice: str = "alloy",
                 api_key: str = "", response_format: str = "wav",
                 voice_map: dict[str, str] | None = None,
                 timeout: float = DEFAULT_TIMEOUT_S) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.voice = voice
        self.api_key = api_key
        self.response_format = response_format
        self.voice_map = voice_map or {}
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.base_url)

    def _endpoint(self) -> str:
        if self.base_url.endswith("/audio/speech"):
            return self.base_url
        return self.base_url + "/audio/speech"

    def _voice_for(self, text: str, kw: dict) -> str:
        if kw.get("voice"):
            return str(kw["voice"])
        if self.voice_map:
            from libs.expression import detect_language   # 延迟 import 防循环依赖
            return self.voice_map.get(detect_language(text), self.voice)
        return self.voice

    def synthesize(self, text: str, sample_rate: int, **kw) -> Iterator[np.ndarray]:
        body = json.dumps({
            "model": kw.get("model", self.model),
            "input": text,
            "voice": self._voice_for(text, kw),
            "response_format": self.response_format,
        }).encode()
        with _post(self._endpoint(), body, self.api_key, self.timeout) as resp:
            data = resp.read()
        pcm, sr = decode_wav(data)
        if pcm.size == 0 or sr == 0:
            return
        pcm = resample_linear(pcm, sr, sample_rate)
        step = max(1, int(sample_rate * _TTS_CHUNK_MS / 1000))
        for i in range(0, pcm.size, step):
            yield pcm[i:i + step].astype("float32")


# ================================================================ ASR
class ASRBackend(Protocol):
    name: str

    def available(self) -> bool: ...                                        # pragma: no cover
    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000,
                   language: str = "zh", **kw) -> str: ...                  # pragma: no cover


class StubASR:
    """零依赖降级：不识别、返回空串。上层据此判定"本轮没有有效输入"。"""

    name = "stub-asr"

    def available(self) -> bool:
        return True

    def transcribe(self, audio, sample_rate: int = 16000, language: str = "zh", **kw) -> str:
        return ""


class OpenAICompatASR:
    """OpenAI 兼容的 /audio/transcriptions：手工拼 multipart（零依赖）。"""

    name = "openai-compat-asr"

    def __init__(self, *, base_url: str, model: str = "whisper-1", api_key: str = "",
                 timeout: float = DEFAULT_TIMEOUT_S) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.base_url)

    def _endpoint(self) -> str:
        if self.base_url.endswith("/audio/transcriptions"):
            return self.base_url
        return self.base_url + "/audio/transcriptions"

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000,
                   language: str = "zh", **kw) -> str:
        wav = encode_wav(audio, sample_rate)
        boundary, payload = _multipart(
            fields={"model": kw.get("model", self.model), "language": language},
            filename="audio.wav", file_bytes=wav, content_type="audio/wav",
        )
        with _post(self._endpoint(), payload, self.api_key, self.timeout,
                   content_type=f"multipart/form-data; boundary={boundary}") as resp:
            data = json.loads(resp.read())
        return str(data.get("text", ""))


def _multipart(*, fields: dict[str, str], filename: str, file_bytes: bytes,
               content_type: str = "audio/wav") -> tuple[str, bytes]:
    """手工拼 multipart/form-data。返回 (boundary, body)。"""
    boundary = "----ldt" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        )
    chunks.append(
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"{filename}\"\r\nContent-Type: {content_type}\r\n\r\n").encode()
    )
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return boundary, b"".join(chunks)


# ================================================================ 降级链
@dataclass
class ChainAttempt:
    name: str
    ok: bool
    error: str = ""
    elapsed_ms: float = 0.0


class BackendChain:
    """按顺序尝试多个后端：第一个可用且不抛异常的后端胜出。

    用法：
        chain = BackendChain("chat", [local, cloud, heuristic])
        text = chain.invoke("complete", messages)          # 普通返回
        for delta in chain.invoke_stream("stream", msgs):  # 生成器
            ...

    生成器的坑：调用生成器函数本身不执行函数体，异常要到第一次迭代才抛出。
    所以 ``invoke_stream`` 会强制先取第一项，用"首项是否成功产出"判断这个后端
    是否真的可用，不可用就换下一个。
    """

    def __init__(self, name: str, backends: list[Any], *,
                 logger: logging.Logger | None = None) -> None:
        self.name = name
        self.backends = list(backends)
        self.log = logger or log
        self.attempts: list[ChainAttempt] = []

    # -- 查询 ------------------------------------------------------------
    def available(self) -> list[Any]:
        out: list[Any] = []
        for b in self.backends:
            try:
                if b is not None and b.available():
                    out.append(b)
            except Exception:            # noqa: BLE001 —— available() 不应抛，抛了当不可用
                continue
        return out

    def resolve(self) -> Any | None:
        avail = self.available()
        return avail[0] if avail else None

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": getattr(b, "name", type(b).__name__),
             "available": bool(b is not None and _safe_available(b))}
            for b in self.backends
        ]

    # -- 调用 ------------------------------------------------------------
    def invoke(self, method: str, *args, **kwargs) -> Any:
        """普通返回型调用；全部失败则抛最后一个异常（或 RuntimeError）。"""
        last_err: Exception | None = None
        for b in self.available():
            t0 = time.perf_counter()
            try:
                result = getattr(b, method)(*args, **kwargs)
            except Exception as e:       # noqa: BLE001 —— 降级链的核心：失败继续
                last_err = e
                self._record(b, False, e, t0)
                continue
            self._record(b, True, None, t0)
            return result
        raise last_err or RuntimeError(f"BackendChain({self.name}) 无可用后端")

    def invoke_stream(self, method: str, *args, **kwargs) -> Iterator[Any]:
        """生成器调用；用首个元素探测可用性，失败换下一后端。"""
        last_err: Exception | None = None
        for b in self.available():
            t0 = time.perf_counter()
            # 注意：普通函数（非生成器）在调用时就可能抛异常，此时还没拿到生成器对象，
            # 异常发生在 next() 之前。所以取生成器这一步也必须包在 try 里。
            try:
                gen = getattr(b, method)(*args, **kwargs)
            except Exception as e:       # noqa: BLE001
                last_err = e
                self._record(b, False, e, t0)
                continue
            it = iter(gen)
            try:
                first = next(it)
            except StopIteration:
                self._record(b, True, None, t0)   # 空流算成功
                return
            except Exception as e:       # noqa: BLE001
                last_err = e
                self._record(b, False, e, t0)
                continue
            self._record(b, True, None, t0)
            yield first
            try:
                for item in it:
                    yield item
            except Exception as e:       # noqa: BLE001 —— 中途断流：不再重放，避免重复输出
                last_err = e
                self.log.warning("chain %s: %s 中途断流: %s",
                                 self.name, getattr(b, "name", b), e)
            return
        if last_err is not None:
            raise last_err

    def _record(self, backend: Any, ok: bool, err: Exception | None, t0: float) -> None:
        attempt = ChainAttempt(
            name=getattr(backend, "name", type(backend).__name__),
            ok=ok, error=(str(err) if err else ""),
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 2),
        )
        self.attempts.append(attempt)
        if not ok:
            self.log.warning("chain %s: %s 失败(%s)，尝试下一个", self.name,
                             attempt.name, attempt.error)


def _safe_available(b: Any) -> bool:
    try:
        return bool(b.available())
    except Exception:                    # noqa: BLE001
        return False


def _last_user(messages: list[dict[str, str]]) -> str:
    for m in reversed(messages or []):
        if m.get("role") == "user":
            return str(m.get("content") or "")
    return ""


# ================================================================ 描述 + 工厂
@dataclass
class BackendConfig:
    """从 config 抽出的、构造降级链所需的最小字段集。留空 = 不启用该档。"""

    # LLM（本地与云共用同一 OpenAI 兼容字段，改 base_url 即可切换）
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    llm_temperature: float = 0.7
    llm_max_tokens: int = 256
    # LLM 多级降级链（新）：list[LLMEndpoint | dict | "label|url|model"]。
    # 非空时优先用它，llm_base_url 作为兼容旧配置的单一档保留。
    llm_chain: list[Any] = field(default_factory=list)
    # TTS 云通道
    tts_cloud_url: str = ""
    tts_cloud_model: str = "tts-1"
    tts_cloud_voice: str = "alloy"
    # ASR 云通道
    asr_cloud_url: str = ""
    asr_cloud_model: str = "whisper-1"
    cloud_api_key: str = ""
    timeout_s: float = DEFAULT_TIMEOUT_S
    # 是否启用零依赖兜底（默认 True：没有模型也能跑通闭环）
    allow_heuristic: bool = True
    allow_silent: bool = True
    allow_stub: bool = True

    def llm_endpoints(self) -> list[LLMEndpoint]:
        """把 llm_chain 规范成 LLMEndpoint 列表；llm_base_url 兜底成最后一档。"""
        defaults = {
            "api_key": self.llm_api_key or self.cloud_api_key,
            "temperature": self.llm_temperature,
            "max_tokens": self.llm_max_tokens,
            "timeout": LLM_TIMEOUT_S,
        }
        out: list[LLMEndpoint] = []
        for ep in (self.llm_chain or []):
            norm = _normalize_endpoint(ep, defaults)
            if norm is not None:
                out.append(norm)
        if not out and self.llm_base_url and self.llm_model:
            out.append(LLMEndpoint(
                label=self.llm_model, base_url=self.llm_base_url, model=self.llm_model,
                api_key=defaults["api_key"], temperature=self.llm_temperature,
                max_tokens=self.llm_max_tokens, timeout=LLM_TIMEOUT_S,
            ))
        return out


def build_chat_chain(cfg: BackendConfig, logger: logging.Logger | None = None) -> BackendChain:
    """按顺序装配 LLM 后端：降级链 →（旧配置的单点）→ 零依赖启发式。

    顺序即优先级：第一个可用且首包不超时的胜出，挂了自动换下一个。
    """
    backends: list[Any] = []
    for ep in cfg.llm_endpoints():
        try:
            backends.append(ep.build())
        except ValueError as e:                    # noqa: BLE001 —— 缺字段的一档直接跳过
            (logger or log).warning("跳过无效 LLM 档位 %r: %s", ep.label or ep.base_url, e)
    if cfg.allow_heuristic:
        backends.append(HeuristicChat())
    return BackendChain("chat", backends, logger=logger)


def build_tts_chain(cfg: BackendConfig, logger: logging.Logger | None = None,
                    *, voice_map: dict[str, str] | None = None) -> BackendChain:
    backends: list[Any] = []
    if cfg.tts_cloud_url:
        backends.append(OpenAICompatTTS(
            base_url=cfg.tts_cloud_url, model=cfg.tts_cloud_model,
            voice=cfg.tts_cloud_voice, api_key=cfg.cloud_api_key,
            voice_map=voice_map, timeout=cfg.timeout_s,
        ))
    if cfg.allow_silent:
        backends.append(SilentTTS())
    return BackendChain("tts", backends, logger=logger)


def build_asr_chain(cfg: BackendConfig, logger: logging.Logger | None = None) -> BackendChain:
    backends: list[Any] = []
    if cfg.asr_cloud_url:
        backends.append(OpenAICompatASR(
            base_url=cfg.asr_cloud_url, model=cfg.asr_cloud_model,
            api_key=cfg.cloud_api_key, timeout=cfg.timeout_s,
        ))
    if cfg.allow_stub:
        backends.append(StubASR())
    return BackendChain("asr", backends, logger=logger)


def backend_config_from_dialogue(d, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> BackendConfig:
    """从 DialogueConfig 抽出 BackendConfig。缺省字段用 getattr 兜底，便于单测构造假 cfg。"""
    return BackendConfig(
        llm_base_url=getattr(d, "llm_base_url", ""),
        llm_model=getattr(d, "llm_model", ""),
        llm_api_key=getattr(d, "llm_api_key", ""),
        llm_temperature=getattr(d, "temperature", 0.7),
        llm_max_tokens=getattr(d, "max_tokens", 256),
        llm_chain=getattr(d, "llm_chain", []) or [],
        tts_cloud_url=getattr(d, "tts_cloud_url", ""),
        tts_cloud_model=getattr(d, "tts_cloud_model", "tts-1"),
        tts_cloud_voice=getattr(d, "tts_cloud_voice", "alloy"),
        asr_cloud_url=getattr(d, "asr_cloud_url", ""),
        asr_cloud_model=getattr(d, "asr_cloud_model", "whisper-1"),
        cloud_api_key=getattr(d, "cloud_api_key", ""),
        timeout_s=timeout_s,
    )
