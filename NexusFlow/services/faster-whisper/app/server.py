"""Bounded, OpenAI-compatible faster-whisper HTTP service.

The model is loaded once at process startup. Requests share that instance and
pass through a small admission queue so concurrency and queued memory are
bounded independently from HTTP server threads.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LOGGER = logging.getLogger("faster-whisper")
SAMPLE_RATE = 16_000
DEFAULT_MODEL_SHA256 = "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"


class APIError(Exception):
    def __init__(self, code: str, message: str, status: int, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable


class InvalidAudioError(ValueError):
    pass


class NoSpeechError(ValueError):
    pass


class CapacityQuotaReached(APIError):
    def __init__(self, message: str, *, status: int = 429, code: str = "SPEECH_CAPACITY_EXCEEDED"):
        super().__init__(code, message, status, retryable=True)


@dataclass(frozen=True)
class Config:
    host: str = "127.0.0.1"
    port: int = 9900
    model_dir: Path = Path("/models/large-v3-turbo")
    model_name: str = "large-v3-turbo"
    model_sha256: str = DEFAULT_MODEL_SHA256
    device: str = "auto"
    compute_type: str = "auto"
    cpu_threads: int = 4
    num_workers: int = 1
    max_concurrency: int = 1
    max_pending: int = 4
    queue_timeout_seconds: float = 10.0
    request_timeout_seconds: float = 120.0
    max_upload_bytes: int = 50 << 20
    min_audio_seconds: float = 0.10
    vad_filter: bool = True
    no_speech_threshold: float = 0.60
    beam_size: int = 1
    api_key: str = ""

    @classmethod
    def from_env(cls) -> Config:
        return cls(
            host=os.getenv("WHISPER_HOST", "127.0.0.1"),
            port=_env_int("WHISPER_PORT", 9900),
            model_dir=Path(os.getenv("WHISPER_MODEL_DIR", "/models/large-v3-turbo")),
            model_name=os.getenv("WHISPER_MODEL_NAME", "large-v3-turbo"),
            model_sha256=os.getenv("WHISPER_MODEL_SHA256", DEFAULT_MODEL_SHA256).lower(),
            device=os.getenv("WHISPER_DEVICE", "auto"),
            compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "auto"),
            cpu_threads=_env_int("WHISPER_CPU_THREADS", 4),
            num_workers=_env_int("WHISPER_NUM_WORKERS", 1),
            max_concurrency=_env_int("WHISPER_MAX_CONCURRENCY", 1),
            max_pending=_env_int("WHISPER_MAX_PENDING", 4),
            queue_timeout_seconds=_env_float("WHISPER_QUEUE_TIMEOUT_SECONDS", 10.0),
            request_timeout_seconds=_env_float("WHISPER_REQUEST_TIMEOUT_SECONDS", 120.0),
            max_upload_bytes=_env_int("WHISPER_MAX_UPLOAD_BYTES", 50 << 20),
            min_audio_seconds=_env_float("WHISPER_MIN_AUDIO_SECONDS", 0.10),
            vad_filter=_env_bool("WHISPER_VAD_FILTER", True),
            no_speech_threshold=_env_float("WHISPER_NO_SPEECH_THRESHOLD", 0.60),
            beam_size=_env_int("WHISPER_BEAM_SIZE", 1),
            api_key=os.getenv("WHISPER_API_KEY", "").strip(),
        )

    def validate(self) -> None:
        if not 1 <= self.port <= 65535:
            raise ValueError("WHISPER_PORT must be between 1 and 65535")
        if self.max_concurrency < 1:
            raise ValueError("WHISPER_MAX_CONCURRENCY must be at least 1")
        if self.max_pending < 0:
            raise ValueError("WHISPER_MAX_PENDING cannot be negative")
        if self.queue_timeout_seconds <= 0 or self.request_timeout_seconds <= 0:
            raise ValueError("speech queue and request timeouts must be positive")
        if self.max_upload_bytes <= 0 or self.min_audio_seconds < 0:
            raise ValueError("audio size and duration limits must be non-negative")
        if not 0 <= self.no_speech_threshold <= 1:
            raise ValueError("WHISPER_NO_SPEECH_THRESHOLD must be between 0 and 1")
        if self.beam_size < 1:
            raise ValueError("WHISPER_BEAM_SIZE must be at least 1")


@dataclass(frozen=True)
class Runtime:
    device: str
    compute_type: str
    cuda_device_count: int


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    audio_seconds: float
    processing_ms: int


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return default if raw is None or raw.strip() == "" else int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return default if raw is None or raw.strip() == "" else float(raw)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def resolve_runtime(device: str, compute_type: str) -> Runtime:
    import ctranslate2

    requested = (device or "auto").strip().lower()
    cuda_count = int(ctranslate2.get_cuda_device_count())
    if requested in {"cuda", "gpu"}:
        if cuda_count < 1:
            raise RuntimeError(
                "WHISPER_DEVICE=cuda was requested but CTranslate2 sees no CUDA device"
            )
        resolved = "cuda"
    elif requested == "cpu":
        resolved = "cpu"
    elif requested == "auto":
        resolved = "cuda" if cuda_count > 0 else "cpu"
    else:
        raise ValueError("WHISPER_DEVICE must be auto, cuda, gpu, or cpu")

    compute = (compute_type or "auto").strip().lower()
    if compute == "auto":
        compute = "int8_float16" if resolved == "cuda" else "int8"
    elif resolved == "cpu" and "float16" in compute:
        compute = "int8"
    return Runtime(resolved, compute, cuda_count)


def validate_model(model_dir: Path, expected_sha256: str = "") -> str:
    if not model_dir.is_dir():
        raise FileNotFoundError(f"model directory does not exist: {model_dir}")
    required = ("config.json", "model.bin", "tokenizer.json", "vocabulary.json")
    missing = [name for name in required if not (model_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(f"model is incomplete; missing: {', '.join(missing)}")
    if (model_dir / "model.bin").stat().st_size < 400_000_000:
        raise ValueError("model.bin is unexpectedly small and may be incomplete")
    digest = hashlib.sha256()
    with (model_dir / "model.bin").open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 << 20), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    expected = expected_sha256.strip().lower()
    if expected and not hmac.compare_digest(actual, expected):
        raise ValueError(f"model.bin SHA-256 mismatch: expected {expected}, got {actual}")
    return actual


class FasterWhisperEngine:
    provider = "faster-whisper"

    def __init__(
        self,
        model: Any,
        *,
        model_name: str,
        model_sha256: str,
        runtime: Runtime,
        vad_filter: bool,
        no_speech_threshold: float,
        beam_size: int,
        min_audio_seconds: float,
    ) -> None:
        self.model = model
        self.model_name = model_name
        self.model_sha256 = model_sha256
        self.device = runtime.device
        self.compute_type = runtime.compute_type
        self.vad_filter = vad_filter
        self.no_speech_threshold = no_speech_threshold
        self.beam_size = beam_size
        self.min_audio_seconds = min_audio_seconds

    def transcribe(self, data: bytes, language: str, prompt: str) -> Transcript:
        from faster_whisper.audio import decode_audio

        try:
            audio = decode_audio(io.BytesIO(data), sampling_rate=SAMPLE_RATE)
        except Exception as exc:  # noqa: BLE001 - provider boundary normalizes decoder errors.
            raise InvalidAudioError("audio could not be decoded") from exc
        seconds = float(len(audio)) / SAMPLE_RATE
        if seconds <= 0:
            raise InvalidAudioError("audio contains no samples")
        if seconds < self.min_audio_seconds:
            raise InvalidAudioError(
                f"audio is too short ({seconds:.3f}s; minimum {self.min_audio_seconds:.3f}s)"
            )

        options: dict[str, Any] = {
            "beam_size": self.beam_size,
            "vad_filter": self.vad_filter,
            "condition_on_previous_text": False,
            "without_timestamps": True,
            "word_timestamps": False,
        }
        if language.strip():
            options["language"] = language.strip()
        if prompt.strip():
            options["initial_prompt"] = prompt.strip()

        started = time.monotonic()
        try:
            segments, info = self.model.transcribe(audio, **options)
            parts: list[str] = []
            for segment in segments:
                if float(getattr(segment, "no_speech_prob", 0.0)) > self.no_speech_threshold:
                    continue
                text = str(getattr(segment, "text", "")).strip()
                if text:
                    parts.append(text)
        except Exception as exc:  # noqa: BLE001 - normalized by the HTTP boundary.
            raise RuntimeError("faster-whisper inference failed") from exc
        processing_ms = int((time.monotonic() - started) * 1000)
        text = "".join(parts).strip()
        if not text:
            raise NoSpeechError("audio contains no detectable speech after VAD filtering")
        return Transcript(
            text=text,
            language=str(getattr(info, "language", language) or language),
            audio_seconds=seconds,
            processing_ms=processing_ms,
        )


def load_engine(config: Config) -> FasterWhisperEngine:
    from faster_whisper import WhisperModel

    runtime = resolve_runtime(config.device, config.compute_type)
    model_sha256 = validate_model(config.model_dir, config.model_sha256)
    model = WhisperModel(
        str(config.model_dir),
        device=runtime.device,
        compute_type=runtime.compute_type,
        cpu_threads=config.cpu_threads,
        num_workers=config.num_workers,
        local_files_only=True,
        download_root=str(config.model_dir.parent),
    )
    return FasterWhisperEngine(
        model,
        model_name=config.model_name,
        model_sha256=model_sha256,
        runtime=runtime,
        vad_filter=config.vad_filter,
        no_speech_threshold=config.no_speech_threshold,
        beam_size=config.beam_size,
        min_audio_seconds=config.min_audio_seconds,
    )


class Governor:
    def __init__(self, max_active: int, max_pending: int) -> None:
        self.max_active = max_active
        self.max_pending = max_pending
        self._active = 0
        self._pending = 0
        self._condition = threading.Condition()

    def acquire(self, timeout: float) -> float:
        deadline = time.monotonic() + timeout
        started = time.monotonic()
        with self._condition:
            if self._active < self.max_active:
                self._active += 1
                return 0.0
            if self._pending >= self.max_pending:
                raise CapacityQuotaReached("ASR queue is full; retry later")
            self._pending += 1
            try:
                while self._active >= self.max_active:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CapacityQuotaReached(
                            "timed out waiting for ASR capacity",
                            status=503,
                            code="CAPABILITY_UNAVAILABLE",
                        )
                    self._condition.wait(remaining)
                self._active += 1
            finally:
                self._pending -= 1
            return time.monotonic() - started

    def release(self) -> None:
        with self._condition:
            self._active = max(0, self._active - 1)
            self._condition.notify()

    def snapshot(self) -> tuple[int, int]:
        with self._condition:
            return self._active, self._pending


class Application:
    def __init__(self, config: Config, engine: Any, governor: Governor | None = None) -> None:
        self.config = config
        self.engine = engine
        self.governor = governor or Governor(config.max_concurrency, config.max_pending)

    def handle_transcription(
        self,
        body: bytes,
        content_type: str,
        authorization: str,
    ) -> tuple[int, dict[str, str], bytes]:
        if self.config.api_key and not hmac.compare_digest(
            authorization.strip(), "Bearer " + self.config.api_key
        ):
            raise APIError("UNAUTHORIZED", "invalid service credential", 401)
        fields, upload = parse_multipart(content_type, body)
        if not upload:
            raise APIError("INVALID_SPEECH_REQUEST", "multipart field 'file' is required", 400)
        if len(upload) > self.config.max_upload_bytes:
            raise APIError("INVALID_SPEECH_REQUEST", "audio exceeds the upload limit", 400)
        requested_model = fields.get("model", "").strip()
        if requested_model and requested_model not in {
            self.config.model_name,
            "whisper-1",
            "faster-whisper",
        }:
            raise APIError(
                "INVALID_SPEECH_REQUEST",
                f"model {requested_model!r} is not available; "
                f"loaded model is {self.config.model_name!r}",
                400,
            )

        queued_at = time.monotonic()
        queue_wait = self.governor.acquire(self.config.queue_timeout_seconds)
        try:
            transcript = self.engine.transcribe(
                upload,
                language=fields.get("language", ""),
                prompt=fields.get("prompt", ""),
            )
        except InvalidAudioError as exc:
            raise APIError("INVALID_SPEECH_REQUEST", str(exc), 400) from exc
        except NoSpeechError as exc:
            raise APIError("INVALID_SPEECH_REQUEST", str(exc), 422) from exc
        except Exception as exc:  # noqa: BLE001 - do not expose model internals.
            LOGGER.exception("ASR inference failed")
            raise APIError(
                "CAPABILITY_UNAVAILABLE", "ASR inference failed", 503, retryable=True
            ) from exc
        finally:
            self.governor.release()

        total_seconds = time.monotonic() - queued_at
        if total_seconds > self.config.request_timeout_seconds:
            raise APIError(
                "CAPABILITY_UNAVAILABLE", "ASR request exceeded its deadline", 504, retryable=True
            )
        response_format = fields.get("response_format", "json").strip().lower()
        if response_format not in {"json", "verbose_json", "text"}:
            raise APIError(
                "INVALID_SPEECH_REQUEST",
                "response_format must be json, verbose_json, or text",
                400,
            )
        if response_format == "text":
            return 200, {"Content-Type": "text/plain; charset=utf-8"}, transcript.text.encode()
        payload = {
            "task": "transcribe",
            "language": transcript.language,
            "duration": round(transcript.audio_seconds, 3),
            "text": transcript.text,
            "segments": [],
            "model": self.config.model_name,
            "provider": self.engine.provider,
            "device": self.engine.device,
            "compute_type": self.engine.compute_type,
            "model_sha256": self.engine.model_sha256,
            "processing_ms": transcript.processing_ms,
            "queue_ms": int(queue_wait * 1000),
        }
        return (
            200,
            {"Content-Type": "application/json; charset=utf-8"},
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        )

    def health_payload(self) -> dict[str, Any]:
        active, pending = self.governor.snapshot()
        return {
            "status": "ok",
            "ready": True,
            "provider": self.engine.provider,
            "model": self.config.model_name,
            "model_sha256": self.engine.model_sha256,
            "device": self.engine.device,
            "compute_type": self.engine.compute_type,
            "vad_filter": self.config.vad_filter,
            "max_concurrency": self.config.max_concurrency,
            "max_pending": self.config.max_pending,
            "active": active,
            "pending": pending,
        }


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], bytes]:
    if not content_type.lower().startswith("multipart/form-data"):
        raise APIError("INVALID_SPEECH_REQUEST", "Content-Type must be multipart/form-data", 415)
    envelope = (
        b"Content-Type: "
        + content_type.encode("latin-1", errors="replace")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + body
    )
    try:
        message = BytesParser(policy=policy.default).parsebytes(envelope)
    except Exception as exc:  # noqa: BLE001
        raise APIError("INVALID_SPEECH_REQUEST", "malformed multipart request", 400) from exc
    if not message.is_multipart():
        raise APIError("INVALID_SPEECH_REQUEST", "malformed multipart request", 400)
    fields: dict[str, str] = {}
    upload = b""
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        if name == "file":
            if not upload:
                upload = payload
            continue
        fields[str(name)] = payload.decode("utf-8", errors="replace")
    return fields, upload


class SpeechHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], app: Application) -> None:
        self.app = app
        super().__init__(address, SpeechHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            LOGGER.debug("client disconnected: %s", client_address)
            return
        super().handle_error(request, client_address)


class SpeechHandler(BaseHTTPRequestHandler):
    server: SpeechHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        LOGGER.debug("http: " + fmt, *args)

    def _write(
        self, status: int, headers: dict[str, str] | None = None, body: bytes = b""
    ) -> None:
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._write(status, {"Content-Type": "application/json; charset=utf-8"}, body)

    def _error(self, err: APIError) -> None:
        self._json(
            err.status,
            {
                "error": {
                    "code": err.code,
                    "message": err.message,
                    "retryable": err.retryable,
                    "trace_id": self.headers.get("x-trace-id", ""),
                }
            },
        )

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/healthz":
            return self._json(200, self.server.app.health_payload())
        if path == "/readyz":
            return self._json(200, self.server.app.health_payload())
        self._json(404, {"error": {"code": "NOT_FOUND", "message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path != "/v1/audio/transcriptions":
            return self._json(404, {"error": {"code": "NOT_FOUND", "message": "not found"}})
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            return self._json(
                411,
                {
                    "error": {
                        "code": "INVALID_SPEECH_REQUEST",
                        "message": "Content-Length is required",
                    }
                },
            )
        if length > self.server.app.config.max_upload_bytes + (1 << 20):
            return self._json(
                413,
                {
                    "error": {
                        "code": "INVALID_SPEECH_REQUEST",
                        "message": "request body is too large",
                    }
                },
            )
        body = self.rfile.read(length)
        try:
            status, headers, response = self.server.app.handle_transcription(
                body,
                self.headers.get("Content-Type", ""),
                self.headers.get("Authorization", ""),
            )
            self._write(status, headers, response)
        except APIError as exc:
            self._error(exc)
        except Exception:  # noqa: BLE001
            LOGGER.exception("unhandled transcription request failure")
            self._error(
                APIError("CAPABILITY_UNAVAILABLE", "ASR service failed", 503, retryable=True)
            )


def serve(config: Config, engine: Any) -> None:
    app = Application(config, engine)
    server = SpeechHTTPServer((config.host, config.port), app)
    LOGGER.info(
        "faster-whisper ready on %s:%d model=%s device=%s compute_type=%s",
        config.host,
        config.port,
        config.model_name,
        engine.device,
        engine.compute_type,
    )

    def stop(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("shutting down faster-whisper service")
    finally:
        server.server_close()


def main() -> int:
    logging.basicConfig(
        level=getattr(logging, os.getenv("WHISPER_LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    )
    config = Config.from_env()
    config.validate()
    try:
        engine = load_engine(config)
    except Exception:  # noqa: BLE001 - startup must report a complete preflight failure.
        LOGGER.exception("faster-whisper startup preflight failed")
        return 1
    serve(config, engine)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
