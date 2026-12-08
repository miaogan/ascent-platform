#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验收三项 UI 改动：
  1. 聊天室（/room）形象取景：内容不触边、不糊满、不变形
  2. 导航里没有 3D（/vrm）页签，/vrm 也不再可达
  3. 2D 页（/vtuber2d）进页面会随机选一个「已飞升」人格
"""
import asyncio
import json
import sys

from playwright.async_api import async_playwright
from probe_room_ratio import content_stats, decode_png

FRONT = "http://localhost:5173"
ok_all = True


def mark(ok: bool, msg: str) -> None:
    global ok_all
    print(("✅ " if ok else "❌ ") + msg)
    if not ok:
        ok_all = False


async def main() -> int:
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--use-gl=angle"])
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))

        # ---------- 1) 聊天室取景 ----------
        await page.goto(FRONT + "/room", wait_until="domcontentloaded")
        await page.wait_for_timeout(12000)
        cvh = await page.query_selector("canvas")
        if not cvh:
            mark(False, "/room 没有 canvas")
        else:
            shot = await cvh.screenshot()
            open("/tmp/v_room.png", "wb").write(shot)
            w, h, buf = decode_png(shot)
            bbox, cnt = content_stats(w, h, buf)
            ratio = cnt / (w * h)
            print(f"   舞台 {w}x{h}  内容占比 {ratio*100:.1f}%")
            if not bbox:
                mark(False, "/room 画面无内容")
            else:
                minx, miny, maxx, maxy = bbox
                bw, bh = maxx - minx + 1, maxy - miny + 1
                print(f"   内容框 {bw}x{bh}  留白 L{minx} R{w-1-maxx} T{miny} B{h-1-maxy}")
                clipped = [n for n, v in (("上", miny <= 0), ("下", maxy >= h - 1),
                                          ("左", minx <= 0), ("右", maxx >= w - 1)) if v]
                mark(not clipped, f"/room 形象无裁切（触边: {clipped or '无'}）")
                mark(0.05 < ratio < 0.75, f"/room 取景占比合理（{ratio*100:.1f}%）")

        # ---------- 2) 3D 页签已移除 ----------
        nav = await page.evaluate("""() => Array.from(document.querySelectorAll('.sidebar-nav a'))
            .map(a => ({ text: a.textContent.trim(), href: a.getAttribute('href') }))""")
        labels = [n["text"] for n in nav]
        print("   导航项：", labels)
        mark(not any("3D" in t for t in labels), "侧边栏已无 3D 页签")
        mark(not any("/vrm" in (n["href"] or "") for n in nav), "侧边栏无 /vrm 链接")

        # 直接访问 /vrm 应回落到 404/空白（不再是 3D 页）
        r = await page.goto(FRONT + "/vrm", wait_until="domcontentloaded")
        await page.wait_for_timeout(2500)
        body = await page.evaluate("() => document.body.innerText")
        mark("3D · VRM" not in body, "/vrm 已不再是 3D 形象页")

        # ---------- 3) 2D 页随机使用已飞升人格 ----------
        picked = []
        for i in range(3):
            await page.goto(FRONT + "/vtuber2d", wait_until="domcontentloaded")
            await page.wait_for_timeout(7000)
            val = await page.evaluate("""() => {
                const sels = Array.from(document.querySelectorAll('select'));
                for (const s of sels) {
                  const opts = Array.from(s.options).map(o => o.value);
                  if (opts.some(o => ['noah','mio','lanz','eunie','taion','sena'].includes(o))) return s.value;
                }
                return '(未找到人格下拉框)';
            }""")
            picked.append(val)
        print("   三次进入 2D 页抽到：", picked)
        asc = {"noah", "mio", "lanz", "eunie", "taion", "sena"}
        mark(all(p in asc for p in picked), "2D 页人格均落在已飞升人格池内")

        real_errs = [e for e in errs if "favicon" not in e.lower()]
        mark(not real_errs, f"页面无 JS 异常（{real_errs[:2]}）")

        await browser.close()
    print("\n" + ("🎉 全部通过" if ok_all else "⚠️ 存在未通过项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.path.insert(0, "scripts")
    sys.exit(asyncio.run(main()))
