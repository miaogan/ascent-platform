from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.request
from email.generator import BytesGenerator
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.policy import default
from http.client import HTTPConnection
from pathlib import Path

import pytest

from app.server import (
    APIError,
    Application,
    Config,
    Governor,
    InvalidAudioError,
    NoSpeechError,
    SpeechHTTPServer,
    Transcript,
    parse_multipart,
)


class FakeEngine:
    provider = "faster-whisper-test"
    device = "cpu"
    compute_type = "int8"
    model_sha256 = "a" * 64

    def __init__(self, error: Exception | None = None, delay: float = 0.0) -> None:
        self.error = error
        self.delay = delay
        self.calls: list[tuple[str, str]] = []

    def transcribe(self, _data: bytes, language: str, prompt: str) -> Transcript:
        self.calls.append((language, prompt))
        if self.error:
            raise self.error
        time.sleep(self.delay)
        return Transcript("本地语音测试", "zh", 2.5, 42)


def multipart(fields: dict[str, str], data: bytes = b"RIFF-test") -> tuple[bytes, str]:
    message = MIMEMultipart("form-data")
    for name, value in fields.items():
        part = MIMEApplication(value.encode(), _encoder=lambda value: value)
        part.add_header("Content-Disposition", "form-data", name=name)
        message.attach(part)
    upload = MIMEApplication(data, _encoder=lambda value: value)
    upload.add_header("Content-Disposition", "form-data", name="file", filename="voice.wav")
    message.attach(upload)
    output = io.BytesIO()
    BytesGenerator(output, policy=default).flatten(message)
    return output.getvalue(), message.get("Content-Type", "")


def config(max_pending: int = 2, max_concurrency: int = 1) -> Config:
    return Config(
        model_dir=Path("/model"),
        max_concurrency=max_concurrency,
        max_pending=max_pending,
    )


def test_multipart_parser_keeps_binary_payload() -> None:
    body, content_type = multipart({"model": "large-v3-turbo", "language": "zh"})
    fields, upload = parse_multipart(content_type, body)
    assert fields["language"] == "zh"
    assert upload == b"RIFF-test"


def test_transcription_response_contains_real_model_metadata() -> None:
    engine = FakeEngine()
    app = Application(config(), engine)
    body, content_type = multipart(
        {
            "model": "large-v3-turbo",
            "language": "zh",
            "response_format": "verbose_json",
        }
    )
    status, headers, raw = app.handle_transcription(body, content_type, "")
    payload = json.loads(raw)
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    assert payload["text"] == "本地语音测试"
    assert payload["language"] == "zh"
    assert payload["duration"] == 2.5
    assert payload["device"] == "cpu"
    assert payload["processing_ms"] == 42
    assert engine.calls == [("zh", "")]


@pytest.mark.parametrize(
    ("engine_error", "status", "code"),
    [
        (InvalidAudioError("invalid audio"), 400, "INVALID_SPEECH_REQUEST"),
        (NoSpeechError("no speech"), 422, "INVALID_SPEECH_REQUEST"),
        (RuntimeError("model failed"), 503, "CAPABILITY_UNAVAILABLE"),
    ],
)
def test_errors_are_structured(engine_error: Exception, status: int, code: str) -> None:
    app = Application(config(), FakeEngine(engine_error), Governor(1, 1))
    body, content_type = multipart({"language": "zh"})
    with pytest.raises(APIError) as caught:
        app.handle_transcription(body, content_type, "")
    assert caught.value.status == status
    assert caught.value.code == code


def test_empty_upload_is_rejected() -> None:
    app = Application(config(), FakeEngine())
    body, content_type = multipart({}, data=b"")
    with pytest.raises(APIError) as caught:
        app.handle_transcription(body, content_type, "")
    assert caught.value.status == 400


def test_bearer_key_is_required_when_configured() -> None:
    app = Application(Config(model_dir=Path("/model"), api_key="local-key"), FakeEngine())
    body, content_type = multipart({})
    with pytest.raises(APIError) as caught:
        app.handle_transcription(body, content_type, "Bearer wrong")
    assert caught.value.status == 401


def test_inference_that_exceeds_request_budget_fails_explicitly() -> None:
    app = Application(
        Config(model_dir=Path("/model"), request_timeout_seconds=0.001),
        FakeEngine(delay=0.05),
    )
    body, content_type = multipart({})
    with pytest.raises(APIError) as caught:
        app.handle_transcription(body, content_type, "")
    assert caught.value.status == 504
    assert caught.value.code == "CAPABILITY_UNAVAILABLE"


def test_governor_bounds_pending_waiters() -> None:
    governor = Governor(1, 0)
    governor.acquire(1)
    with pytest.raises(APIError) as caught:
        governor.acquire(0.1)
    assert caught.value.code == "SPEECH_CAPACITY_EXCEEDED"
    governor.release()


def test_http_endpoint_and_health() -> None:
    server = SpeechHTTPServer(("127.0.0.1", 0), Application(config(), FakeEngine()))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/readyz") as response:
            health = json.loads(response.read())
        assert health["ready"] is True
        assert health["model"] == "large-v3-turbo"

        body, content_type = multipart({"language": "zh", "response_format": "verbose_json"})
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/audio/transcriptions",
            data=body,
            headers={"Content-Type": content_type},
            method="POST",
        )
        with urllib.request.urlopen(request) as response:
            payload = json.loads(response.read())
        assert payload["text"] == "本地语音测试"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_http_endpoint_returns_json_error() -> None:
    server = SpeechHTTPServer(
        ("127.0.0.1", 0), Application(config(), FakeEngine(NoSpeechError("silence")))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        body, content_type = multipart({})
        connection = HTTPConnection("127.0.0.1", port)
        connection.request(
            "POST",
            "/v1/audio/transcriptions",
            body,
            {"Content-Type": content_type},
        )
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 422
        assert payload["error"]["code"] == "INVALID_SPEECH_REQUEST"
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
