"""验证修复：三个角色各自注入令牌后，/api/auth/whoami 是否返回对应角色。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
FRONT = "http://localhost:5173"
API = "http://127.0.0.1:8766"

ROLES = {
    "admin": "local",
    "user": "demo-user",
    "guest": "",          # 空 → 随机新账号（默认 guest）
}


async def main() -> int:
    import urllib.request

    def session(account: str) -> str:
        body = json.dumps({"label": "diag", "account_id": account}).encode()
        req = urllib.request.Request(
            API + "/auth/session", data=body, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())["token"]

    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        for role, acc in ROLES.items():
            account = acc or f"guest-{__import__('secrets').token_hex(3)}"
            token = session(account)
            ctx = await b.new_context(viewport={"width": 1440, "height": 900})
            page = await ctx.new_page()
            await page.goto(FRONT + "/", wait_until="domcontentloaded")
            await page.evaluate(
                "sessionStorage.setItem('ldt_token', '%s')" % token)
            await page.goto(FRONT + "/", wait_until="domcontentloaded")
            await page.wait_for_timeout(3000)

            info = await page.evaluate("""() => {
                const divs = Array.from(
                    document.querySelectorAll('.sidebar-header div'))
                const items = Array.from(
                    document.querySelectorAll('.nav-item .nav-label'))
                      .map(e => e.textContent.trim())
                return {
                  badge: divs.map(d=>d.textContent.trim()).filter(Boolean),
                  nav_count: items.length,
                  nav: items,
                }
            }""")

            print("### %s (account=%s)" % (role, account))
            print("  徽标/角色: %s" % info["badge"])
            print("  可见导航项 (%d): %s" % (info["nav_count"],
                                           ", ".join(info["nav"])))
            print()

            await ctx.close()
        await b.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
