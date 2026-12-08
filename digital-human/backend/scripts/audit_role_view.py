"""三角色视角体验巡检：记录各角色实际可见的导航项 + 受限页面返回。

与 record_role_tour.py 配套使用——视频看画面，这份报告给客观事实：
  - 每个角色侧边栏能看到哪些导航项（含 adminOnly 过滤是否生效）
  - 顶栏显示的角色名
  - 访问受限端点时后端的实际返回码
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
FRONT = "http://localhost:5173"
API = "http://127.0.0.1:8766"

# 运行时现发：会话落库（accounts.db），重启不掉但会过期，写死会静默退回 guest
ACCOUNTS = {
    "admin": "local",
    "user": "demo-user",
    "guest": "",               # 空 → 随机新账号（默认 guest）
}


def issue_tokens() -> dict[str, str]:
    import json
    import urllib.request

    def post(path: str, body: dict, token: str = "") -> dict:
        req = urllib.request.Request(
            API + path, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json",
                     **({"X-Session-Token": token} if token else {})})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())

    toks: dict[str, str] = {"admin": ""}      # 回环无令牌 = local/admin
    for role, acc in ACCOUNTS.items():
        if role == "admin":
            continue
        account = acc or f"guest-{__import__('secrets').token_hex(3)}"
        toks[role] = post(
            "/auth/session",
            {"label": f"diag-{role}", "account_id": account})["token"]
    post("/auth/set_role", {"account_id": ACCOUNTS["user"], "role": "user"})
    return toks

ROLE_LABEL = {
    "admin": "管理员", "user": "普通用户", "guest": "访客",
}


async def inspect(role: str, token: str, browser, out: list[str]) -> None:
    context = await browser.new_context(
        viewport={"width": 1440, "height": 900},
    )
    page = await context.new_page()
    await page.goto(FRONT + "/", wait_until="domcontentloaded")
    await page.evaluate(
        f"sessionStorage.setItem('ldt_token', '{token}')")
    await page.goto(FRONT + "/", wait_until="domcontentloaded")
    await page.wait_for_timeout(2500)

    # 侧边栏导航项（已按角色过滤后的可见项）
    items = await page.evaluate("""
      () => Array.from(document.querySelectorAll('.nav-item .nav-label'))
                  .map(e => e.textContent.trim())
    """)
    groups = await page.evaluate("""
      () => Array.from(document.querySelectorAll('.nav-group-label'))
                  .map(e => e.textContent.replace(/[▸▾]/g,'').trim())
    """)
    badge = await page.evaluate("""
      () => {
        const b = document.querySelector('.conn-badge')
        const r = document.querySelector('.sidebar-header div[style*="11px"]')
        return [b ? b.textContent.trim() : '', r ? r.textContent.trim() : '']
      }
    """)
    title = await page.title()

    out.append(f"### {ROLE_LABEL[role]}（{role}）")
    out.append(f"- 页面标题：{title}")
    out.append(f"- 连接徽标：{badge[0]}　角色显示：{badge[1] or '（未显示）'}")
    out.append(f"- 可见导航组：{', '.join(groups) if groups else '（无）'}")
    out.append(f"- 可见导航项（{len(items)}）：{', '.join(items) if items else '（无）'}")
    out.append("")

    # 端权限实测：admin 才能改角色
    code = await page.evaluate("""
      async () => {
        const t = sessionStorage.getItem('ldt_token') || ''
        try {
          const r = await fetch('/api/auth/users', { headers: { 'X-Session-Token': t } })
          return r.status
        } catch (e) { return 'ERR' }
      }
    """)
    out.append(f"- GET /auth/users（admin 专属）返回码：**{code}**")
    out.append("")

    await context.close()


async def main() -> int:
    roles = sys.argv[1:] or ["admin", "user", "guest"]
    toks = issue_tokens()
    out: list[str] = ["# 三角色视角体验巡检报告", ""]
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        for role in roles:
            await inspect(role, toks[role], browser, out)
        await browser.close()
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
