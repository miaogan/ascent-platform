#!/usr/bin/env python3
"""Drive the product Live2D page with one real persisted VoxCPM2 media request."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import wave
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image, ImageChops, ImageStat
from playwright.sync_api import Page, sync_playwright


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
    page.wait_for_function(
        """timeout => {
            const renderer = document.querySelector('[data-testid="live2d-header-status"]');
            const drive = document.querySelector('[data-testid="drive-link"]');
            return !!renderer && renderer.textContent.includes('Live2D 已就绪')
                && !!drive && drive.textContent.includes('在线');
        }""",
        arg=timeout_ms,
        timeout=timeout_ms,
    )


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


def _run(args: argparse.Namespace) -> dict[str, Any]:
    output = Path(args.output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    frontend = args.frontend.rstrip("/")
    digital_human = args.digital_human.rstrip("/")
    target = frontend + "/vtuber2d?avatar=live2d"
    screenshots: list[Path] = []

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
        page.get_by_placeholder("经共享 VoxCPM2 合成并持久化…").fill(args.text)
        page.get_by_role("button", name="合成", exact=True).click()
        badge = page.get_by_test_id("avatar-media-badge")
        badge.wait_for(state="visible", timeout=args.timeout_ms)
        media_id = str(badge.get_attribute("title") or "")
        if not media_id:
            raise RuntimeError("product page did not expose a media_id")
        page.wait_for_function(
            """() => Number(
                document.querySelector('[data-testid="live2d-stage"]')
                    ?.getAttribute('data-accepted-frames') || 0
            ) > 0""",
            timeout=args.timeout_ms,
        )
        for index in range(3):
            shot = output / f"live2d-voxcpm2-{index}.png"
            page.screenshot(path=str(shot), full_page=True)
            screenshots.append(shot)
            page.wait_for_timeout(320)
        renderer_status = page.get_by_test_id("live2d-header-status").inner_text()
        drive_source = page.get_by_test_id("drive-source").inner_text()
        stage = page.get_by_test_id("live2d-stage")
        metrics = {
            "render_fps": float(stage.get_attribute("data-render-fps") or 0),
            "rendered_frames": int(stage.get_attribute("data-rendered-frames") or 0),
            "accepted_frames": int(stage.get_attribute("data-accepted-frames") or 0),
            "stale_frames": int(stage.get_attribute("data-stale-frames") or 0),
        }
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
    checks = {
        "live2d_ready": "Live2D 已就绪" in renderer_status,
        "real_voxcpm2_label": "真实 VoxCPM2" in drive_source,
        "browser_received_frames": metrics["accepted_frames"] > 0,
        "browser_rendered_frames": metrics["rendered_frames"] > 0,
        "browser_fps_positive": metrics["render_fps"] > 0,
        "stage_nonblank": visual["stage_brightness_std"] > 8,
        "speech_animation_visible": any(value > 20 for value in visual["changed_pixels"]),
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
        },
        "images": {
            "files": [path.name for path in screenshots],
            "sha256": [hashlib.sha256(path.read_bytes()).hexdigest() for path in screenshots],
            **visual,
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
