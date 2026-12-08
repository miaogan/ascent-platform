#!/usr/bin/env python3
"""Direct real Kokoro TTS -> faster-whisper ASR verification."""

from __future__ import annotations

import argparse
import array
import hashlib
import io
import json
import sys
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path
from typing import Any


def request_json(
    url: str, payload: dict[str, Any], token: str, timeout: float
) -> tuple[bytes, dict[str, str]]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(), dict(response.headers.items())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{url} returned HTTP {exc.code}: {detail}") from exc


def transcribe(
    url: str,
    wav: bytes,
    *,
    model: str,
    language: str,
    token: str,
    timeout: float,
) -> dict[str, Any]:
    boundary = "----nexusflow-" + uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in (
        ("model", model),
        ("language", language),
        ("response_format", "verbose_json"),
    ):
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode()
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="tts.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode()
    )
    parts.append(wav)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(parts)
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{url} returned HTTP {exc.code}: {detail}") from exc


def wav_metrics(data: bytes) -> dict[str, Any]:
    with wave.open(io.BytesIO(data), "rb") as audio:
        frames = audio.readframes(audio.getnframes())
        duration = audio.getnframes() / float(audio.getframerate())
        sample_width = audio.getsampwidth()
        channels = audio.getnchannels()
    peak = 0
    if sample_width == 2:
        samples = array.array("h")
        samples.frombytes(frames)
        peak = max((abs(value) for value in samples), default=0)
    return {
        "duration_seconds": round(duration, 3),
        "channels": channels,
        "sample_width_bytes": sample_width,
        "peak_abs": peak,
        "non_silent": peak > 0 or sample_width != 2,
    }


def normalize(text: str) -> str:
    # Whisper may choose Traditional Chinese for a Simplified input. This is a
    # small semantic-check fold for the words used by the closure test; it is
    # not a general-purpose script converter.
    folded = "".join(
        {
            "歡": "欢",
            "語": "语",
            "識": "识",
            "統": "统",
            "氣": "气",
            "別": "别",
            "聲": "声",
            "這": "这",
            "開": "开",
            "關": "关",
            "嗎": "吗",
            "裡": "里",
            "轉": "转",
        }.get(char, char)
        for char in text
    )
    return "".join(char for char in folded if char.isalnum())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tts-url", default="http://127.0.0.1:9881/v1")
    parser.add_argument("--asr-url", default="http://127.0.0.1:9900/v1")
    parser.add_argument("--text", default="欢迎使用本地语音识别系统。今天天气很好。")
    parser.add_argument("--voice", default="zf_001")
    parser.add_argument("--language", default="zh")
    parser.add_argument("--tts-model", default="kokoro")
    parser.add_argument("--asr-model", default="large-v3-turbo")
    parser.add_argument("--tts-token", default="")
    parser.add_argument("--asr-token", default="")
    parser.add_argument("--expect-tts-device")
    parser.add_argument("--expect-asr-device")
    parser.add_argument("--expect", action="append", default=[])
    parser.add_argument("--write-wav", type=Path)
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args(argv)

    tts_endpoint = args.tts_url.rstrip("/") + "/audio/speech"
    asr_endpoint = args.asr_url.rstrip("/") + "/audio/transcriptions"
    audio, tts_headers = request_json(
        tts_endpoint,
        {
            "model": args.tts_model,
            "input": args.text,
            "voice": args.voice,
            "response_format": "wav",
            "speed": 1.0,
        },
        args.tts_token,
        args.timeout,
    )
    if not audio:
        raise RuntimeError("TTS returned empty audio")
    tts_device = next(
        (value for key, value in tts_headers.items() if key.lower() == "x-speech-device"), ""
    ).strip()
    if args.expect_tts_device and tts_device != args.expect_tts_device:
        raise RuntimeError(
            f"TTS device is {tts_device!r}; expected {args.expect_tts_device!r}"
        )
    metrics = wav_metrics(audio)
    if not metrics["non_silent"]:
        raise RuntimeError("TTS returned silent WAV audio")
    if args.write_wav:
        args.write_wav.parent.mkdir(parents=True, exist_ok=True)
        args.write_wav.write_bytes(audio)

    result = transcribe(
        asr_endpoint,
        audio,
        model=args.asr_model,
        language=args.language,
        token=args.asr_token,
        timeout=args.timeout,
    )
    transcript = str(result.get("text") or "").strip()
    if not transcript:
        raise RuntimeError("ASR returned an empty transcript")
    asr_device = str(result.get("device") or "").strip()
    if args.expect_asr_device and asr_device != args.expect_asr_device:
        raise RuntimeError(
            f"ASR device is {asr_device!r}; expected {args.expect_asr_device!r}"
        )
    expected = args.expect or ["天气", "语音"]
    normalized = normalize(transcript)
    missing = [word for word in expected if normalize(word) not in normalized]
    evidence = {
        "ok": not missing,
        "input_text": args.text,
        "wav_size_bytes": len(audio),
        "wav_sha256": hashlib.sha256(audio).hexdigest(),
        **metrics,
        "tts_device": tts_device,
        "asr_text": transcript,
        "asr_language": result.get("language"),
        "asr_model": result.get("model"),
        "asr_device": asr_device,
        "asr_compute_type": result.get("compute_type"),
        "asr_processing_ms": result.get("processing_ms"),
        "asr_queue_ms": result.get("queue_ms"),
        "expected_keywords": expected,
        "missing_keywords": missing,
    }
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if not missing else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - CLI must emit one concise failure.
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
