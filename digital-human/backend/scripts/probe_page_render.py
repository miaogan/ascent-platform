"""通用页面渲染探针：给定路由，统计资源加载、canvas 尺寸与控制台报错。

用法：python scripts/probe_page_render.py /vrm
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
FRONT = "http://localhost:5173"


async def main(route: str) -> int:
    reqs: list[str] = []
    errs: list[str] = []
    console: list[str] = []

    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        ctx = await b.new_context(viewport={"width": 1440, "height": 900})
        page = await ctx.new_page()
        page.on("request", lambda r: reqs.append(r.url))
        page.on("pageerror", lambda e: errs.append(str(e)[:200]))
        page.on(
            "console",
            lambda m: console.append(f"{m.type}: {m.text[:180]}")
            if m.type in ("error", "warning")
            else None,
        )

        await page.goto(FRONT + route, wait_until="domcontentloaded")
        for label, ms in (("20s", 20000), ("45s", 25000), ("75s", 30000)):
            await page.wait_for_timeout(ms)
            st = await page.evaluate(
                """() => {
                  const c = document.querySelector('canvas');
                  const t = document.body.innerText;
                  return {
                    canvas: c ? [c.width, c.height] : null,
                    badges: (t.match(/形象：[^\\n]*/g) || []).slice(0, 2),
                    loading: (t.match(/.{0,26}(加载|初始化|失败)[^\\n]{0,22}/g) || []).slice(0, 3),
                  };
                }"""
            )
            print(f"[{label}] {json.dumps(st, ensure_ascii=False)}")

        await b.close()

    def short(u: str) -> str:
        return u.replace(FRONT, "").replace("http://127.0.0.1:8766", ":8766")

    print("\n-- 请求 --")
    for u, n in Counter(short(x) for x in reqs).most_common(25):
        print(f"   {n:>2}x  {u[:95]}")

    print("\n-- 未捕获异常 --")
    for e in errs[:10]:
        print("   ", e)
    print("\n-- 控制台 error/warning --")
    for c in console[:12]:
        print("   ", c)
    return 0


if __name__ == "__main__":
    route = sys.argv[1] if len(sys.argv) > 1 else "/"
    raise SystemExit(asyncio.run(main(route)))
