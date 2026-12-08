#!/usr/bin/env python3
"""Verify the real NexusFlow speech, asset, workflow, and error boundaries."""

from __future__ import annotations

import argparse
import json
import math
import os
import wave
from io import BytesIO
from pathlib import Path

import httpx


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.lstrip().startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def wav_metrics(data: bytes) -> dict[str, float | int]:
    if not data.startswith(b"RIFF") or data[8:12] != b"WAVE":
        raise AssertionError("speech output is not a WAV file")
    with wave.open(BytesIO(data), "rb") as audio:
        frames = audio.readframes(audio.getnframes())
        width = audio.getsampwidth()
        if width != 2:
            raise AssertionError(f"expected 16-bit PCM, got {width * 8}-bit")
        samples = memoryview(frames).cast("h")
        rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768
        return {
            "channels": audio.getnchannels(),
            "sample_rate": audio.getframerate(),
            "seconds": round(audio.getnframes() / audio.getframerate(), 3),
            "rms": round(rms, 6),
            "peak": max(abs(sample) for sample in samples),
        }


def error_code(response: httpx.Response) -> str:
    try:
        return str((response.json().get("error") or {}).get("code") or "")
    except (ValueError, AttributeError):
        return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:18080")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--tenant-id", default="code_learning")
    parser.add_argument(
        "--env-file",
        default="nexus-flow/deploy/.env",
        help="read SEED_ADMIN_PASSWORD from this ignored local env file",
    )
    parser.add_argument("--text", default="灯还亮着，我会把每一条来源记清楚。")
    parser.add_argument("--voice", default="zf_001")
    parser.add_argument("--keep-assets", action="store_true")
    args = parser.parse_args()

    env = read_env(Path(args.env_file))
    password = os.environ.get("NEXUSFLOW_ADMIN_PASSWORD") or env.get(
        "SEED_ADMIN_PASSWORD", ""
    )
    if not password:
        parser.error("set NEXUSFLOW_ADMIN_PASSWORD or provide a local --env-file")

    created_assets: list[str] = []
    checks: list[dict[str, object]] = []
    client = httpx.Client(base_url=args.base_url.rstrip("/"), timeout=60)
    headers: dict[str, str] = {}
    try:
        health = client.get("/health")
        checks.append({"name": "edge.health", "ok": health.status_code == 200})
        health.raise_for_status()

        login = client.post(
            "/v1/auth/login",
            json={
                "tenant_id": args.tenant_id,
                "username": args.username,
                "password": password,
            },
        )
        checks.append({"name": "identity.login", "ok": login.status_code == 200})
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        synthesis = client.post(
            "/v1/audio/speech",
            headers=headers,
            json={
                "text": args.text,
                "voice": args.voice,
                "format": "wav",
                "speed": 0.94,
                "priority": "high",
            },
        )
        checks.append({"name": "speech.tts", "ok": synthesis.status_code == 200})
        synthesis.raise_for_status()
        direct = synthesis.json()
        direct_id = str(direct.get("asset_id") or "")
        if not direct_id:
            raise AssertionError("TTS response did not include asset_id")
        created_assets.append(direct_id)
        audio = client.get(f"/v1/assets/{direct_id}", headers=headers)
        checks.append(
            {
                "name": "speech.asset_download",
                "ok": audio.status_code == 200
                and audio.headers.get("content-type", "").startswith("audio/"),
            }
        )
        audio.raise_for_status()
        metrics = wav_metrics(audio.content)
        if int(metrics["rms"] * 32768) <= 0:
            raise AssertionError("generated audio is silent")

        workflow_text = "来源已核对，灯还亮着。"
        workflow = client.post(
            "/v1/workflows/run",
            headers=headers,
            json={
                "dag": {
                    "name": "eris15-tts-asset",
                    "nodes": [{
                        "id": "speak",
                        "type": "tts",
                        "config": {
                            "text": workflow_text,
                            "voice": args.voice,
                            "format": "wav",
                            "priority": "normal",
                        },
                    }],
                    "edges": [],
                }
            },
        )
        checks.append(
            {
                "name": "workflow.tts",
                "ok": workflow.status_code == 200
                and workflow.json().get("status") == "COMPLETED",
            }
        )
        workflow.raise_for_status()
        workflow_body = workflow.json()
        workflow_id = str(workflow_body.get("output", {}).get("speak.asset_id") or "")
        if not workflow_id:
            raise AssertionError("workflow response did not include speak.asset_id")
        if workflow_id == direct_id:
            raise AssertionError("workflow reused the direct TTS asset instead of creating one")
        created_assets.append(workflow_id)
        dumped = json.dumps(workflow_body)
        if "base64" in dumped:
            raise AssertionError("workflow output contains base64 audio")
        workflow_audio = client.get(f"/v1/assets/{workflow_id}", headers=headers)
        checks.append(
            {
                "name": "workflow.asset_download",
                "ok": workflow_audio.status_code == 200
                and workflow_audio.content.startswith(b"RIFF"),
            }
        )
        workflow_audio.raise_for_status()
        workflow_metrics = wav_metrics(workflow_audio.content)

        asr = client.post(
            "/v1/audio/transcriptions",
            headers=headers,
            json={"asset_id": workflow_id, "language": "zh", "priority": "normal"},
        )
        if asr.status_code == 200:
            asr_summary: dict[str, object] = {
                "status": 200,
                "text": str(asr.json().get("text") or ""),
                "asset_id": str(asr.json().get("asset_id") or ""),
            }
            asr_ok = bool(asr_summary["text"])
        else:
            asr_summary = {"status": asr.status_code, "code": error_code(asr)}
            asr_ok = asr.status_code == 503 and error_code(asr) == "CAPABILITY_UNAVAILABLE"
        checks.append({"name": "speech.asr_asset_boundary", "ok": asr_ok})

        invalid = client.post(
            "/v1/audio/speech",
            headers=headers,
            json={"text": "", "voice": args.voice, "format": "wav"},
        )
        checks.append(
            {
                "name": "speech.invalid_request",
                "ok": invalid.status_code == 400
                and error_code(invalid) == "INVALID_SPEECH_REQUEST",
            }
        )

        result = {
            "ok": all(bool(item["ok"]) for item in checks),
            "checks": checks,
            "tts": {
                "asset_id": direct_id,
                "content_type": direct.get("content_type"),
                "size_bytes": direct.get("size_bytes"),
                "model": direct.get("model"),
                "voice": direct.get("voice"),
                "provider": direct.get("provider"),
                "latency_ms": direct.get("latency_ms"),
                **metrics,
            },
            "workflow": {
                "run_id": workflow_body.get("run_id"),
                "status": workflow_body.get("status"),
                "asset_id": workflow_id,
                **workflow_metrics,
            },
            "asr": asr_summary,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    finally:
        if not args.keep_assets and headers:
            for asset_id in created_assets:
                try:
                    client.delete(f"/v1/assets/{asset_id}", headers=headers)
                except httpx.HTTPError:
                    pass
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
