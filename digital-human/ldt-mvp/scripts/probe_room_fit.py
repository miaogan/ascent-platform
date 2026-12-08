#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实验：把 4068x4068 的声明画布整体 fit 进舞台，看角色实际占多大。

用于判断「按画布 fit」和「按内容 fit」该选哪个。
"""
import asyncio
import sys

from playwright.async_api import async_playwright
from probe_room_ratio import HOOK, content_stats, decode_png, wait_model

FRONT = "http://localhost:5173"


async def main() -> int:
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--use-gl=angle"])
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        await page.add_init_script(HOOK)
        await page.goto(FRONT + "/room", wait_until="domcontentloaded")
        if not await wait_model(page):
            print("❌ 未捕获到 Live2D 模型实例，实验中止", file=sys.stderr)
            await browser.close()
            return 1

        res = await page.evaluate("""() => {
            const m = window.__ldtModel;
            const st = document.querySelector('canvas').parentElement;
            const w = st.clientWidth, h = st.clientHeight;
            const IW = m.internalModel.width, IH = m.internalModel.height;
            // 整体 fit 声明画布
            const scale = Math.min(w / IW, h / IH) * 0.92;
            m.scale.set(scale);
            m.anchor.set(0.5, 0.5);
            m.x = w / 2; m.y = h / 2;
            return { stage: {w: Math.round(w), h: Math.round(h)},
                     intrinsic: {w: Math.round(IW), h: Math.round(IH)},
                     intrinsicRatio: +(IW / IH).toFixed(3),
                     appliedScale: +scale.toFixed(4),
                     drawn: {w: Math.round(IW*scale), h: Math.round(IH*scale)},
                     ppu: m.internalModel.pixelsPerUnit,
                     canvasInfo: (() => { try {
                         const c = m.internalModel.coreModel.getModel().canvasinfo;
                         return { CanvasWidth: c.CanvasWidth, CanvasHeight: c.CanvasHeight,
                                  PixelsPerUnit: c.PixelsPerUnit, CanvasOriginX: c.CanvasOriginX,
                                  CanvasOriginY: c.CanvasOriginY };
                     } catch(e) { return 'n/a:' + e.message } })() };
        }""")
        print("=== 按声明画布 fit ===")
        print(res)

        await page.wait_for_timeout(1200)
        cvh = await page.query_selector("canvas")
        shot = await cvh.screenshot()
        open("/tmp/room_fit_canvas.png", "wb").write(shot)
        w, h, buf = decode_png(shot)
        bbox, cnt = content_stats(w, h, buf)
        print(f"\n截图 {w} x {h}   内容 {cnt} ({cnt/(w*h)*100:.1f}%)")
        if bbox:
            minx, miny, maxx, maxy = bbox
            bw, bh = maxx - minx + 1, maxy - miny + 1
            print(f"内容包围盒 x[{minx},{maxx}] y[{miny},{maxy}] -> {bw} x {bh}")
            print(f"内容宽高比 {bw/bh:.3f}")
            print(f"留白 左{minx} 右{w-1-maxx} 上{miny} 下{h-1-maxy}")
            print(f"占舞台 宽{bw/w*100:.1f}% 高{bh/h*100:.1f}%")
        await browser.close()
    return 0


if __name__ == "__main__":
    sys.path.insert(0, "scripts")
    sys.exit(asyncio.run(main()))
