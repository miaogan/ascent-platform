"""Real-browser acceptance for the NexusFlow shared voice workbench.

Run this against a started NexusFlow stack with an existing Profile. The script
checks admin management, the real executor blocker, artifact provenance, release
history, grant visibility, and the viewer denial path. It never injects mock API
responses into the page.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright


def wait_for_text(page: Page, text: str, timeout: int = 15_000) -> None:
    try:
        page.get_by_text(text, exact=False).first.wait_for(state="visible", timeout=timeout)
    except PlaywrightTimeoutError as exc:
        raise AssertionError(f"expected visible text: {text}") from exc


def login(page: Page, base_url: str, username: str, password: str) -> None:
    page.goto(urljoin(base_url, "login"), wait_until="domcontentloaded")
    page.get_by_label("租户").fill("default")
    page.get_by_label("用户名").fill(username)
    page.get_by_label("密码").fill(password)
    page.get_by_role("button", name="登录", exact=True).click()
    page.wait_for_url(lambda url: "/login" not in url, timeout=15_000)


def ensure_product_user(page: Page, gateway: str, username: str, password: str) -> None:
    token = page.evaluate("localStorage.getItem('nf_admin_token')")
    if not token:
        raise AssertionError("admin access token was not persisted")
    response = page.context.request.post(
        urljoin(gateway, "v1/users"),
        headers={"Authorization": f"Bearer {token}"},
        data={
            "username": username,
            "password": password,
            "roles": ["student"],
        },
    )
    if response.status not in {200, 201, 409}:
        raise AssertionError(f"create viewer failed: HTTP {response.status} {response.text()}")


def collect_api_evidence(page: Page, gateway: str, profile_name: str) -> dict[str, object]:
    token = page.evaluate("localStorage.getItem('nf_admin_token')")
    headers = {"Authorization": f"Bearer {token}"}
    profiles_response = page.context.request.get(
        urljoin(gateway, "v1/voices/profiles"),
        headers=headers,
    )
    if profiles_response.status != 200:
        raise AssertionError(f"profile list failed: HTTP {profiles_response.status}")
    profile = next(
        (
            item
            for item in profiles_response.json().get("profiles", [])
            if item.get("name") == profile_name
        ),
        None,
    )
    if profile is None:
        raise AssertionError(f"profile not found: {profile_name}")
    profile_id = profile["voice_profile_id"]
    detail = page.context.request.get(
        urljoin(gateway, f"v1/voices/profiles/{profile_id}"),
        headers=headers,
    ).json()
    jobs = page.context.request.get(
        urljoin(gateway, f"v1/voices/training-jobs?profile_id={profile_id}"),
        headers=headers,
    ).json()
    artifacts = page.context.request.get(
        urljoin(gateway, f"v1/voices/artifacts?profile_id={profile_id}"),
        headers=headers,
    ).json()
    audit = page.context.request.get(
        urljoin(gateway, f"v1/voices/audit?profile_id={profile_id}&limit=100"),
        headers=headers,
    ).json()
    capabilities = page.context.request.get(
        urljoin(gateway, "v1/voices/capabilities"),
        headers=headers,
    ).json()
    versions = detail.get("versions", [])
    grants = detail.get("grants", [])
    artifact_items = artifacts.get("artifacts", [])
    archive_events = [
        event
        for event in audit.get("events", [])
        if event.get("action") == "voice.profile.archive"
    ]
    return {
        "profile": {
            "voice_profile_id": profile_id,
            "reference_asset_id": profile.get("reference_asset_id"),
            "reference_sha256": profile.get("reference_sha256"),
            "state": detail.get("profile", {}).get("state"),
            "authorization": detail.get("profile", {}).get("authorization"),
        },
        "versions": [
            {
                "voice_model_version_id": item.get("voice_model_version_id"),
                "version": item.get("version"),
                "status": item.get("status"),
                "engine": item.get("engine"),
                "mode": item.get("mode"),
                "artifact_asset_id": item.get("artifact_asset_id"),
            }
            for item in versions
        ],
        "grants": [
            {
                "grant_id": item.get("grant_id"),
                "product_id": item.get("product_id"),
                "permissions": item.get("permissions"),
            }
            for item in grants
        ],
        "training_jobs": [
            {
                "training_job_id": item.get("training_job_id"),
                "status": item.get("status"),
                "error_code": item.get("error_code"),
            }
            for item in jobs.get("training_jobs", [])
        ],
        "artifacts": [
            {
                "asset_id": item.get("asset_id"),
                "sha256": item.get("sha256"),
                "size_bytes": item.get("size_bytes"),
                "completeness": item.get("completeness"),
            }
            for item in artifact_items
        ],
        "archive_ids": [
            event.get("metadata", {}).get("archive_id") for event in archive_events
        ],
        "capabilities": [
            {
                "engine": item.get("engine"),
                "modes": item.get("modes"),
            }
            for item in capabilities.get("engines", [])
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:5173/admin/engine/")
    parser.add_argument("--gateway", default="http://127.0.0.1:8080/")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="admin123")
    parser.add_argument("--profile-name", default="产品旁白 · ERIS-27")
    parser.add_argument("--artifact-name", default="eris27-artifact.zip")
    parser.add_argument("--product-user", default="eris27-product-user")
    parser.add_argument("--product-password", default="product123")
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    console_errors: list[str] = []
    http_failures: list[dict[str, object]] = []
    evidence: dict[str, object] = {"screenshots": []}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1050})
        page = context.new_page()
        page.on(
            "console",
            lambda message: console_errors.append(message.text)
            if message.type == "error"
            else None,
        )
        page.on(
            "response",
            lambda response: http_failures.append(
                {"status": response.status, "url": response.url}
            )
            if response.status >= 400
            else None,
        )

        login(page, args.base_url, args.username, args.password)
        ensure_product_user(
            page,
            args.gateway,
            args.product_user,
            args.product_password,
        )
        evidence["api"] = collect_api_evidence(page, args.gateway, args.profile_name)

        workbench_url = urljoin(args.base_url, "voice-workbench")
        page.goto(workbench_url, wait_until="domcontentloaded")
        wait_for_text(page, "语音训练与产物")
        page.get_by_role("link", name="语音工作台", exact=True).wait_for()
        page.get_by_text(args.profile_name, exact=True).click()
        wait_for_text(page, "已选 Profile 的稳定素材")
        page.screenshot(path=output_dir / "01-material-and-authorization.png", full_page=True)
        evidence["screenshots"].append("01-material-and-authorization.png")
        evidence["profile_visible"] = True

        page.get_by_role("button", name="路径与参数", exact=True).click()
        wait_for_text(page, "框架与服务端参数")
        wait_for_text(page, "VoxCPM2")
        page.screenshot(path=output_dir / "02-path-and-server-schema.png", full_page=True)
        evidence["screenshots"].append("02-path-and-server-schema.png")

        page.get_by_role("button", name="训练任务", exact=True).click()
        wait_for_text(page, "VOICE_ENGINE_UNAVAILABLE")
        wait_for_text(page, "voice training dispatcher is not configured")
        page.get_by_text("VOICE_ENGINE_UNAVAILABLE", exact=True).last.click()
        wait_for_text(page, "日志摘要")
        page.screenshot(path=output_dir / "03-real-training-blocker.png", full_page=True)
        evidence["screenshots"].append("03-real-training-blocker.png")
        evidence["training_blocker"] = "VOICE_ENGINE_UNAVAILABLE"

        page.get_by_role("button", name="训练产物", exact=True).click()
        wait_for_text(page, args.artifact_name)
        wait_for_text(page, "SHA-256")
        page.screenshot(path=output_dir / "04-artifact-provenance.png", full_page=True)
        evidence["screenshots"].append("04-artifact-provenance.png")
        evidence["artifact_visible"] = True

        page.get_by_role("button", name="发布与归档", exact=True).click()
        wait_for_text(page, "版本 ·")
        wait_for_text(page, "产品 Grant")
        wait_for_text(page, "审计 ·")
        page.screenshot(path=output_dir / "05-release-grants-audit.png", full_page=True)
        evidence["screenshots"].append("05-release-grants-audit.png")
        evidence["release_history_visible"] = True
        page.locator("main").evaluate("(node) => node.scrollTo(0, node.scrollHeight)")
        wait_for_text(page, "归档与恢复")
        page.screenshot(path=output_dir / "06-archive-and-audit.png", full_page=True)
        evidence["screenshots"].append("06-archive-and-audit.png")

        body_text = page.locator("body").inner_text()
        if "C:\\" in body_text or "D:\\" in body_text:
            raise AssertionError("workbench rendered a host absolute path")

        context.close()

        product_context = browser.new_context(viewport={"width": 1280, "height": 900})
        product_page = product_context.new_page()
        login(
            product_page,
            args.base_url,
            args.product_user,
            args.product_password,
        )
        product_page.goto(workbench_url, wait_until="domcontentloaded")
        wait_for_text(product_page, "授权音色试听")
        links = product_page.get_by_role("link", name="语音工作台", exact=True)
        if links.count() != 0:
            raise AssertionError("product user received the voice management navigation entry")
        product_page.get_by_placeholder("account_id").fill("account-eris27")
        product_page.get_by_placeholder("persona_id").fill("persona-eris27")
        product_page.get_by_placeholder("project_id").fill("project-eris27")
        product_page.get_by_role("button", name="查询授权声音", exact=True).click()
        wait_for_text(product_page, args.profile_name)
        product_page.screenshot(
            path=output_dir / "07-authorized-product-preview.png",
            full_page=True,
        )
        evidence["screenshots"].append("07-authorized-product-preview.png")
        evidence["authorized_product_preview"] = True
        product_context.close()

        browser.close()

    evidence["console_errors"] = console_errors
    unexpected_http_failures = [
        failure
        for failure in http_failures
        if "/v1/approvals" not in str(failure["url"])
    ]
    evidence["http_failures"] = http_failures
    evidence["unexpected_http_failures"] = unexpected_http_failures
    (output_dir / "evidence.json").write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps(evidence, indent=2, ensure_ascii=False))
    if unexpected_http_failures:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
