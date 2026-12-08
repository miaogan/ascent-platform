"""AI 生图（N1 人格创建向导 · 第②步「形象」· 原创角色）。

优先调用外部生图服务（``LDT_IMAGE_GEN_URL``，POST JSON：
``{prompt, size, n}`` → ``{images: [{b64|b64_json|url}]}``）。没有配置或调用
失败时**不报错**，退到本地占位图：一张按提示词哈希生成的抽象人像 PNG，
带 ``provider=local-placeholder`` 标记，让「原创角色」在完全离线时也能
把向导走完（用户随时可换成真实上传）。

无论哪条路，产出都标 ``ai_generated=True``，前端固定显示「AI 生成」。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import struct
import urllib.request
import zlib
from typing import Any

from libs import art_source

DEFAULT_TIMEOUT = 60.0

# 与前端 image_size 取值对齐
_SIZES: dict[str, tuple[int, int]] = {
    "square": (768, 768),
    "square_hd": (1024, 1024),
    "portrait_4_3": (768, 1024),
    "portrait_16_9": (720, 1280),
    "landscape_4_3": (1024, 768),
    "landscape_16_9": (1280, 720),
}


def _host(url: str) -> str:
    m = re.match(r"^https?://([^/]+)", (url or "").strip(), re.I)
    return m.group(1) if m else ""


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _placeholder_png(prompt: str, w: int, h: int) -> bytes:
    """按提示词哈希生成一张抽象人像占位图（纯标准库，无 Pillow 依赖）。"""
    seed = hashlib.sha256((prompt or "").encode("utf-8")).digest()
    top = (60 + seed[0] % 90, 70 + seed[1] % 80, 100 + seed[2] % 70)
    bot = (max(0, top[0] - 40), max(0, top[1] - 30), max(0, top[2] - 20))
    sil = (16 + seed[3] % 26, 16 + seed[4] % 26, 24 + seed[5] % 26)

    head_cx, head_cy = w * 0.5, h * 0.40
    head_rx, head_ry = w * 0.17, h * 0.15
    sh_cx, sh_cy = w * 0.5, h * 1.02
    sh_rx, sh_ry = w * 0.38, h * 0.32

    head_dx2 = [int((x - head_cx) ** 2) for x in range(w)]
    sh_dx2 = [int((x - sh_cx) ** 2) for x in range(w)]
    head_rx2, sh_rx2 = head_rx ** 2, sh_rx ** 2

    raw = bytearray()
    for y in range(h):
        t = y / max(1, h - 1)
        br = int(top[0] + (bot[0] - top[0]) * t)
        bg = int(top[1] + (bot[1] - top[1]) * t)
        bb = int(top[2] + (bot[2] - top[2]) * t)
        in_head_row = ((y - head_cy) / head_ry) ** 2 <= 1.0
        in_sh_row = ((y - sh_cy) / sh_ry) ** 2 <= 1.0
        raw.append(0)                                    # 每行 filter type 0
        for x in range(w):
            if (in_head_row and head_dx2[x] <= head_rx2) or \
               (in_sh_row and sh_dx2[x] <= sh_rx2):
                raw += bytes(sil)
            else:
                raw += bytes((br, bg, bb))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + _png_chunk(b"IEND", b""))


def _remote(prompt: str, size: str, n: int, timeout: float) -> list[bytes]:
    url = os.getenv("LDT_IMAGE_GEN_URL", "").strip()
    headers = {"Content-Type": "application/json", "User-Agent": "ldt-image-gen/1.0"}
    key = os.getenv("LDT_IMAGE_GEN_KEY", "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = json.dumps({"prompt": prompt, "size": size, "n": n}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:          # noqa: S310
        parsed = json.loads(resp.read(16 * 1024 * 1024).decode("utf-8", "replace"))

    items = []
    if isinstance(parsed, dict):
        items = parsed.get("images") or parsed.get("data") or []
    out: list[bytes] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        b64 = it.get("b64") or it.get("b64_json") or it.get("image_b64")
        if b64:
            data = base64.b64decode(b64)
        else:
            data = art_source.fetch_image(str(it.get("url") or ""), timeout=timeout)
        if art_source.sniff_image(data):
            out.append(data)
        if len(out) >= n:
            break
    return out


def generate(prompt: str, size: str = "portrait_4_3", n: int = 2) -> dict[str, Any]:
    """生成 1~4 张候选图。

    返回 ``{ok, provider, candidates:[{data, ai_generated, provider, note}], reason}``。
    ``data`` 是原始字节，由调用方落盘（``art_source.save_candidate``）。
    """
    p = (prompt or "").strip()
    if not p:
        return {"ok": False, "provider": "", "candidates": [], "reason": "提示词为空"}
    n = max(1, min(int(n or 1), 4))
    size = size if size in _SIZES else "portrait_4_3"
    url = os.getenv("LDT_IMAGE_GEN_URL", "").strip()
    note = ""

    if url:
        try:
            blobs = _remote(p, size, n, DEFAULT_TIMEOUT)
            if blobs:
                return {
                    "ok": True, "provider": _host(url), "reason": "",
                    "candidates": [{"data": b, "ai_generated": True,
                                    "provider": _host(url), "note": ""} for b in blobs],
                }
            note = "生图服务没有返回可用图片"
        except Exception as e:                                          # noqa: BLE001
            note = f"生图服务不可用：{e}"

    # 降级：本地占位图。离线也能完成向导，且如实标明不是真实生成。
    w, h = _SIZES[size]
    data = _placeholder_png(p, w, h)
    fallback_note = note or "未配置生图服务（LDT_IMAGE_GEN_URL）"
    return {
        "ok": True, "provider": "local-placeholder",
        "reason": f"{fallback_note}；已生成占位图，可上传真实立绘替换",
        "candidates": [{
            "data": data, "ai_generated": True, "provider": "local-placeholder",
            "note": f"{fallback_note}。本地占位图，非真实 AI 作品。",
        }],
    }
