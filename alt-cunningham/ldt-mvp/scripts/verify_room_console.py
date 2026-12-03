#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验收「情绪/音色/点歌 收进聊天室控制台」：

  1. 聊天室右栏有「控制台」tab，四块都在：上台人格 / 情绪 / 开口 / 点歌
  2. 上台人格切换真的写进后端（GET /room/persona 跟着变）
  3. 情绪按钮真的发了 /ws/drive 的 expr 帧（含 intensity）—— hook WebSocket.send 取证
  4. 开口走 /tts/speak（broadcast）并带回时长
  5. 点歌走 /sing/request 成功入队
  6. 侧边栏没有 点歌 / 情绪 / 语音 页签，三个旧路由也不再是原页面
"""
import asyncio
import json
import sys
import urllib.request

FRONT = "http://localhost:5173"
API = "http://127.0.0.1:8766"
ok_all = True


def mark(ok: bool, msg: str) -> None:
    global ok_all
    print(("✅ " if ok else "❌ ") + msg)
    if not ok_all and ok:
        pass
    if not ok:
        ok_all = False


def api(path: str):
    return json.load(urllib.request.urlopen(API + path, timeout=10))


# 在页面加载前挂上 WebSocket.send 的钩子，把发出的帧记到 window.__wsSent
HOOK = """
(() => {
  window.__wsSent = [];
  const Orig = window.WebSocket;
  window.WebSocket = function (...a) {
    const ws = new Orig(...a);
    const send = ws.send.bind(ws);
    ws.send = (d) => { try { window.__wsSent.push(String(d)) } catch (e) {} ; return send(d) };
    return ws;
  };
  window.WebSocket.prototype = Orig.prototype;
  Object.assign(window.WebSocket, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 });
})();
"""


async def main() -> int:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--use-gl=angle"])
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        await page.add_init_script(HOOK)

        await page.goto(FRONT + "/room", wait_until="domcontentloaded")
        await page.wait_for_timeout(9000)     # 等 Live2D + 两个 WS 起来

        # ---------- 1) 控制台 tab ----------
        await page.click("button:has-text('控制台')")
        await page.wait_for_timeout(1200)
        body = await page.text_content("body") or ""
        for kw in ("上台人格", "情绪", "开口", "点歌"):
            mark(kw in body, f"控制台有「{kw}」这一块")

        # ---------- 2) 上台人格写进后端 ----------
        opts = await page.eval_on_selector_all(
            "select option", "els => els.map(e => e.value)")
        pool = [o for o in opts if o]
        mark(len(pool) > 0, f"上台人格下拉有 {len(pool)} 个已飞升人格：{pool}")
        if pool:
            pick = pool[0]
            await page.select_option("select", pick)
            await page.wait_for_timeout(1500)
            st = api("/room/persona")
            mark(st["persona_id"] == pick,
                 f"选 {pick} 后端跟着变（/room/persona → {st['persona_id']}）")

        # ---------- 3) 情绪按钮真的发 expr 帧 ----------
        btns = await page.query_selector_all("button")
        target = None
        for b in btns:
            t = (await b.text_content() or "").strip()
            if t in ("excited", "angry", "positive", "happy"):
                target = (b, t); break
        if not target:
            mark(False, "没找到情绪按钮")
        else:
            b, t = target
            await page.evaluate("() => { window.__wsSent = [] }")
            await b.click()
            await page.wait_for_timeout(800)
            sent = await page.evaluate("() => window.__wsSent")
            hit = [s for s in sent if '"expr"' in s and t in s]
            mark(bool(hit), f"点「{t}」发出了 expr 帧：{(hit or ['—'])[0][:80]}")
            mark(any('intensity' in s for s in hit), "expr 帧里带 intensity（强度滑杆生效）")

        # ---------- 4) 开口 ----------
        await page.fill("textarea", "大家好，我现在是用上台人格的音色说话")
        say_btn = await page.query_selector("button:has-text('🔊 说')")
        if not say_btn:
            mark(False, "没找到「开口」按钮")
        else:
            await say_btn.click()
            try:
                await page.wait_for_selector("text=已开口", timeout=120000)  # 首次会加载 CosyVoice
                txt = await page.text_content("body") or ""
                mark(True, "开口成功（/tts/speak + broadcast 返回时长）")
            except Exception:
                txt = await page.text_content("body") or ""
                snippet = [l for l in txt.split("\n") if "开口" in l or "✗" in l][:2]
                mark(False, f"开口未回成功提示（可能 TTS 首次加载超时）：{snippet}")

        # ---------- 5) 点歌 ----------
        inputs = await page.query_selector_all("input.input")
        song_input = None
        for i in inputs:
            ph = await i.get_attribute("placeholder")
            if ph == "歌名":
                song_input = i; break
        if not song_input:
            mark(False, "没找到点歌的「歌名」输入框")
        else:
            await song_input.fill("验收用测试曲")
            # 后端要求歌词至少一行（按行/句号切），空歌词会 400
            lyrics = await page.query_selector("textarea[placeholder^='歌词']")
            if not lyrics:
                mark(False, "没找到歌词输入框")
                song_input = None
            else:
                await lyrics.fill("第一句歌词。第二句歌词。")
            sing_btn = await page.query_selector("button:has-text('🎵 点歌')")
            await sing_btn.click()
            await page.wait_for_timeout(2500)
            txt = await page.text_content("body") or ""
            mark("已点歌" in txt, "点歌入队（/sing/request 成功）")

        # ---------- 6) 旧页签下线 ----------
        links = await page.eval_on_selector_all(
            "a[href]", "els => els.map(e => e.getAttribute('href'))")
        bad = [l for l in (links or []) if l and l.strip('/') in ('emotion', 'sing', 'voice')]
        mark(not bad, f"侧边栏没有 /emotion /sing /voice 页签{'' if not bad else '：' + str(bad)}")
        for path, kw in (("/emotion", "情绪驾驶舱"), ("/sing", "点歌台"), ("/voice", "语音试听台")):
            await page.goto(FRONT + path, wait_until="domcontentloaded")
            await page.wait_for_timeout(2500)
            t = await page.text_content("body") or ""
            mark(kw not in t, f"{path} 不再是原来的{kw}")

        mark(not errs, f"无 JS 异常{'' if not errs else '：' + str(errs[:3])}")
        await browser.close()

    print("\n" + ("全部通过" if ok_all else "有未通过项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
