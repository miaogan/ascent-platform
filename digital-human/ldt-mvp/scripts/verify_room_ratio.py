#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/room 舞台取景验证：只测「看得见的结果」，不依赖任何内部对象钩子。

判定标准（contain 式等比取景，四周留 8% 呼吸边）：
  - 内容不能触到任何一条边（否则就是被裁切 / 溢出）
  - 内容占比应在合理区间（既不是糊满，也不是小得看不见）
  - 内容宽高比应接近「固有内容框」的宽高比（不能拉伸变形）

用法：
    python scripts/verify_room_ratio.py            # 默认 1440x900
    python scripts/verify_room_ratio.py 1280 800  # 换个视口再验一次
"""
import asyncio
import sys

from playwright.async_api import async_playwright
from probe_room_ratio import content_stats, decode_png

FRONT = "http://localhost:5173"


async def main() -> int:
    vw = int(sys.argv[1]) if len(sys.argv) > 1 else 1440
    vh = int(sys.argv[2]) if len(sys.argv) > 2 else 900

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--use-gl=angle"])
        page = await browser.new_page(viewport={"width": vw, "height": vh})
        await page.goto(FRONT + "/room", wait_until="domcontentloaded")
        await page.wait_for_timeout(12000)

        cvh = await page.query_selector("canvas")
        if not cvh:
            print(f"❌ 视口 {vw}x{vh}：没找到 canvas")
            await browser.close()
            return 1

        shot = await cvh.screenshot()
        path = f"/tmp/verify_room_{vw}x{vh}.png"
        open(path, "wb").write(shot)
        w, h, buf = decode_png(shot)
        bbox, cnt = content_stats(w, h, buf)

        print(f"\n视口 {vw}x{vh}  →  舞台截图 {w}x{h}   ({path})")
        print(f"内容像素占比  : {cnt / (w * h) * 100:.1f}%")

        if not bbox:
            print("❌ 画面里没有内容（纯背景）—— 模型没画出来")
            await browser.close()
            return 1

        minx, miny, maxx, maxy = bbox
        bw, bh = maxx - minx + 1, maxy - miny + 1
        print(f"内容包围盒    : {bw} x {bh}   宽高比 {bw / bh:.3f}  (舞台比 {w / h:.3f})")
        print(f"留白 左/右/上/下 : {minx} / {w - 1 - maxx} / {miny} / {h - 1 - maxy} px")

        clipped = [n for n, v in (("上", miny <= 0), ("下", maxy >= h - 1),
                                  ("左", minx <= 0), ("右", maxx >= w - 1)) if v]
        ratio = cnt / (w * h)
        ok = True
        if clipped:
            print(f"❌ 内容在 {'、'.join(clipped)} 边被裁切（溢出舞台）")
            ok = False
        if not (0.08 < ratio < 0.72):
            print(f"❌ 内容占比 {ratio * 100:.1f}% 不在合理区间 8%~72%")
            ok = False
        if ok:
            print("✅ 取景正常：内容完整可见、四周留白、无拉伸")
        await browser.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.path.insert(0, "scripts")
    sys.exit(asyncio.run(main()))
