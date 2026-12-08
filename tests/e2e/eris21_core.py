"""Shared runtime and evidence primitives for the ERIS-21 acceptance pass."""

from __future__ import annotations

import html
import json
import math
import os
import re
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright


ROOT = Path(__file__).resolve().parents[2]
SCENARIO_ROOT = ROOT / "docs" / "e2e-scenarios"
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
MARKER = f"eris21-{uuid.uuid4().hex[:10]}"
DEFAULT_BASE = "http://127.0.0.1:8080"
DEFAULT_DEMO = "http://127.0.0.1:4173"
DEFAULT_HA = "http://127.0.0.1:18080"
SHOT_VIEWPORT = {"width": 1440, "height": 1000}


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


ENV = {
    **read_env(ROOT / "nexus-flow" / "deploy" / ".env"),
    **read_env(ROOT / "code-learning" / "backend" / ".env"),
    **read_env(ROOT / "code-learning" / "backend" / ".env.fusion"),
}
ADMIN_PASSWORD = ENV.get("SEED_ADMIN_PASSWORD", "")
TENANT = ENV.get("SEED_TENANT_ID", "code_learning")


def tidy(value: Any, *, depth: int = 0) -> Any:
    """Make evidence compact and remove credentials and machine-local paths."""
    if depth > 8:
        return "<truncated>"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            lower = str(key).lower()
            if any(word in lower for word in ("password", "secret", "cookie", "authorization")):
                out[str(key)] = "<redacted>"
            elif lower in {"access_token", "refresh_token", "token", "api_key", "key"}:
                out[str(key)] = "<redacted>"
            elif lower in {"dsn", "database_url", "redis_url"}:
                out[str(key)] = "<connection-string-redacted>"
            else:
                out[str(key)] = tidy(item, depth=depth + 1)
        return out
    if isinstance(value, list):
        return [tidy(item, depth=depth + 1) for item in value[:20]]
    if isinstance(value, str):
        text = value.replace(str(ROOT), "<repo>")
        text = re.sub(r"[A-Za-z]:\\[^\s\"']+", "<local-path>", text)
        text = re.sub(r"\b(Bearer)\s+[A-Za-z0-9._~-]+", r"\1 <redacted>", text)
        text = re.sub(
            r"(?i)([\"']?(?:access_token|refresh_token|password|secret|api_key|token|key)[\"']?"
            r"\s*:\s*[\"'])([^\"']*)([\"']?)",
            r"\1<redacted>\3",
            text,
        )
        text = re.sub(r"\beyJ[A-Za-z0-9_.-]+", "<redacted-jwt>", text)
        text = re.sub(
            r"(?:postgresql|postgres|redis)://[^\s\"']+",
            "<connection-string-redacted>",
            text,
        )
        return text if len(text) <= 1200 else text[:1200] + "…"
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return str(value)
    return value


def error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                return str(error.get("code") or "")
            if isinstance(error, str):
                return error
            return str(body.get("code") or "")
    except Exception:
        pass
    return ""


