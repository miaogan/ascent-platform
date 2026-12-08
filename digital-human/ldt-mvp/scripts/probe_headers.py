"""决定性探针：抓前端真实发出的请求头，确认 api.ts 到底带不带 X-Session-Token。

同时读页面上实际显示的角色文本，三视角比对。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
FRONT = "http://localhost:5173"
API = "http://127.0.0.1:8766"

TOKENS = {
    "admin": "4Xv0wKxX76Xj5yLAcn_-tRv33NIGtpNR",
    "user": "OJWwQDz-ofA6J7Bh3Yh8D0LFSHfqdffY",
    "guest": "6NFSqbq44Avoe91Oe-C2Lc5RJypBRCw",
}


async def probe(role: str, browser, out: list[str]) -> None:
    context = await browser.new_context(viewport={"width": 1440, "height": 900})
    page = await context.new_page()

    seen: list[str] = []

    def on_request(req):
        if "/api/" in req.url or req.url.endswith("/api"):
            hdrs = req.headers or {}
            tok = hdrs.get("x-session-token", "")
            seen.append(f"{req.url.split('/api')[-1]} | token={'有(' + tok[:8] + '…)' if tok else '❌无'}")

    page.on("request", on_request)

    await page.goto(FRONT + "/", wait_until="domcontentloaded")
    await page.evaluate(
        f"sessionStorage.setItem('ldt_token', '{TOKENS[role]}')")
    await page.goto(FRONT + "/", wait_until="domcontentloaded")
    await page.wait_for_timeout(3000)

    badge = await page.evaluate("""
      () => {
        const b = document.querySelector('.conn-badge')
        const divs = Array.from(document.querySelectorAll('.sidebar-header div'))
        return [b ? b.textContent.trim() : '', divs.map(d=>d.textContent.trim()).filter(Boolean)]
      }
    """)

    out.append(f"### {role}")
    out.append(f"- 连接徽标：**{badge[0]}**（mock 时会显示「访客演示」）")
    out.append(f"- 侧边栏头部文本：{badge[1]}")
    out.append(f"- 实际请求（前 6 条）：")
    for s in seen[:6]:
        out.append(f"    - `{s}`")
    out.append("")

    await context.close()


async def main() -> int:
    roles = sys.argv[1:] or ["admin", "user", "guest"]
    out: list[str] = ["# 前端请求头探针结果", ""]
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        for role in roles:
            await probe(role, browser, out)
        await browser.close()
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
