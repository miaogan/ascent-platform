#!/usr/bin/env python3
"""Real VoxCPM2 -> digital-human API -> DriveHub -> WS -> avatar media proof."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import wave
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import numpy as np
import requests
import websockets

from libs import nexusflow_auth


def _json_response(response: requests.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        body = {"body": response.text[:4000]}
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {body}")
    return body


def _ws_url(http_url: str) -> str:
    parsed = urlparse(http_url.rstrip("/") + "/ws/drive")
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urlunparse(parsed._replace(scheme=scheme))


def _wav_stats(path: Path) -> dict[str, Any]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        sample_rate = handle.getframerate()
        frame_count = handle.getnframes()
        raw = handle.readframes(frame_count)
    if width != 2:
        raise RuntimeError(f"expected PCM16 WAV, got {width * 8}-bit")
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "duration_ms": round(frame_count / sample_rate * 1000),
        "peak": round(float(np.max(np.abs(pcm))), 6),
        "rms": round(float(np.sqrt(np.mean(np.square(pcm)))), 6),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _audit_events(
    provider: nexusflow_auth.NexusFlowTokenProvider,
    gateway: str,
    profile_id: str,
) -> list[dict[str, Any]]:
    payload = provider.request_json(
        "GET",
        gateway
        + "/v1/voices/audit?profile_id="
        + requests.utils.quote(profile_id, safe="")
        + "&limit=100",
        timeout=30,
    )
    return list(payload.get("events") or [])


def _auth_provider(args: argparse.Namespace) -> nexusflow_auth.NexusFlowTokenProvider:
    provider = nexusflow_auth.NexusFlowTokenProvider(
        nexusflow_auth.ProviderConfig(
            base_url=args.gateway.rstrip("/"),
            auth_mode=args.auth_mode,
            api_key_ref=args.api_key_ref,
            username_ref=args.username_ref,
            password_ref=args.password_ref,
            tenant_id=args.tenant,
            local_secret_file=args.local_secret_file,
            timeout=30.0,
        )
    )
    configured, reason = provider.configured()
    if not configured:
        raise RuntimeError(reason)
    return provider


def _capture_preview(
    digital_human: str,
    media_id: str,
    output: Path,
) -> dict[str, Any]:
    edge_candidates: list[str] = [
        os.environ.get("EDGE_PATH", ""),
        shutil.which("msedge") or "",
        shutil.which("microsoft-edge") or "",
    ]
    for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        root = os.environ.get(env_name, "").strip()
        if root:
            edge_candidates.append(
                str(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
            )
    edge = next(
        (item for item in edge_candidates if item and Path(item).is_file()), ""
    )
    if not edge:
        return {
            "status": "blocked",
            "error_code": "BROWSER_UNAVAILABLE",
            "detail": "Microsoft Edge executable was not found",
        }
    with tempfile.TemporaryDirectory(prefix="avatar-preview-profile-") as profile:
        command = [
            edge,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--window-size=1200,900",
            f"--user-data-dir={profile}",
            "--virtual-time-budget=2500",
            f"--screenshot={output}",
            digital_human.rstrip("/") + f"/avatar/media/{media_id}/preview?at_ms=1200",
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
            check=False,
        )
    if completed.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
        return {
            "status": "blocked",
            "error_code": "BROWSER_SCREENSHOT_FAILED",
            "returncode": completed.returncode,
            "stderr_tail": completed.stderr[-1000:],
        }
    return {
        "status": "ok",
        "file": output.name,
        "bytes": output.stat().st_size,
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
    }


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    gateway = args.gateway.rstrip("/")
    digital_human = args.digital_human.rstrip("/")
    session = requests.Session()
    provider = _auth_provider(args)

    baseline_audit = await asyncio.to_thread(
        _audit_events, provider, gateway, args.profile
    )

    started: dict[str, Any] | None = None
    say: dict[str, Any] | None = None
    ws_tts_frames: list[dict[str, Any]] = []
    other_request_ids: set[str] = set()
    post_result: dict[str, Any] = {}

    async with websockets.connect(
        _ws_url(digital_human), max_size=8 * 1024 * 1024
    ) as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        if hello.get("type") != "hello":
            raise RuntimeError(f"unexpected WS greeting: {hello}")

        def post_media() -> requests.Response:
            return session.post(
                digital_human + "/avatar/media",
                json={
                    "text": args.text,
                    "expr": args.expr,
                    "persona_id": args.persona,
                    "account_id": args.account,
                    "project_id": args.project,
                    "voice_profile_id": args.profile,
                    "voice_model_version_id": args.model_version,
                    "reference_asset_id": args.reference,
                },
                timeout=args.request_timeout,
            )

        post_task = asyncio.create_task(asyncio.to_thread(post_media))
        deadline = time.monotonic() + args.request_timeout
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
            except TimeoutError:
                raw = ""
            if raw:
                message = json.loads(raw)
                if message.get("type") == "started" and message.get("request_id"):
                    started = message
                elif message.get("type") == "say":
                    say = {
                        key: value
                        for key, value in message.items()
                        if key != "audio_b64"
                    }
                elif message.get("type") == "drive":
                    rid = str(message.get("request_id") or "")
                    if rid and started and rid != started.get("request_id"):
                        other_request_ids.add(rid)
                    if (
                        started
                        and message.get("source") == "tts"
                        and rid == started.get("request_id")
                        and len(ws_tts_frames) < 2000
                    ):
                        ws_tts_frames.append(message)
            if post_task.done() and started and ws_tts_frames:
                duration = int(started.get("duration_ms") or 0)
                span = int(ws_tts_frames[-1]["ts_ms"]) - int(
                    ws_tts_frames[0]["ts_ms"]
                )
                if duration and span >= max(0, duration - 80):
                    break
        if not post_task.done():
            post_task.cancel()
            raise RuntimeError("digital-human media request timed out")
        post_result = _json_response(post_task.result())

    media_id = str(post_result["media_id"])
    media = _json_response(
        session.get(digital_human + f"/avatar/media/{media_id}", timeout=30)
    )
    persisted = _json_response(
        session.get(digital_human + f"/avatar/media/{media_id}/frames", timeout=30)
    )
    audio_response = session.get(
        digital_human + f"/avatar/media/{media_id}/audio", timeout=30
    )
    audio_response.raise_for_status()
    audio_path = output_dir / "avatar-media.wav"
    audio_path.write_bytes(audio_response.content)
    audio_stats = _wav_stats(audio_path)

    frames = list(persisted.get("frames") or [])
    summary = dict(persisted.get("frame_summary") or {})
    tts_offsets = [
        int(item["ts_ms"]) for item in ws_tts_frames if item.get("source") == "tts"
    ]
    tts_nonzero = [
        item
        for item in ws_tts_frames
        if float(item.get("mouth") or 0.0) > 0.0
        or max(
            (float(value) for value in (item.get("visemes") or {}).values()),
            default=0.0,
        )
        > 0.0
    ]
    if len(tts_offsets) > 1:
        deltas = np.diff(tts_offsets)
        median_interval_ms = float(np.median(deltas))
        max_interval_ms = int(np.max(deltas))
        ws_span_ms = tts_offsets[-1] - tts_offsets[0]
        ws_rate_hz = round(len(tts_offsets) / (ws_span_ms / 1000.0), 3)
    else:
        median_interval_ms = 0.0
        max_interval_ms = 0
        ws_span_ms = 0
        ws_rate_hz = 0.0
    ws_summary = {
        "frame_count": len(ws_tts_frames),
        "non_zero_frames": len(tts_nonzero),
        "first_ts_ms": tts_offsets[0] if tts_offsets else 0,
        "last_ts_ms": tts_offsets[-1] if tts_offsets else 0,
        "span_ms": ws_span_ms,
        "median_interval_ms": median_interval_ms,
        "max_interval_ms": max_interval_ms,
        "rate_hz": ws_rate_hz,
        "request_ids": sorted(
            {str(item.get("request_id") or "") for item in ws_tts_frames}
        ),
        "late_foreign_request_ids": sorted(other_request_ids),
    }
    capture_path = output_dir / "avatar-frames-capture.json"
    capture_path.write_text(
        json.dumps(ws_summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    summary_path = output_dir / "avatar-frames-summary.json"
    summary_path.write_text(
        json.dumps(
            {
                "persisted": summary,
                "websocket": ws_summary,
                "sample_frames": frames[:5] + frames[-5:],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    record_path = output_dir / "avatar-media-record.json"
    record_path.write_text(
        json.dumps(media, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    screenshot = _capture_preview(digital_human, media_id, output_dir / "avatar-preview.png")
    after_audit = await asyncio.to_thread(
        _audit_events, provider, gateway, args.profile
    )
    def event_key(event: dict[str, Any]) -> str:
        return json.dumps(event, ensure_ascii=False, sort_keys=True)

    remaining = Counter(event_key(item) for item in baseline_audit)
    new_inference = []
    for event in after_audit:
        key = event_key(event)
        if remaining[key] > 0:
            remaining[key] -= 1
            continue
        if (
            event.get("action") == "voice.tts.inference"
            and event.get("decision") == "allow"
        ):
            new_inference.append(event)

    checks = {
        "media_ready": media.get("status") == "ready",
        "stable_profile": media.get("voice_profile_id") == args.profile,
        "stable_version": media.get("voice_model_version_id") == args.model_version,
        "stable_reference": media.get("reference_asset_id") == args.reference,
        "nexus_output_asset": bool(media.get("source_asset_ids")),
        "audio_non_silent": audio_stats["peak"] > 0.001 and audio_stats["rms"] > 0.0001,
        "audio_sample_rate": audio_stats["sample_rate"] == 48000,
        "audio_matches_record": (
            abs(audio_stats["duration_ms"] - int(media.get("duration_ms") or 0)) <= 2
            and audio_stats["sha256"] == media.get("audio_sha256")
        ),
        "persisted_frames_non_zero": int(summary.get("non_zero_frames") or 0) > 0,
        "persisted_frames_aligned": (
            abs(int(summary.get("duration_ms") or 0) - audio_stats["duration_ms"]) <= 2
        ),
        "all_frames_request_scoped": bool(frames)
        and all(item.get("request_id") == media_id for item in frames),
        "ws_started_received": bool(started and started.get("request_id") == media_id),
        "ws_say_received": bool(say and say.get("media_id") == media_id),
        "ws_tts_frames_non_zero": len(tts_nonzero) > 0,
        "ws_frames_request_scoped": bool(ws_summary["request_ids"])
        and ws_summary["request_ids"] == [media_id],
        "ws_no_late_foreign_frames": not other_request_ids,
        "ws_rate_reasonable": 40.0 <= ws_rate_hz <= 60.0,
        "ws_aligned_to_audio": (
            abs(ws_span_ms - int(media.get("duration_ms") or 0)) <= 120
        ),
        "audit_inference_allow": bool(new_inference),
        "screenshot_parseable": screenshot["status"] == "ok",
    }
    failures = [
        {"error_code": "CHECK_FAILED", "check": name}
        for name, passed in checks.items()
        if not passed
    ]
    if screenshot["status"] != "ok":
        failures.append(
            {
                "error_code": screenshot.get("error_code", "SCREENSHOT_FAILED"),
                "check": "screenshot_parseable",
                "detail": screenshot.get("detail", ""),
            }
        )
    result = {
        "status": "ok" if not failures else "blocked",
        "real_model": True,
        "auth_mode": provider.config.auth_mode,
        "transport": "digital-human API -> DriveHub -> /ws/drive -> avatar/media",
        "voice_profile_id": args.profile,
        "voice_model_version_id": args.model_version,
        "reference_asset_id": args.reference,
        "media_id": media_id,
        "nexusflow_output_asset_ids": media.get("source_asset_ids") or [],
        "audio": {**audio_stats, "file": audio_path.name},
        "frames": {
            "persisted": summary,
            "websocket": ws_summary,
            "summary_file": summary_path.name,
        },
        "audit": {
            "baseline_events": len(baseline_audit),
            "after_events": len(after_audit),
            "new_inference_allow_events": len(new_inference),
        },
        "screenshot": screenshot,
        "checks": checks,
        "failures": failures,
        "limitations": [
            (
                "The screenshot renders persisted real audio and frames in the "
                "server-side avatar preview; it is not a Wav2Lip video export."
            ),
            (
                "VoxCPM2 availability still depends on the external shared speech "
                "service and its GPU worker."
            ),
        ],
    }
    (output_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False))
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gateway", default="http://127.0.0.1:18080")
    parser.add_argument("--digital-human", default="http://127.0.0.1:8766")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--tenant", default="default")
    parser.add_argument("--auth-mode", default="auto")
    parser.add_argument("--api-key-ref", default="env:LDT_NEXUSFLOW_API_KEY")
    parser.add_argument("--username-ref", default="env:LDT_NEXUSFLOW_USERNAME")
    parser.add_argument("--password-ref", default="env:LDT_NEXUSFLOW_PASSWORD")
    parser.add_argument(
        "--local-secret-file",
        default="configs/secrets/nexusflow.local.env",
    )
    parser.add_argument("--profile", required=True)
    parser.add_argument("--model-version", required=True)
    parser.add_argument("--reference", required=True)
    parser.add_argument("--persona", default="persona-e2e")
    parser.add_argument("--account", default="account-e2e")
    parser.add_argument("--project", default="project-e2e")
    parser.add_argument("--expr", default="positive")
    parser.add_argument("--text", default="数字人共享语音媒体验证已经完成。")
    parser.add_argument("--request-timeout", type=int, default=300)
    args = parser.parse_args()
    result = asyncio.run(_run(args))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
