#!/usr/bin/env python3
"""Browser proof for the Live2D renderer and its explicit failure modes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageStat
from playwright.sync_api import Browser, Page, sync_playwright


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


def _launch(browser_type, scenario: str) -> Browser:
    args = ["--enable-unsafe-swiftshader", "--hide-scrollbars"]
    if scenario == "webgl-unavailable":
        args.append("--disable-webgl")
    return browser_type.launch(
        executable_path=_edge_path(),
        headless=True,
        args=args,
    )


def _wait_status(page: Page, text: str, timeout_ms: int) -> None:
    page.wait_for_function(
        """text => {
            const node = document.querySelector('[data-testid="live2d-header-status"]');
            return !!node && node.textContent.includes(text);
        }""",
        arg=text,
        timeout=timeout_ms,
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _image_stats(images: list[Image.Image]) -> dict[str, Any]:
    crop = images[0].crop((222, 101, 1100, 959))
    grayscale = crop.convert("L")
    extrema = grayscale.getextrema()
    brightness_std = round(float(ImageStat.Stat(grayscale).stddev[0]), 3)
    moved_pixels = 0
    if len(images) > 1:
        diff = ImageChops.difference(
            images[0].crop((222, 101, 1100, 959)),
            images[1].crop((222, 101, 1100, 959)),
        ).convert("L")
        moved_pixels = int(np.count_nonzero(np.asarray(diff) > 8))
    return {
        "stage_extrema": list(extrema),
        "stage_brightness_std": brightness_std,
        "idle_changed_pixels": moved_pixels,
    }


def _run(args: argparse.Namespace) -> dict[str, Any]:
    output = Path(args.output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    query = {
        "ready": "avatar=live2d",
        "webgl-unavailable": "avatar=live2d",
        "model-missing": "avatar=live2d",
        "placeholder": "avatar=placeholder",
    }[args.scenario]
    target = args.url.rstrip("/") + "/vtuber2d?" + query
    images: list[Image.Image] = []
    screenshot_names: list[str] = []

    with sync_playwright() as playwright:
        browser = _launch(playwright.chromium, args.scenario)
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        if args.scenario == "model-missing":
            page.route(
                "**/Hiyori.model3.json",
                lambda route: route.fulfill(status=404, body="missing"),
            )
        page.goto(target, wait_until="domcontentloaded", timeout=30000)
        if args.scenario == "ready":
            _wait_status(page, "Live2D 已就绪", args.timeout_ms)
        elif args.scenario == "webgl-unavailable":
            _wait_status(page, "WEBGL_UNAVAILABLE", args.timeout_ms)
        elif args.scenario == "model-missing":
            _wait_status(page, "MODEL_MISSING", args.timeout_ms)
        else:
            _wait_status(page, "占位诊断", args.timeout_ms)
        page.wait_for_timeout(1800)
        first = output / f"live2d-{args.scenario}-a.png"
        page.screenshot(path=str(first), full_page=True)
        images.append(Image.open(first).convert("RGB"))
        screenshot_names.append(first.name)
        if args.scenario == "ready":
            page.wait_for_timeout(1400)
            second = output / "live2d-ready-b.png"
            page.screenshot(path=str(second), full_page=True)
            images.append(Image.open(second).convert("RGB"))
            screenshot_names.append(second.name)

        stage = page.locator('[data-testid="live2d-stage"]')
        status = (
            stage.get_attribute("data-status")
            if stage.count()
            else "not-rendered"
        )
        error_code = (
            stage.get_attribute("data-error-code")
            if stage.count()
            else ""
        )
        fps = (
            float(stage.get_attribute("data-render-fps") or 0)
            if stage.count()
            else 0.0
        )
        rendered_frames = (
            int(stage.get_attribute("data-rendered-frames") or 0)
            if stage.count()
            else 0
        )
        placeholder_visibility = page.locator(
            'canvas[aria-label="Canvas 占位回滚形象"]'
        ).evaluate("node => getComputedStyle(node).visibility")
        browser.close()

    image_stats = _image_stats(images)
    expected_status = "ready" if args.scenario == "ready" else "fallback"
    if args.scenario == "placeholder":
        expected_status = "not-rendered"
    checks = {
        "expected_status": status == expected_status,
        "visible_failure_reason": (
            args.scenario in ("ready", "placeholder") or bool(error_code)
        ),
        "placeholder_rollback_visible": (
            args.scenario == "ready" or placeholder_visibility == "visible"
        ),
        "stage_nonblank": image_stats["stage_brightness_std"] > 8,
    }
    if args.scenario == "ready":
        checks.update(
            {
                "render_fps_positive": fps > 0,
                "render_tick_advanced": rendered_frames > 0,
                "idle_animation_visible": image_stats["idle_changed_pixels"] > 20,
                "webgl_error_absent": error_code == "",
            }
        )
    result = {
        "status": "ok" if all(checks.values()) else "blocked",
        "scenario": args.scenario,
        "renderer_evidence": "local Live2D sample model in a real WebGL browser",
        "not_real_voxcpm2_e2e": True,
        "dom": {
            "renderer_status": status,
            "error_code": error_code,
            "render_fps": fps,
            "rendered_frames": rendered_frames,
            "placeholder_visibility": placeholder_visibility,
        },
        "images": {
            "files": screenshot_names,
            "sha256": [_sha256(output / name) for name in screenshot_names],
            **image_stats,
        },
        "checks": checks,
        "limitations": [
            "This checks the live model renderer and failure states without a VoxCPM2 request.",
            "Real TTS/media evidence must be produced separately with an authorized profile, model version and reference asset.",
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
    parser.add_argument("--url", default="http://127.0.0.1:5173")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument(
        "--scenario",
        required=True,
        choices=["ready", "webgl-unavailable", "model-missing", "placeholder"],
    )
    parser.add_argument("--timeout-ms", type=int, default=30000)
    args = parser.parse_args()
    result = _run(args)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
