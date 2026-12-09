"""Drive the Web-only RAG path and capture a reproducible browser screenshot.

The browser logs in through the learner Web entry, opens the embedded NexusFlow
console without a second login, runs a real hybrid+rerank search, and records
both the visible source and structured API response. This harness requires the
optional Playwright Python package and Chromium; the offline dataset/metric
tests remain standard-library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = ROOT.parent
EXPECTED_SOURCE = "07-release-retrieval-v2.md"


def env_value(key: str, default: str = "") -> str:
    if key in os.environ:
        return os.environ[key]
    path = ROOT / "deploy" / ".env"
    if not path.is_file():
        return default
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
                value = value[1:-1]
            return value
    return default


def source_names(payload: dict[str, object]) -> list[str]:
    names: list[str] = []
    chunks = payload.get("chunks")
    if not isinstance(chunks, list):
        return names
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        meta = chunk.get("meta")
        if not isinstance(meta, dict):
            continue
        name = meta.get("file_name") or meta.get("source")
        if isinstance(name, str) and name and name not in names:
            names.append(name)
    return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--username", default=env_value("SEED_ADMIN_USERNAME", "admin"))
    parser.add_argument("--password", default=env_value("SEED_ADMIN_PASSWORD"))
    parser.add_argument(
        "--rerank-model",
        default=env_value("RERANK_MODEL", "BAAI/bge-reranker-v2-m3"),
    )
    parser.add_argument(
        "--screenshot",
        default=str(
            Path("docs")
            / "e2e-scenarios"
            / "23-rag-demo-acceptance"
            / "01-web-hybrid-search.png"
        ),
    )
    parser.add_argument(
        "--report", default=str(ROOT / "eval" / "rag_web_e2e.json")
    )
    parser.add_argument("--query", default="当前版本的重排默认超时是多少？")
    args = parser.parse_args()
    if not args.password:
        print("SEED_ADMIN_PASSWORD is missing from deploy/.env", file=sys.stderr)
        return 2

    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    console_errors: list[str] = []
    http_errors: list[dict[str, object]] = []
    body_text = ""
    url = ""
    response_status = 0
    response_payload: dict[str, object] = {}
    screenshot = Path(args.screenshot)
    if not screenshot.is_absolute():
        screenshot = WORKSPACE_ROOT / screenshot
    screenshot.parent.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on(
                "response",
                lambda response: http_errors.append(
                    {
                        "status": response.status,
                        "path": urlsplit(response.url).path,
                    }
                )
                if response.status >= 400
                else None,
            )

            page.goto(f"{args.base_url}/login", wait_until="networkidle")
            if "/login" in page.url:
                page.locator('input[autocomplete="username"]').fill(args.username)
                page.locator('input[autocomplete="current-password"]').fill(
                    args.password
                )
                page.get_by_role("button", name="登录", exact=True).click()
                # The learner shell deliberately keeps /login in the URL after
                # authentication and swaps the rendered tree in place.
                page.get_by_role("button", name="退出登录", exact=True).wait_for(
                    timeout=30_000
                )

            page.goto(
                f"{args.base_url}/admin/engine/search", wait_until="networkidle"
            )
            kb_select = page.locator("select").first
            if kb_select.count():
                kb_select.select_option(label="示例知识库")
            else:
                page.locator('button[aria-haspopup="listbox"]').first.click()
                page.get_by_role("option", name="示例知识库", exact=True).click()
            query_input = page.get_by_placeholder(
                "输入查询，例如：向量召回与 RRF 融合"
            )
            query_input.fill(args.query)
            page.get_by_role("button", name=re.compile("检索参数")).click()
            page.get_by_placeholder("留空不重排").fill(args.rerank_model)

            with page.expect_response(
                lambda response: response.request.method == "POST"
                and "/admin/engine/api/v1/search" in response.url,
                timeout=120_000,
            ) as response_info:
                page.get_by_role("button", name="检索", exact=True).click()
            response = response_info.value
            response_status = response.status
            if response_status != 200:
                raise RuntimeError(
                    f"search returned HTTP {response_status}: {response.text()[:500]}"
                )
            parsed = response.json()
            if not isinstance(parsed, dict):
                raise TypeError("search response is not a JSON object")
            response_payload = parsed
            sources = source_names(response_payload)
            if EXPECTED_SOURCE not in sources:
                raise RuntimeError(
                    f"expected {EXPECTED_SOURCE} in API sources {sources}"
                )
            if response_payload.get("rerank_applied") is not True:
                raise RuntimeError("rerank_applied is not true")

            page.wait_for_function(
                "source => document.body.innerText.includes(source)",
                arg=EXPECTED_SOURCE,
                timeout=30_000,
            )
            body_text = page.locator("body").inner_text()
            url = page.url
            page.screenshot(path=str(screenshot), full_page=True)
            browser.close()
    except Exception as exc:  # noqa: BLE001 - CLI reports a clean failed E2E
        print(f"web E2E failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    sources = source_names(response_payload)
    report = {
        "started_at": started,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "base_url": args.base_url,
        "url": url,
        "query": args.query,
        "response_status": response_status,
        "trace_id": response_payload.get("trace_id", ""),
        "recall_count": response_payload.get("recall_count", 0),
        "rerank_applied": response_payload.get("rerank_applied", False),
        "sources": sources,
        "source_visible": EXPECTED_SOURCE in body_text,
        "recall_label_visible": "召回" in body_text,
        "screenshot": str(screenshot.relative_to(WORKSPACE_ROOT)),
        "http_errors": http_errors,
        "console_errors": console_errors,
    }
    report_path = Path(args.report)
    if not report_path.is_absolute():
        report_path = ROOT / report_path
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"web E2E passed: {url}")
    print(f"screenshot: {screenshot}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())