def response_summary(response: httpx.Response) -> Any:
    try:
        body: Any = response.json()
    except Exception:
        body = response.text[:800]
    return {
        "status": response.status_code,
        "code": error_code(response),
        "trace_id": response.headers.get("x-trace-id", ""),
        "body": tidy(body),
    }


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Scenario:
    number: int
    slug: str
    category: str
    title: str
    target: str
    preconditions: list[str]
    test_data: list[str]
    steps: list[str]
    expected: list[str]
    automation: str = (
        "python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080"
    )
    cleanup_notes: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    screenshots: list[tuple[str, str]] = field(default_factory=list)
    actual: list[str] = field(default_factory=list)
    status: str = "PASS"
    block_reason: str = ""
    failure_reason: str = ""

    @property
    def dirname(self) -> str:
        return f"{self.number:02d}-{self.slug}"

    @property
    def markdown_name(self) -> str:
        return f"{self.dirname}.md"

    def record(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append(Check(name, bool(ok), detail))
        return bool(ok)

    def require(self, name: str, ok: bool, detail: str = "") -> None:
        self.record(name, ok, detail)
        if not ok and self.status == "PASS":
            self.status = "FAIL"
            self.failure_reason = f"{name}: {detail}" if detail else name

    def blocked(self, name: str, detail: str) -> None:
        self.record(name, False, detail)
        self.status = "BLOCKED"
        self.block_reason = detail

    def fail(self, name: str, detail: str) -> None:
        self.record(name, False, detail)
        self.status = "FAIL"
        self.failure_reason = detail


class Runner:
    def __init__(
        self,
        base_url: str = DEFAULT_BASE,
        ha_url: str = DEFAULT_HA,
        demo_url: str = DEFAULT_DEMO,
        *,
        headless: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.ha_url = ha_url.rstrip("/")
        self.demo_url = demo_url.rstrip("/")
        self.gateway = f"{self.base_url}/admin/engine/api"
        self.workflow = f"{self.base_url}/admin/engine/wf"
        self.origin = self.base_url
        self.client = httpx.Client(
            base_url=self.base_url,
            timeout=120.0,
            headers={"Origin": self.origin},
            follow_redirects=True,
        )
        self.scenarios: list[Scenario] = []
        self.started = datetime.now(timezone.utc)
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.logged_in_page: Page | None = None
        self.headless = headless
        self.playwright = None
        self.admin_token = ""
        self.admin_refresh = ""

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: Any = None,
        files: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        return self.client.request(
            method,
            path,
            json=json_body,
            data=data,
            files=files,
            headers={"Origin": self.origin, **(headers or {})},
            timeout=timeout,
        )

    def start_browser(self) -> None:
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(
            headless=self.headless,
            args=[
                "--no-sandbox",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-dev-shm-usage",
            ],
        )
        self.context = self.browser.new_context(
            viewport=SHOT_VIEWPORT,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        self.logged_in_page = self.context.new_page()
        self.logged_in_page.set_default_timeout(15_000)

    def close_browser(self) -> None:
        if self.context:
            self.context.close()
        if self.browser:
            self.browser.close()
        if self.playwright:
            self.playwright.stop()

    def page(self) -> Page:
        if not self.context:
            raise RuntimeError("browser was not started")
        page = self.context.new_page()
        page.set_default_timeout(15_000)
        return page

    def scenario_dir(self, scenario: Scenario) -> Path:
        path = SCENARIO_ROOT / scenario.dirname
        path.mkdir(parents=True, exist_ok=True)
        return path

    def screenshot_page(
        self,
        scenario: Scenario,
        page: Page,
        label: str,
        *,
        full_page: bool = True,
    ) -> str:
        name = f"{len(scenario.screenshots) + 1:02d}-{label}.png"
        path = self.scenario_dir(scenario) / name
        page.screenshot(path=str(path), full_page=full_page)
        rel = f"{scenario.dirname}/{name}"
        scenario.screenshots.append((rel, label))
        return rel

    def capture_evidence(
        self,
        scenario: Scenario,
        label: str,
        title: str,
        payload: Any,
    ) -> str:
        page = self.page()
        safe_payload = html.escape(json.dumps(tidy(payload), ensure_ascii=False, indent=2))
        check_rows = "".join(
            (
                "<tr>"
                f"<td class='{'ok' if item.ok else 'bad'}'>{'PASS' if item.ok else 'FAIL'}</td>"
                f"<td>{html.escape(item.name)}</td>"
                f"<td>{html.escape(item.detail)}</td>"
                "</tr>"
            )
            for item in scenario.checks
        )
        body = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>
body{{margin:0;background:#07111f;color:#dce6f2;font:14px/1.5 ui-sans-serif,system-ui,'Segoe UI',sans-serif}}
main{{max-width:1250px;margin:0 auto;padding:34px}}h1{{font-size:25px;margin:0 0 5px}}
.meta{{color:#7e93ae;margin-bottom:22px}}pre{{background:#0d1c30;border:1px solid #203a58;border-radius:12px;padding:18px;white-space:pre-wrap;word-break:break-word;font:12px/1.55 ui-monospace,Consolas,monospace}}
table{{width:100%;border-collapse:collapse;margin:16px 0 22px;background:#0d1c30}}th,td{{padding:9px 11px;border-bottom:1px solid #203a58;text-align:left}}th{{color:#8aa1bc;font-size:12px}}
.ok{{color:#5ee1a4;font-weight:700}}.bad{{color:#ff8c9b;font-weight:700}}.pill{{display:inline-block;background:#12345a;color:#91c9ff;border-radius:999px;padding:3px 10px;margin-right:8px}}
</style></head><body><main><h1>{html.escape(title)}</h1><div class="meta"><span class="pill">{scenario.category}</span><span class="pill">ERIS-21 / {RUN_ID}</span></div>
<table><thead><tr><th>结果</th><th>断言</th><th>实测</th></tr></thead><tbody>{check_rows}</tbody></table>
<pre>{safe_payload}</pre></main></body></html>"""
        page.set_content(body)
        page.wait_for_timeout(150)
        rel = self.screenshot_page(scenario, page, label)
        page.close()
        return rel

    def capture_ui(
        self,
        scenario: Scenario,
        route: str,
        label: str,
        *,
        ready: str | None = None,
        actions: Callable[[Page], None] | None = None,
        authenticated: bool = True,
        full_page: bool = True,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        page = (
            self.logged_in_page
            if authenticated and self.logged_in_page
            else self.page()
        )
        entry = (base_url or self.base_url).rstrip("/")
        page.goto(f"{entry}{route}", wait_until="domcontentloaded")
        if ready:
            page.wait_for_selector(ready)
        page.wait_for_timeout(1200)
        console_errors: list[str] = []
        page.on(
            "console",
            lambda message: console_errors.append(message.text)
            if message.type == "error"
            else None,
        )
        if actions:
            actions(page)
            page.wait_for_timeout(1000)
        rel = self.screenshot_page(scenario, page, label, full_page=full_page)
        result = {
            "url": page.url.replace(entry, "<entry>"),
            "title": page.title(),
            "screenshot": rel,
            "body_text": page.locator("body").inner_text()[:600],
            "console_errors": tidy(console_errors),
        }
        if not authenticated:
            page.close()
        return result

    def login_browser(self) -> None:
        if not self.logged_in_page:
            raise RuntimeError("browser context is unavailable")
        page = self.logged_in_page
        page.goto(self.base_url, wait_until="domcontentloaded")
        page.wait_for_selector("input[type=text]")
        page.fill("input[type=text]", "admin")
        page.fill("input[type=password]", ADMIN_PASSWORD)
        page.click("button[type=submit]")
        page.wait_for_selector(".sc-topbar", timeout=30_000)
        page.wait_for_timeout(1200)

    def bootstrap_identity(self) -> None:
        if not ADMIN_PASSWORD:
            raise RuntimeError("SEED_ADMIN_PASSWORD is missing")
        response = self.request(
            "POST",
            "/api/auth/login",
            json_body={"email": "admin", "password": ADMIN_PASSWORD},
        )
        response.raise_for_status()
        # The learner login already performs a real gateway login and stores the
        # RS256 tokens as HttpOnly cookies. Reuse that credential for API probes
        # instead of issuing a second login and consuming the shared login bucket.
        self.admin_token = self.client.cookies.get("nf_at", "")
        self.admin_refresh = self.client.cookies.get("nf_rt", "")
        if not self.admin_token:
            raise RuntimeError("learner login did not set nf_at")

    def wait_json(
        self,
        path: str,
        predicate: Callable[[dict[str, Any]], bool],
        *,
        timeout_s: float = 180,
        interval_s: float = 2,
    ) -> dict[str, Any]:
        deadline = time.perf_counter() + timeout_s
        last: dict[str, Any] = {}
        while time.perf_counter() < deadline:
            response = self.request("GET", path)
            if response.is_success:
                try:
                    last = response.json()
                except Exception:
                    last = {}
                if predicate(last):
                    return last
            time.sleep(interval_s)
        return last

    def upload_markdown(
        self,
        kb_id: str,
        marker: str,
        *,
        filename: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> tuple[httpx.Response, dict[str, Any]]:
        name = filename or f"{marker}.md"
        content = (
            f"# {marker}\n\n"
            f"ERIS21 来源校验标记：{marker}。\n\n"
            "Ascent 通过 NexusFlow、LlamaIndex 与 Qdrant 提供可引用的混合检索，"
            "严格模式下向量、稀疏和重排任一失败都必须关闭。\n"
        ).encode("utf-8")
        data = {"kb_id": kb_id, **(metadata or {})}
        response = self.request(
            "POST",
            f"{self.gateway}/v1/files",
            data=data,
            files={"file": (name, content, "text/markdown")},
        )
        try:
            body = response.json()
        except Exception:
            body = {"raw": response.text[:500]}
        return response, body

    def wait_task(self, task_id: str, kb_id: str) -> dict[str, Any]:
        return self.wait_json(
            f"{self.gateway}/v1/tasks/{quote(task_id)}?kb_id={quote(kb_id)}",
            lambda item: str(item.get("status") or "").upper()
            in {"COMPLETED", "INDEXED", "FAILED"},
            timeout_s=240,
            interval_s=2,
        )

    def add(self, scenario: Scenario) -> Scenario:
        self.scenarios.append(scenario)
        return scenario

    def run_scenario(self, scenario: Scenario, fn: Callable[[Scenario], None]) -> None:
        print(f"RUN {scenario.number:02d} {scenario.title}", flush=True)
        try:
            # Keep the normal session across scenes. Re-login only when a prior
            # identity test actually invalidated it, avoiding the shared login
            # rate limit while still preventing stale-cookie false failures.
            if scenario.number in {20, 21}:
                pass
            elif scenario.number == 2:
                if self.context:
                    self.context.clear_cookies()
            else:
                check = self.request("GET", "/api/me")
                if not check.is_success:
                    self.bootstrap_identity()
                if self.context:
                    cookie_names = {
                        item.get("name")
                        for item in self.context.cookies(self.base_url)
                    }
                    if "nf_at" not in cookie_names:
                        self.login_browser()
            fn(scenario)
        except Exception as exc:
            scenario.fail("scenario execution", f"{type(exc).__name__}: {exc}")
            try:
                self.capture_evidence(
                    scenario,
                    "failure",
                    f"{scenario.title} — 首次失败证据",
                    {
                        "status": scenario.status,
                        "exception": f"{type(exc).__name__}: {exc}",
                        "checks": [
                            {"name": c.name, "ok": c.ok, "detail": c.detail}
                            for c in scenario.checks
                        ],
                    },
                )
            except Exception:
                pass
        if not scenario.checks:
            scenario.fail("scenario assertions", "no assertions were recorded")
        if not scenario.screenshots:
            try:
                self.capture_evidence(
                    scenario,
                    "evidence",
                    f"{scenario.title} — 运行证据",
                    {
                        "status": scenario.status,
                        "checks": [
                            {"name": c.name, "ok": c.ok, "detail": c.detail}
                            for c in scenario.checks
                        ],
                    },
                )
            except Exception as exc:
                scenario.fail("evidence screenshot", f"{type(exc).__name__}: {exc}")
        if scenario.status == "PASS" and not all(item.ok for item in scenario.checks):
            scenario.status = "FAIL"
            scenario.failure_reason = next(
                (item.detail or item.name for item in scenario.checks if not item.ok),
                "assertion failed",
            )
        print(f"  {scenario.status} ({len(scenario.checks)} checks)", flush=True)


def json_block(value: Any, limit: int = 80) -> str:
    text = json.dumps(tidy(value), ensure_ascii=False, indent=2)
    if len(text) > limit * 1024:
        text = text[: limit * 1024] + "\n… (truncated)"
    return f"```json\n{text}\n```"


def write_scenario_doc(scenario: Scenario) -> None:
    path = SCENARIO_ROOT / scenario.markdown_name
    image_lines: list[str] = []
    known_labels = dict(scenario.screenshots)
    scenario_dir = SCENARIO_ROOT / scenario.dirname
    image_files = sorted(scenario_dir.glob("*.png")) if scenario_dir.is_dir() else []
    for image_path in image_files:
        relative = f"{scenario.dirname}/{image_path.name}"
        label = known_labels.get(
            relative,
            image_path.stem.replace("-", " ").replace("_", " "),
        )
        image_lines.append(
            f"[![{label}]({relative})]({relative})\n\n"
            f"截图：`{relative}` — {label}"
        )
    checks = "\n".join(
        f"| {'PASS' if item.ok else 'FAIL'} | {item.name} | "
        f"{str(tidy(item.detail)).replace('|', '/')} |"
        for item in scenario.checks
    )
    result_text = (
        f"**结论：{scenario.status}**"
        + (f" — 阻塞原因：{scenario.block_reason}" if scenario.block_reason else "")
        + (f" — 失败原因：{scenario.failure_reason}" if scenario.failure_reason else "")
    )
    body = f"""# {scenario.number:02d} · {scenario.title}

- 场景 ID：`ERIS21-{scenario.number:02d}`
- 类别：{scenario.category}
- 目标功能：{scenario.target}

## 前置条件

{chr(10).join(f"- {item}" for item in scenario.preconditions)}

## 测试数据

{chr(10).join(f"- {item}" for item in scenario.test_data)}

## 执行步骤

{chr(10).join(f"{index}. {item}" for index, item in enumerate(scenario.steps, 1))}

## 预期结果

{chr(10).join(f"- {item}" for item in scenario.expected)}

## 实际结果

{result_text}

{chr(10).join(f"- {tidy(item)}" for item in scenario.actual)}

| 结果 | 断言 | 实测 |
| --- | --- | --- |
{checks}

## 截图

{chr(10).join(image_lines)}

## 复跑与自动化

- 自动化入口：`{scenario.automation}`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

{chr(10).join(f"- {item}" for item in scenario.cleanup_notes) or "- 无持久化测试对象。"}
"""
    path.write_text(body, encoding="utf-8")


def write_index(
    scenarios: list[Scenario],
    *,
    started: datetime,
    base_url: str,
    head: str,
    branch: str,
) -> None:
    counts = Counter(item.status for item in scenarios)
    rows = "\n".join(
        f"| ERIS21-{item.number:02d} | [{item.title}]({item.markdown_name}) | "
        f"{item.category} | **{item.status}** | {len(item.screenshots)} |"
        for item in scenarios
    )
    coverage = "\n".join(
        f"- **{category}**："
        + "、".join(
            f"[ERIS21-{item.number:02d}]({item.markdown_name})"
            for item in scenarios
            if item.category == category
        )
        for category in sorted({item.category for item in scenarios})
    )
    body = rf"""# Ascent 全链路 E2E 验收

本目录由 `tests/e2e/eris21_full_e2e.py` 在测试分支实际启动的融合栈上生成。
所有截图均来自本轮 Playwright 对真实运行的页面或真实 HTTP 请求/响应证据页的捕获。

## 运行基线

- 分支：`{branch}`
- HEAD：`{head}`
- 运行 ID：`{RUN_ID}`
- 开始时间（UTC）：`{started.isoformat()}`
- 单机入口：`{base_url}`
- 场景总数：{len(scenarios)}
- PASS：**{counts.get('PASS', 0)}**
- FAIL：**{counts.get('FAIL', 0)}**
- BLOCKED：**{counts.get('BLOCKED', 0)}**

## 功能矩阵

| 场景 | 说明 | 类别 | 结论 | 截图 |
| --- | --- | --- | --- | --- |
{rows}

## 覆盖映射

{coverage}

## 复跑命令

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080
python scripts/check-e2e-scenarios.py
```

数字人 `/demo` 和真实语音场景需要额外启动：

```powershell
cd alt-cunningham/ldt-mvp
.\.venv-tts\Scripts\python.exe scripts\serve_kokoro.py --device cpu --offline --warm
cd ..\ldt-mvp-desktop
npm run preview -- --host 127.0.0.1 --port 4173
```

## 未覆盖与限制

- 截图不证明生产容量、真实公网 TLS、外部模型吞吐或云服务可用性。
- HA 场景只有在双副本环境可启动时才会执行；否则保留 BLOCKED 证据和下一步。
- 外部 provider 缺失时按 `CAPABILITY_UNAVAILABLE` 记为 BLOCKED，不以 fake、静音或浏览器语音替代。
- 完整路由/API/权限盘点见 [README](../README.md)、[Testing](../testing.md) 和本目录各场景证据。
"""
    (SCENARIO_ROOT / "README.md").write_text(body, encoding="utf-8")
