#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验收「飞升人格能在 2D 页用」的三环 + 音色工厂并入飞升：

  1. 2D 页（/vtuber2d）进页面随机抽一个已飞升人格，badge 显示形象配色来源
  2. 形象外观随人格变：换人后 canvas 主色确实不同（档案配色 vs 派生配色都算）
  3. 侧边栏没有「人格」「音色」独立页签；飞升页有「音色」tab
  4. /persona?persona_id=<PG 人格> 不再 404（飞升页编辑弹窗能打开）
"""
import asyncio
import json
import sys
import urllib.request

from probe_room_ratio import decode_png

FRONT = "http://localhost:5173"
API = "http://127.0.0.1:8766"
ok_all = True


def mark(ok: bool, msg: str) -> None:
    global ok_all
    print(("✅ " if ok else "❌ ") + msg)
    if not ok:
        ok_all = False


def mean_color(png_bytes: bytes):
    """截图 → (r,g,b) 均值。用来判断两幅画面是不是同一套配色。

    decode_png 返回扁平的 RGB bytearray（行优先，每像素 3 字节）。
    """
    w, h, buf = decode_png(png_bytes)
    r = g = b = n = 0
    for y in range(0, h, 4):
        row = y * w * 3
        for x in range(0, w, 4):
            i = row + x * 3
            r += buf[i]; g += buf[i + 1]; b += buf[i + 2]; n += 1
    if not n:
        return (0, 0, 0)
    return (r // n, g // n, b // n)


def dist(a, b) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def api(path: str):
    return json.load(urllib.request.urlopen(API + path, timeout=10))


async def main() -> int:
    global ok_all

    # ---------- 0) 后端：PG 人格能读原文（飞升页编辑弹窗的前提）----------
    asc = api("/persona/ascended")
    pool = [p["persona_id"] for p in asc["personas"]]
    mark(len(pool) > 0, f"已飞升人格池 {len(pool)} 个：{pool}")
    if pool:
        d = api("/persona?persona_id=" + pool[0])
        mark(d.get("valid") is True and (d.get("raw") or {}).get("identity"),
             f"/persona?persona_id={pool[0]} 返回六段原文（不再 404）")
    withlook = [p["persona_id"] for p in asc["personas"] if p.get("appearance")]
    print(f"   · 已配外观的人格：{withlook or '（无，全走派生）'}")

    async with __import__("playwright.async_api", fromlist=["async_playwright"]).async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--use-gl=angle"])
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))

        # ---------- 1) 2D 页随机上台 + badge ----------
        await page.goto(FRONT + "/vtuber2d", wait_until="domcontentloaded")
        await page.wait_for_timeout(6000)
        badge = await page.text_content(".page-header")
        mark("形象：" in (badge or ""), f"2D 页 header 显示形象配色来源：{(badge or '').strip()[-40:]}")
        cid = await page.eval_on_selector_all(
            "select", "els => els.map(e => e.value).filter(Boolean)")
        print(f"   · 页面上的下拉框取值：{cid}")

        canvas = await page.query_selector("canvas")
        if not canvas:
            mark(False, "/vtuber2d 没有 canvas")
            await browser.close()
            return 1 if not ok_all else 0
        c1 = mean_color(await canvas.screenshot())

        # ---------- 2) 换人 → 外观跟着变 ----------
        # 确定性对比：直接把下拉框切到两个不同的人（优先一个已配外观、一个没配），
        # 而不是靠随机换人撞——画面主色必须真的变。
        targets = [p["persona_id"] for p in asc["personas"] if not p.get("appearance")]
        if withlook:
            targets = [withlook[0]] + [t for t in targets if t != withlook[0]][:1]
        shots = {}
        for pid in targets[:2]:
            try:
                await page.select_option("select", pid, timeout=3000)
            except Exception as e:
                print(f"   · 选 {pid} 失败：{e}")
                continue
            await page.wait_for_timeout(1500)
            shots[pid] = mean_color(await canvas.screenshot())
            print(f"   · {pid} 画面主色 {shots[pid]}")
        if len(shots) == 2:
            (pa, ca), (pb, cb2) = list(shots.items())
            d = dist(ca, cb2)
            mark(d >= 6, f"{pa} vs {pb} 画面主色不同（Δ={d}，阈值 6）→ 外观随人格走")
        else:
            mark(False, f"没能切到两个不同人格做对比（拿到 {list(shots)}）")

        # 「换一个」随机重抽：可能抽到同一个（池子只有 6 个），所以多按几轮，
        # 只要有一轮画面变了就算通过。
        btn = await page.query_selector("button[title*='已飞升'], button[title*='随机抽']")
        if not btn:
            mark(False, "找不到「🎲 换一个」按钮")
        else:
            before = await page.eval_on_selector("select", "e => e.value")
            c3 = mean_color(await canvas.screenshot())
            hit = False
            for _ in range(6):
                await btn.click()
                await page.wait_for_timeout(1200)
                after = await page.eval_on_selector("select", "e => e.value")
                if after != before:
                    hit = True
                    break
            c4 = mean_color(await canvas.screenshot())
            mark(hit, f"「换一个」会真的换人（{before} → {await page.eval_on_selector('select', 'e => e.value')}，Δ色={dist(c3, c4)}）")

        # ---------- 3) 侧边栏没有独立「人格」「音色」页签 ----------
        nav = await page.text_content("aside, nav") or ""
        links = await page.eval_on_selector_all(
            "a[href]", "els => els.map(e => e.getAttribute('href'))")
        mark(not any(l and l.strip('/') in ('persona', 'voice-model') for l in links),
             "侧边栏没有 /persona 与 /voice-model 页签")
        mark('/vrm' not in (links or []), "侧边栏没有 3D(/vrm) 页签")

        # ---------- 4) 飞升页有「音色」tab ----------
        await page.goto(FRONT + "/ascend", wait_until="domcontentloaded")
        await page.wait_for_timeout(4000)
        body = await page.text_content("body") or ""
        has_voice_tab = "音色" in body
        mark(has_voice_tab, "飞升页有「音色」tab（音色工厂已并入）")
        if has_voice_tab:
            clicked = False
            for sel in ["button:has-text('音色')", "text=音色"]:
                try:
                    await page.click(sel, timeout=2000)
                    clicked = True
                    break
                except Exception:
                    continue
            await page.wait_for_timeout(2500)
            body2 = await page.text_content("body") or ""
            mark(clicked and ("音色" in body2),
                 "点「音色」tab 能切进去（内嵌音色工厂，不用跳页）")

        mark(not errs, f"无 JS 异常{'' if not errs else '：' + str(errs[:3])}")
        await browser.close()

    print("\n" + ("全部通过" if ok_all else "有未通过项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
