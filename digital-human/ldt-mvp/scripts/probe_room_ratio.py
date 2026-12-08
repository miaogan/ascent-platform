#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断 /room 聊天室形象展示的比例问题。

三层测量：
  1. 舞台容器 CSS 尺寸 vs canvas 缓冲区尺寸（是否拉伸）
  2. Live2D 模型固有尺寸 / 当前缩放 / 锚点位置
  3. 像素级：对舞台区域做合成截图，求「非深色背景」内容的包围盒与居中偏差

两个踩过的坑，别再踩：
  - ⚠️ 不能用 canvas 像素回读：PIXI 默认 preserveDrawingBuffer:false，
    gl.readPixels / drawImage 会读到全空。必须走浏览器合成层截图。
  - ⚠️ 抓模型实例的钩子必须吞掉异常，否则 setInterval 里反复抛错、
    钩子永远不生效（表现为「window.__ldtModel 一直是 undefined」）。
"""
import asyncio
import json
import struct
import sys
import zlib

from playwright.async_api import async_playwright

FRONT = "http://localhost:5173"

# 舞台背景是 #0d1020 → #131834 的深色渐变，均值约 20~31；取 45 作内容阈值
BG_THR = 45


# ---------- 极简 PNG 解码（无第三方依赖） ----------
def decode_png(data: bytes):
    """返回 (width, height, bytearray RGB 逐行)。仅支持 8bit RGB/RGBA。"""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"
    pos, idat, w, h, depth, ctype = 8, [], 0, 0, 0, 0
    while pos < len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, depth, ctype = struct.unpack(">IIBB", body[:10])
        elif typ == b"IDAT":
            idat.append(body)
        elif typ == b"IEND":
            break
        pos += 12 + ln
    assert depth == 8 and ctype in (2, 6), f"不支持的 PNG depth={depth} ctype={ctype}"
    ch = 3 if ctype == 2 else 4
    raw = zlib.decompress(b"".join(idat))
    stride = w * ch
    out = bytearray(h * stride)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        f = raw[p]; p += 1
        line = bytearray(raw[p:p + stride]); p += stride
        if f == 1:
            for i in range(ch, stride):
                line[i] = (line[i] + line[i - ch]) & 0xFF
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif f == 3:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                b = prev[i]
                c = prev[i - ch] if i >= ch else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return w, h, out


def content_stats(w: int, h: int, buf: bytearray, thr: int = BG_THR):
    minx, miny, maxx, maxy, cnt = w, h, -1, -1, 0
    for y in range(h):
        row = y * w * 3
        for x in range(w):
            i = row + x * 3
            if (buf[i] + buf[i + 1] + buf[i + 2]) / 3 > thr:
                cnt += 1
                if x < minx: minx = x
                if x > maxx: maxx = x
                if y < miny: miny = y
                if y > maxy: maxy = y
    if maxx < 0:
        return None, 0
    return (minx, miny, maxx, maxy), cnt


HOOK = """
(() => {
  window.__ldtHookLog = [];
  const log = (m) => { window.__ldtHookLog.push(m); };
  let _p;

  // 返回「两项是否都已包装完」。必须两项都算：
  // 第一次 set 时 live2d 还没挂上，若此时就判定完成便不再轮询，
  // from 永远包装不上（实测踩过这个坑）。
  const tryWrap = () => {
    try {
      const v = _p;
      if (!v) return false;
      let appDone = false, fromDone = false;

      // ① 捕获 PIXI.Application 实例，之后可从 app.stage 反查模型
      if (v.Application) {
        if (!v.Application.__ldtWrapped) {
          const Orig = v.Application;
          const Wrapped = function (...a) {
            const inst = new Orig(...a);
            window.__ldtApp = inst;
            log('app-new');
            return inst;
          };
          Wrapped.prototype = Orig.prototype;
          // 优先 defineProperty：类静态属性可能是只读的，非严格模式下
          // 直接赋值会静默失败（看着装上了，实际没生效）。
          try {
            Object.defineProperty(v, 'Application', {
              value: Wrapped, writable: true, configurable: true,
            });
          } catch (e) { v.Application = Wrapped; }
          Wrapped.__ldtWrapped = true;
          log('app-wrapped');
        }
        appDone = true;
      }

      // ② 捕获 Live2DModel.from 的返回实例
      const M = v.live2d && v.live2d.Live2DModel;
      if (M && typeof M.from === 'function') {
        if (!M.from.__ldtWrapper) {
          const orig = M.from.bind(M);
          const wrapper = async function (...a) {
            log('from-call');
            try {
              const m = await orig(...a);
              window.__ldtModel = m;
              log('from-ok');
              return m;
            } catch (e) {
              log('from-throw:' + (e && e.message));
              throw e;
            }
          };
          wrapper.__ldtWrapper = true;
          try {
            Object.defineProperty(M, 'from', {
              value: wrapper, writable: true, configurable: true,
            });
          } catch (e) { M.from = wrapper; }
          log('from-wrapped');
        }
        fromDone = true;
      }

      return appDone && fromDone;
    } catch (e) {
      log('err:' + (e && e.message));
      return false;
    }
  };

  const poll = () => {
    let n = 0;
    const t = setInterval(() => {
      if (tryWrap() || ++n > 4000) clearInterval(t);
    }, 5);
  };

  Object.defineProperty(window, 'PIXI', {
    configurable: true,
    get: () => _p,
    set: (v) => {
      _p = v;
      log('set');
      tryWrap();
      poll();
    },
  });
})();
"""



async def wait_model(page, timeout_ms: int = 30000) -> bool:
    """轮询等待 Live2D 模型实例被钩子捕获。

    ⚠️ 不能用固定 sleep：模型加载耗时抖动大（首次冷启动可到十几秒），
       固定等待会间歇性拿不到 model，表现为「有时测得出来有时测不出来」。
    """
    try:
        await page.wait_for_function("() => !!window.__ldtModel", timeout=timeout_ms)
        await page.wait_for_timeout(1500)  # 等首帧画完 + 入场动画落定
        return True
    except Exception:
        diag = await page.evaluate("""() => ({
            hook: window.__ldtHookLog || null,
            pixi: !!window.PIXI,
            live2d: !!(window.PIXI && window.PIXI.live2d),
            fromWrapped: !!(window.PIXI && window.PIXI.live2d &&
                            window.PIXI.live2d.Live2DModel &&
                            window.PIXI.live2d.Live2DModel.from &&
                            window.PIXI.live2d.Live2DModel.from.__ldtWrapper),
            canvas: (() => { const c = document.querySelector('canvas');
                return c ? {bw: c.width, bh: c.height} : null; })(),
        })""")
        print("诊断现场：", diag, file=sys.stderr)
        return False


async def measure(page, tag: str):
    dims = await page.evaluate("""() => {
        const m = window.__ldtModel;
        const cv = document.querySelector('canvas');
        const st = cv && cv.parentElement;
        const r = st ? st.getBoundingClientRect() : null;
        const out = {
          hookLog: (window.__ldtHookLog || []).slice(-3),
          hasModel: !!m,
          dpr: +window.devicePixelRatio.toFixed(3),
          stage: r ? { w: Math.round(r.width), h: Math.round(r.height) } : null,
          buffer: cv ? { w: cv.width, h: cv.height } : null,
        };
        // 模型实例抓不到时，退而从 app.stage 里找
        let mm = m
        if (!mm && window.__ldtApp) {
          const kid = (window.__ldtApp.stage.children || [])[0]
          if (kid && kid.internalModel) { mm = kid; out.modelVia = 'app.stage' }
        }
        const im0 = mm && mm.internalModel
        out.hasApp = !!window.__ldtApp
        out.stageChildren = window.__ldtApp ? (window.__ldtApp.stage.children || []).length : null
        if (im0) {
          out.model = {
            width: Math.round(mm.width), height: Math.round(mm.height),
            scaleX: +(mm.scale.x).toFixed(4), scaleY: +(mm.scale.y).toFixed(4),
            x: Math.round(mm.x), y: Math.round(mm.y),
            anchor: [mm.anchor.x, mm.anchor.y],
            pivot: [Math.round(mm.pivot.x), Math.round(mm.pivot.y)],
            imWidth: Math.round(im0.width), imHeight: Math.round(im0.height),
            origW: Math.round(im0.originalWidth), origH: Math.round(im0.originalHeight),
            ppu: im0.pixelsPerUnit,
          }
        }
        return out;
    }""")
    print(f"\n=== 尺寸测量 [{tag}] ===")
    print(json.dumps(dims, ensure_ascii=False, indent=2))

    cvh = await page.query_selector("canvas")
    if not cvh:
        return
    shot = await cvh.screenshot()
    path = f"/tmp/room_stage_{tag}.png"
    open(path, "wb").write(shot)
    w, h, buf = decode_png(shot)
    bbox, cnt = content_stats(w, h, buf)
    print(f"\n=== 像素分析 [{tag}] ===  ({path})")
    print(f"截图尺寸      : {w} x {h}")
    print(f"内容像素数    : {cnt}  ({cnt / (w * h) * 100:.1f}%)")
    if bbox:
        minx, miny, maxx, maxy = bbox
        bw, bh = maxx - minx + 1, maxy - miny + 1
        print(f"内容包围盒    : x[{minx},{maxx}] y[{miny},{maxy}]  -> {bw} x {bh}")
        print(f"内容宽高比    : {bw / bh:.3f}   (舞台比 {w / h:.3f})")
        print(f"留白(左/右)   : {minx}px / {w - 1 - maxx}px")
        print(f"留白(上/下)   : {miny}px / {h - 1 - maxy}px")
        cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
        print(f"中心偏移      : dx={cx - w / 2:+.1f}  dy={cy - h / 2:+.1f}")
        print(f"触边截断      : 上{miny <= 0} 下{maxy >= h - 1} 左{minx <= 0} 右{maxx >= w - 1}")


async def main() -> int:
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--use-gl=angle"])
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        await page.add_init_script(HOOK)
        await page.goto(FRONT + "/room", wait_until="domcontentloaded")
        if not await wait_model(page):
            print("❌ 未捕获到 Live2D 模型实例，诊断中止", file=sys.stderr)
            await browser.close()
            return 1
        await measure(page, "1440x900")
        await browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
