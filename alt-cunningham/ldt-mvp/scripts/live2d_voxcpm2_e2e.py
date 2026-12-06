#!/usr/bin/env python3
"""Drive the product Live2D page with one real persisted VoxCPM2 media request."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image, ImageChops, ImageStat
from playwright.sync_api import Page, sync_playwright

_WEBSOCKET_CAPTURE = """
const NativeWebSocket = window.WebSocket;
window.__live2dDriveFrames = [];
window.WebSocket = class extends NativeWebSocket {
  constructor(...args) {
    super(...args);
    this.addEventListener('message', event => {
      try {
        const payload = JSON.parse(event.data);
        if (payload.type === 'drive' && window.__live2dDriveFrames.length < 5000) {
          window.__live2dDriveFrames.push(payload);
        }
      } catch (_error) {
        // Non-JSON messages are not part of the drive contract.
      }
    });
  }
};
"""


def _edge_path() -> str:
    candidates = [
        os.environ.get("EDGE_PATH", ""),
        shutil.which("msedge") or "",
    ]
    for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        root = os.environ.get(env_name, "").strip()
        if root:
            candidates.append(
                str(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
            )
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise RuntimeError("Microsoft Edge was not found; set EDGE_PATH")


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


def _wait_ready(page: Page, timeout_ms: int) -> None:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        renderer = page.locator('[data-testid="live2d-header-status"]')
        drive = page.locator('[data-testid="drive-link"]')
        if (
            renderer.count()
            and drive.count()
            and "Live2D 已就绪" in renderer.first.inner_text()
            and "在线" in drive.first.inner_text()
        ):
            return
        page.wait_for_timeout(200)
    raise RuntimeError("Live2D page did not reach ready state before timeout")


def _image_stats(images: list[Image.Image]) -> dict[str, Any]:
    # The 2D stage is stable at the default 1440x960 verification viewport.
    crops = [image.crop((222, 101, 1100, 959)).convert("L") for image in images]
    first = crops[0]
    changed = []
    for current in crops[1:]:
        diff = ImageChops.difference(first, current)
        changed.append(int(np.count_nonzero(np.asarray(diff) > 8)))
    return {
        "stage_brightness_std": round(float(ImageStat.Stat(first).stddev[0]), 3),
        "changed_pixels": changed,
    }


def _parameter_snapshot(page: Page) -> dict[str, float]:
    canvas = page.locator('[data-testid="live2d-stage"] canvas')
    return {
        "mouth_open": float(canvas.get_attribute("data-live2d-mouth-open") or 0),
        "eye_open": float(canvas.get_attribute("data-live2d-eye-open") or 0),
        "head_x": float(canvas.get_attribute("data-live2d-head-x") or 0),
        "head_y": float(canvas.get_attribute("data-live2d-head-y") or 0),
        "head_z": float(canvas.get_attribute("data-live2d-head-z") or 0),
        "breath": float(canvas.get_attribute("data-live2d-breath") or 0),
    }


def _wait_for_media(
    page: Page,
    output: Path,
    timeout_ms: int,
) -> tuple[str, list[dict[str, float]], list[Path]]:
    deadline = time.monotonic() + timeout_ms / 1000.0
    media_id = ""
    samples: list[dict[str, float]] = []
    screenshots: list[Path] = []
    frames_seen_at = 0.0
    badge = page.get_by_test_id("avatar-media-badge")
    stage = page.get_by_test_id("live2d-stage")
    while time.monotonic() < deadline:
        values = _parameter_snapshot(page)
        samples.append(values)
        if not media_id and badge.is_visible():
            media_id = str(badge.get_attribute("title") or "")
        accepted = int(stage.get_attribute("data-accepted-frames") or 0)
        if media_id and accepted > 0 and not frames_seen_at:
            frames_seen_at = time.monotonic()
        if media_id and not screenshots and values["mouth_open"] > 0.12:
            for index in range(3):
                shot = output / f"live2d-voxcpm2-{index}.png"
                page.screenshot(path=str(shot), full_page=True)
                screenshots.append(shot)
                samples.append(_parameter_snapshot(page))
                page.wait_for_timeout(320)
        if media_id and frames_seen_at and time.monotonic() - frames_seen_at >= 5.0:
            break
        page.wait_for_timeout(100)
    if not media_id:
        raise RuntimeError("product page did not expose a media_id")
    if not screenshots:
        for index in range(3):
            shot = output / f"live2d-voxcpm2-{index}.png"
            page.screenshot(path=str(shot), full_page=True)
            screenshots.append(shot)
            samples.append(_parameter_snapshot(page))
            page.wait_for_timeout(320)
    return media_id, samples, screenshots


def _parameter_ranges(samples: list[dict[str, float]]) -> dict[str, float]:
    keys = ("mouth_open", "eye_open", "head_x", "head_y", "head_z", "breath")
    return {
        key: round(
            max((sample[key] for sample in samples), default=0)
            - min((sample[key] for sample in samples), default=0),
            6,
        )
        for key in keys
    }


def _run(args: argparse.Namespace) -> dict[str, Any]:
    output = Path(args.output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    frontend = args.frontend.rstrip("/")
    digital_human = args.digital_human.rstrip("/")
    target = frontend + "/vtuber2d?avatar=live2d"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=_edge_path(),
            headless=True,
            args=[
                "--enable-unsafe-swiftshader",
                "--autoplay-policy=no-user-gesture-required",
                "--hide-scrollbars",
            ],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 960})
        context.add_init_script(_WEBSOCKET_CAPTURE)
        if args.persona:
            context.add_init_script(
                "localStorage.setItem('persona_picker_selected', "
                + json.dumps(args.persona)
                + ")"
            )
        page = context.new_page()
        page.goto(target, wait_until="domcontentloaded", timeout=30000)
        _wait_ready(page, args.timeout_ms)
        if args.persona:
            persona_select = page.locator("select").first
            persona_select.select_option(args.persona, timeout=5000)
        page.get_by_test_id("avatar-media-input").fill(args.text)
        page.get_by_test_id("avatar-media-submit").click()
        media_id, parameter_samples, screenshots = _wait_for_media(
            page,
            output,
            args.timeout_ms,
        )
        renderer_status = page.get_by_test_id("live2d-header-status").inner_text()
        drive_source = page.get_by_test_id("drive-source").inner_text()
        stage = page.get_by_test_id("live2d-stage")
        metrics = {
            "render_fps": float(stage.get_attribute("data-render-fps") or 0),
            "rendered_frames": int(stage.get_attribute("data-rendered-frames") or 0),
            "accepted_frames": int(stage.get_attribute("data-accepted-frames") or 0),
            "stale_frames": int(stage.get_attribute("data-stale-frames") or 0),
        }
        ws_frames = list(
            page.evaluate("() => window.__live2dDriveFrames || []")
        )
        browser.close()

    audio_response = requests.get(
        digital_human + f"/avatar/media/{media_id}/audio",
        timeout=30,
    )
    audio_response.raise_for_status()
    audio_path = output / "live2d-voxcpm2.wav"
    audio_path.write_bytes(audio_response.content)
    audio = _wav_stats(audio_path)
    frames_response = requests.get(
        digital_human + f"/avatar/media/{media_id}/frames",
        timeout=30,
    )
    frames_response.raise_for_status()
    frames_payload = frames_response.json()
    frames = list(frames_payload.get("frames") or [])
    frame_summary = dict(frames_payload.get("frame_summary") or {})
    images = [Image.open(path).convert("RGB") for path in screenshots]
    visual = _image_stats(images)
    parameter_ranges = _parameter_ranges(parameter_samples)
    parameter_path = output / "live2d-parameter-samples.json"
    parameter_path.write_text(
        json.dumps(
            {
                "media_id": media_id,
                "ranges": parameter_ranges,
                "samples": parameter_samples,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    ws_tts_frames = [
        item for item in ws_frames if item.get("source") == "tts"
    ]
    ws_path = output / "live2d-websocket-frames.json"
    ws_path.write_text(
        json.dumps(
            {
                "media_id": media_id,
                "frame_count": len(ws_tts_frames),
                "request_ids": sorted(
                    {
                        str(item.get("request_id") or "")
                        for item in ws_tts_frames
                    }
                ),
                "sample_frames": ws_tts_frames[:3] + ws_tts_frames[-3:],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    checks = {
        "live2d_ready": "Live2D 已就绪" in renderer_status,
        "real_voxcpm2_label": "真实 VoxCPM2" in drive_source,
        "browser_received_frames": metrics["accepted_frames"] > 0,
        "browser_rendered_frames": metrics["rendered_frames"] > 0,
        "browser_fps_positive": metrics["render_fps"] > 0,
        "browser_websocket_frames": bool(ws_tts_frames),
        "websocket_frames_request_scoped": bool(ws_tts_frames)
        and all(
            item.get("request_id") == media_id for item in ws_tts_frames
        ),
        "stage_nonblank": visual["stage_brightness_std"] > 8,
        "speech_animation_visible": any(value > 20 for value in visual["changed_pixels"]),
        "mouth_parameter_moving": parameter_ranges["mouth_open"] > 0.05,
        "blink_observed": min(
            (sample["eye_open"] for sample in parameter_samples),
            default=1,
        )
        < 0.5,
        "breathing_observed": parameter_ranges["breath"] > 0.05,
        "head_motion_observed": max(
            parameter_ranges["head_x"],
            parameter_ranges["head_y"],
            parameter_ranges["head_z"],
        )
        > 0.05,
        "audio_non_silent": audio["peak"] > 0.001 and audio["rms"] > 0.0001,
        "audio_48khz": audio["sample_rate"] == 48000,
        "frames_request_scoped": bool(frames)
        and all(item.get("request_id") == media_id for item in frames),
        "frames_non_zero": int(frame_summary.get("non_zero_frames") or 0) > 0,
        "frames_align_audio": abs(
            int(frame_summary.get("duration_ms") or 0) - audio["duration_ms"]
        )
        <= 2,
    }
    result = {
        "status": "ok" if all(checks.values()) else "blocked",
        "real_voxcpm2": True,
        "product_entry": "2D page -> shared voice model -> POST /avatar/media -> DriveHub -> /ws/drive",
        "media_id": media_id,
        "audio": {**audio, "file": audio_path.name},
        "frames": frame_summary,
        "browser": {
            "renderer_status": renderer_status,
            "drive_source": drive_source,
            **metrics,
            "parameter_ranges": parameter_ranges,
            "parameter_samples_file": parameter_path.name,
        },
        "images": {
            "files": [path.name for path in screenshots],
            "sha256": [hashlib.sha256(path.read_bytes()).hexdigest() for path in screenshots],
            **visual,
        },
        "websocket": {
            "frame_count": len(ws_tts_frames),
            "request_ids": sorted(
                {
                    str(item.get("request_id") or "")
                    for item in ws_tts_frames
                }
            ),
            "file": ws_path.name,
        },
        "checks": checks,
        "limitations": [
            "This path uses the text viseme timeline plus real audio energy; no phoneme forced aligner is installed.",
            "Visual pixel changes prove animation, not perceptual lip-sync quality; human review remains required.",
        ],
    }
    (output / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False))
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frontend", default="http://127.0.0.1:4173")
    parser.add_argument("--digital-human", default="http://127.0.0.1:8766")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--persona", default="")
    parser.add_argument("--text", default="数字人 Live2D 真实语音驱动验证。")
    parser.add_argument("--timeout-ms", type=int, default=300000)
    args = parser.parse_args()
    result = _run(args)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
