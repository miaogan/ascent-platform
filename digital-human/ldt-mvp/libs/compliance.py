"""AI 生成内容标识（显式 + 隐式）——合规硬要求，不是可选装饰。

法律依据：《人工智能生成合成内容标识办法》（2025-09-01 施行）要求
  ① **显式标识**：在生成内容的画面/音频中以文字、声音等可感知方式提示；
  ② **隐式标识**：在文件元数据中加入生成合成内容属性信息（属性、服务提供者、
     内容编号）。
两条都要。只有角标不算合规（元数据缺失），只有元数据也不算（观众看不见）。

本项目的两条落地路径
------------------
* **直播**（画面实时合成在前端 canvas）→ 前端常驻角标，文案/位置由
  ``GET /compliance/ai-label`` 下发。后端不碰像素，省一次全帧拷贝。
* **成片**（导出的 mp4/wav/png/jpg）→ 本模块往文件里写元数据（隐式），
  需要烧字时用 ``stamp_frame``（要 numpy + cv2，懒加载）。

为什么纯标准库
-------------
测试跑在系统 Python 3.13（有 fastapi/pytest，**没有 cv2/PIL**）。标识写入如果
依赖 cv2，这条路就永远只有"写了但没验过"。PNG/JPEG/WAV/MP4 四种容器的元数据
写入其实都是几十行字节操作，没必要为此拉依赖。

各种容器的落点（都选"不破坏原文件"的方式）
----------------------------------------
* **PNG**：``iTXt`` chunk 插在 IEND 前（spec 允许任意 tEXt/iTXt，解码器忽略未知文本块）
* **JPEG**：``COM``(0xFFFE) 段插在 SOI 之后（COM 可出现在任意 marker 之间）
* **WAV**：``LIST/INFO`` chunk 追加到文件尾 + 修正 RIFF size（libsndfile 按 chunk
  游走，不修正 RIFF size 会被截断）
* **MP4**：顶层 ``uuid`` box 追加到文件尾。选它而不是往 moov 里插 ``udta``，是因为
  moov 位于 mdat 之前时插入会推移 mdat，``stco`` 里的绝对偏移全部失效 → 播放花屏。
  顶层未知 box 播放器一律跳过，零风险。（这也是 Adobe 存 XMP 的做法）
  副作用：``ffprobe`` 看不到我们写的字段（它只读 moov）。要 ffprobe 可见的
  ``comment`` 标签，用 ``ffmpeg -i in.mp4 -c copy -metadata comment=... out.mp4``
  重封装一遍——那是另一个取舍（重写容器 vs 无损追加），本模块不替用户决定。
"""
from __future__ import annotations

import hashlib
import json
import struct
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 元数据契约版本。改动 payload 结构时递增，读取侧按它决定怎么解释。
LABEL_VERSION = "ldt-ai-label/1"

# 内容属性：办法要求标明"AI 生成合成"。AIGC 是行业通用取值。
CONTENT_KIND = "AIGC"

# 顶层 uuid box 的 usertype。固定值 = 「这是本项目的标识 box」，读回时按它精确定位。
# **必须是恰好 16 字节**——踩过：手写 hex 串写成 19 字节，写入正常、读回永远
# 匹配不上（切片长度不等），表现为"打成功了但验不过"。用 ljust 让长度不可能错。
_LABEL_UUID = b"ldt-ailabel-v1".ljust(16, b"\x00")
assert len(_LABEL_UUID) == 16

DEFAULT_LABEL_TEXT = "AI 生成 · 虚拟形象"
DEFAULT_PROVIDER = "LDT 数字分身（本地部署）"
DEFAULT_NOTICE = "本画面由人工智能生成合成，人物形象与声音均为虚拟，非真人。"

# 角标位置枚举。前端 CSS 与 SVG 生成共用，别只改一处。
POSITIONS = ("bottom-right", "bottom-left", "top-right", "top-left")


# ================================================================ 显式标识（文案/图形）

@dataclass(frozen=True)
class AILabel:
    """显式标识的呈现参数。

    ``text`` 是画面上那行字，``notice`` 是完整披露语（用于说明栏/音频前播报）。
    两者分开是因为角标必须短（长了挡脸），而完整语义得有人看得见。
    """

    text: str = DEFAULT_LABEL_TEXT
    notice: str = DEFAULT_NOTICE
    position: str = "bottom-right"
    opacity: float = 0.72
    font_px: int = 18                    # 相对 720p；前端按容器高度等比缩放

    def __post_init__(self) -> None:
        if self.position not in POSITIONS:
            raise ValueError(f"角标位置只能是 {POSITIONS}，当前 {self.position!r}")
        if not 0.0 < float(self.opacity) <= 1.0:
            raise ValueError(f"角标不透明度必须在 (0, 1]，当前 {self.opacity!r}")
        if not str(self.text).strip():
            raise ValueError("角标文案不能为空——空角标等于没有显式标识")

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text, "notice": self.notice, "position": self.position,
            "opacity": self.opacity, "font_px": self.font_px,
            "spec": LABEL_VERSION,
        }


def label_svg(label: AILabel, *, width: int = 320, height: int = 64) -> str:
    """生成角标 SVG——给 OBS 浏览器源/图片源直接当素材用。

    为什么给 SVG 而不是 PNG：不依赖 cv2/PIL 就能出图，且任意分辨率缩放不糊。
    OBS 加"浏览器源"指向 ``/compliance/ai-label.svg`` 即可叠加到直播画面。
    """
    pad_x, pad_y = 12, 8
    box_w = width
    box_h = height
    r = min(12, box_h // 2)
    text_x = box_w // 2
    text_y = box_h // 2
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{box_w}" height="{box_h}" '
        f'viewBox="0 0 {box_w} {box_h}">'
        f'<rect x="0" y="0" width="{box_w}" height="{box_h}" rx="{r}" ry="{r}" '
        f'fill="#000000" fill-opacity="{label.opacity:.2f}"/>'
        f'<text x="{text_x}" y="{text_y}" text-anchor="middle" '
        f'dominant-baseline="central" font-family="Segoe UI, PingFang SC, '
        f'Microsoft YaHei, sans-serif" font-size="{label.font_px}" fill="#ffffff">'
        f"{_xml_escape(label.text)}</text>"
        f"<title>{_xml_escape(label.notice)}</title>"
        f"</svg>"
    )


def _xml_escape(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# ================================================================ 显式标识（音频语音提示）
# 办法对音频的要求是"以声音等可感知方式提示"——画面角标对只闻其声的场景
# （纯音频流、录播播客、OBS 只取音轨）完全无效。所以音频链路得自己开口说话。
DEFAULT_ANNOUNCE_TEXT = "本内容由人工智能生成合成，声音为虚拟合成，非真人。"


class AudioAnnouncer:
    """音频显式标识的频次策略（纯标准库；不负责合成/播放，也不碰音频字节）。

    为什么是「首句 + 周期性」而不是每句都播
    --------------------------------------
    办法要求音频在"适当位置"给可感知提示。逐句播报会把直播体验彻底毁掉
    （每说三秒插一句免责声明），用户第一反应是关掉这项功能——那才是真正的不合规。
    实务口径：会话首句必提示，之后按 ``interval_s`` 周期复述，让中途进来的人
    也能听到。

    ``interval_s <= 0`` = **进程内只提示一次**（适合录播/短片/调试）。

    ``claim()`` 是**原子占位**：对话线程池与 WS 线程可能同时合成，
    due 与 mark 分开写会两边都通过、提示叠播。这里一把锁把两件事绑死。

    时钟可注入（``clock=``）——策略测试不需要真的等 10 分钟。
    """

    def __init__(self, *, enabled: bool = True, text: str = DEFAULT_ANNOUNCE_TEXT,
                 interval_s: float = 600.0, clock=None) -> None:
        self.enabled = bool(enabled)
        self.text = str(text or "")
        self.interval_s = float(interval_s)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._last: float | None = None

    @property
    def key(self) -> tuple[bool, str, float]:
        """配置指纹：调用方据此判断"要不要重建实例"（改文案/改间隔应即时生效）。"""
        return (self.enabled, self.text, self.interval_s)

    def due(self, now: float | None = None) -> bool:
        """现在该不该提示（只读，不占位）。"""
        if not self._active():
            return False
        with self._lock:
            return self._due_locked(self._clock() if now is None else now)

    def claim(self, now: float | None = None) -> bool:
        """到点则原子地占用一次提示名额并返回 True；否则 False。"""
        if not self._active():
            return False
        with self._lock:
            t = self._clock() if now is None else now
            if not self._due_locked(t):
                return False
            self._last = t
            return True

    def reset(self) -> None:
        """忘掉上次提示（重新开播/换场次时用）。"""
        with self._lock:
            self._last = None

    def as_dict(self) -> dict[str, Any]:
        with self._lock:
            announced = self._last is not None
        return {
            "enabled": self._active(),
            "text": self.text,
            "interval_s": self.interval_s,
            "announced": announced,
            "mode": "once" if self.interval_s <= 0 else "first+interval",
            "spec": LABEL_VERSION,
        }

    def _active(self) -> bool:
        # 开着却没有文案 = "配置了但实际什么都不播"，与空角标同一种失败，按关闭处理
        return bool(self.enabled) and bool(self.text.strip())

    def _due_locked(self, t: float) -> bool:
        if self._last is None:
            return True
        if self.interval_s <= 0:
            return False
        return (t - self._last) >= self.interval_s


def stamp_frame(frame, label: AILabel, *, scale: float = 1.0):
    """把角标烧进 BGR 帧（导出成片时用）。返回新数组，不改入参。

    **需要 numpy + opencv**，在 py313 测试环境里不可用——所以是懒导入，
    只在 GPU 环境（.venv-ml）的导出脚本里调用。
    """
    try:
        import cv2  # noqa: F401
        import numpy as np
    except ImportError as exc:  # pragma: no cover - 环境相关
        raise RuntimeError(
            "stamp_frame 需要 numpy + opencv-python；"
            "系统 Python 3.13 没装。请在 .venv-ml 里运行导出脚本"
            "（scripts\\setup_ml_env.bat 建环境），或改用前端角标 / SVG 叠加。") from exc

    out = frame.copy()
    h, w = out.shape[:2]
    font_px = max(11, int(label.font_px * (h / 720.0) * scale))
    thick = 1
    font = cv2.FONT_HERSHEY_SIMPLEX
    txt = label.text
    # 中文在 HERSHEY 字体里画不出来，会变成 '???'。这里显式降级成 ASCII 文案，
    # 而不是让用户拿到一张写着问号的成片。
    if any(ord(c) > 127 for c in txt):
        txt = "AI GENERATED"
    (tw, th), base = cv2.getTextSize(txt, font, font_px / 32.0, thick)
    margin = max(8, int(h * 0.02))
    pad = max(5, font_px // 3)
    if label.position == "top-left":
        x0, y0 = margin, margin
    elif label.position == "top-right":
        x0, y0 = w - margin - tw - 2 * pad, margin
    elif label.position == "bottom-left":
        x0, y0 = margin, h - margin - th - base - 2 * pad
    else:
        x0, y0 = w - margin - tw - 2 * pad, h - margin - th - base - 2 * pad
    x0 = max(0, x0)
    y0 = max(0, y0)

    # 半透明底板：纯白字在浅色背景上会看不见，合规角标不能"形式上存在但读不出"
    x1, y1 = min(w, x0 + tw + 2 * pad), min(h, y0 + th + base + 2 * pad)
    roi = out[y0:y1, x0:x1]
    if roi.size:
        dark = np.zeros_like(roi)
        out[y0:y1, x0:x1] = cv2.addWeighted(roi, 1.0 - label.opacity,
                                            dark, label.opacity, 0)
    cv2.putText(out, txt, (x0 + pad, y0 + pad + th), font, font_px / 32.0,
                (255, 255, 255), thick, cv2.LINE_AA)
    return out


# ================================================================ 隐式标识（元数据）

def build_payload(*, label: str = DEFAULT_LABEL_TEXT, provider: str = DEFAULT_PROVIDER,
                  persona_id: str = "", content_id: str = "",
                  note: str = "") -> dict[str, Any]:
    """组装隐式标识 payload。

    ``content_id`` 由 :func:`stamp` 按文件内容算，调用方一般不用传。
    字段名对齐办法第三条（属性 / 服务提供者 / 内容编号）。
    """
    return {
        "spec": LABEL_VERSION,
        "kind": CONTENT_KIND,
        "label": label,
        "provider": provider,
        "content_id": content_id,
        "persona_id": persona_id,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": note,
        "notice": DEFAULT_NOTICE,
    }


def _encode(payload: dict[str, Any]) -> bytes:
    # ensure_ascii=False：中文原样存 UTF-8，比一堆 \u5XXX 可读得多。
    # 读取侧统一按 UTF-8 解，解不开再退 Latin-1。
    return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _decode(raw: bytes) -> dict[str, Any] | None:
    for enc in ("utf-8", "latin-1"):
        try:
            obj = json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(obj, dict) and obj.get("spec") == LABEL_VERSION:
            return obj
    return None


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- PNG

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"IEND"


def _png_insert(data: bytes, payload: dict[str, Any]) -> bytes:
    """在 IEND 之前插一个 iTXt chunk。

    iTXt 结构：keyword\\0 comp_flag(1) comp_method(1) lang\\0 translated_kw\\0 text(UTF-8)
    keyword 用 "Description"（通用约定），lang 标 zh 便于工具链识别中文。
    """
    if not data.startswith(_PNG_SIG):
        raise ValueError("不是 PNG（签名不符）")
    body = data[len(_PNG_SIG):]
    keyword = b"Description"
    chunk_data = (keyword + b"\x00" + b"\x00\x00" + b"zh\x00" + b"\x00"
                  + _encode(payload))
    chunk = (struct.pack(">I", len(chunk_data)) + b"iTXt" + chunk_data
             + struct.pack(">I", zlib.crc32(b"iTXt" + chunk_data) & 0xFFFFFFFF))
    # 走到 IEND 的位置
    pos = 0
    while pos + 8 <= len(body):
        (length,) = struct.unpack(">I", body[pos:pos + 4])
        ctype = body[pos + 4:pos + 8]
        end = pos + 12 + length          # 4 len + 4 type + data + 4 crc
        if ctype == _PNG_IEND:
            return data[:len(_PNG_SIG) + pos] + chunk + body[pos:]
        pos = end
    raise ValueError("PNG 里找不到 IEND，文件可能不完整")


def _png_read(data: bytes) -> dict[str, Any] | None:
    if not data.startswith(_PNG_SIG):
        return None
    body = data[len(_PNG_SIG):]
    pos = 0
    while pos + 8 <= len(body):
        (length,) = struct.unpack(">I", body[pos:pos + 4])
        ctype = body[pos + 4:pos + 8]
        chunk_data = body[pos + 8:pos + 8 + length]
        if ctype in (b"iTXt", b"tEXt"):
            # 取最后一个 \0 之后的内容；iTXt 前面还有 comp/lang 等字段，
            # 但我们只关心 "解出来能不能是合法 JSON"，所以直接扫所有分段。
            for part in chunk_data.split(b"\x00"):
                got = _decode(part)
                if got:
                    return got
        if ctype == _PNG_IEND:
            break
        pos += 12 + length
    return None


def _png_strip(data: bytes) -> bytes:
    """摘掉之前写入的文本 chunk，还原成原始字节。

    幂等的关键：``content_id`` 必须对**原始内容**算。不剥就重打，第二次算的是
    "原文 + 第一个标记"的哈希 → 同一文件每次打标都得到新编号，追溯链断掉。
    """
    if not data.startswith(_PNG_SIG):
        raise ValueError("不是 PNG（签名不符）")
    body = data[len(_PNG_SIG):]
    out = bytearray(_PNG_SIG)
    pos = 0
    while pos + 8 <= len(body):
        (length,) = struct.unpack(">I", body[pos:pos + 4])
        ctype = body[pos + 4:pos + 8]
        end = min(len(body), pos + 12 + length)
        if ctype in (b"iTXt", b"tEXt"):
            chunk_data = body[pos + 8:pos + 8 + length]
            if any(_decode(part) for part in chunk_data.split(b"\x00")):
                pos = end
                continue
        out += body[pos:end]
        pos = end
    return bytes(out)


# ---------------------------------------------------------------- JPEG

def _jpeg_insert(data: bytes, payload: dict[str, Any]) -> bytes:
    """在 SOI 之后插 COM(0xFFFE) 段。

    COM 段的长度字段含自身 2 字节，故上限 65535；超长直接报错而不是截断
    （截断会写出非法 JSON，读回时变成"没有标识"）。
    """
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("不是 JPEG（缺 SOI）")
    body = _encode(payload)
    seg_len = len(body) + 2
    if seg_len > 0xFFFF:
        raise ValueError(f"JPEG COM 段过长（{seg_len} 字节，上限 65535）")
    seg = b"\xff\xfe" + struct.pack(">H", seg_len) + body
    return data[:2] + seg + data[2:]


def _jpeg_read(data: bytes) -> dict[str, Any] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break                       # 走到压缩数据里了，说明没有 COM
        marker = data[pos + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        (length,) = struct.unpack(">H", data[pos + 2:pos + 4])
        seg = data[pos + 4:pos + 2 + length]
        if marker == 0xFE:
            got = _decode(seg)
            if got:
                return got
        if marker == 0xDA:              # SOS 之后是熵编码数据，别再扫
            break
        pos += 2 + length
    return None


def _jpeg_strip(data: bytes) -> bytes:
    """摘掉之前写入的 COM 段（只摘能解成我们 payload 的那些，别人的注释不动）。"""
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("不是 JPEG（缺 SOI）")
    out = bytearray(data[:2])
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            out += data[pos:]           # 进了熵编码区，原样收尾
            return bytes(out)
        marker = data[pos + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            out += data[pos:pos + 2]
            pos += 2
            continue
        (length,) = struct.unpack(">H", data[pos + 2:pos + 4])
        end = pos + 2 + length
        if end > len(data):
            out += data[pos:]
            return bytes(out)
        if marker == 0xFE and _decode(data[pos + 4:end]):
            pos = end
            continue
        out += data[pos:end]
        pos = end
        if marker == 0xDA:              # SOS 之后是熵编码数据
            out += data[pos:]
            return bytes(out)
    out += data[pos:]
    return bytes(out)


# ---------------------------------------------------------------- WAV

def _wav_chunks(data: bytes):
    """遍历 RIFF chunk，产出 (id, data_offset, size, total)。"""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("不是 WAV（缺 RIFF/WAVE 头）")
    pos = 12
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        (size,) = struct.unpack("<I", data[pos + 4:pos + 8])
        total = 8 + size + (size & 1)   # chunk 按偶数字节对齐
        yield cid, pos + 8, size, total
        pos += total


def _wav_insert(data: bytes, payload: dict[str, Any]) -> bytes:
    """追加 LIST/INFO chunk 并修正 RIFF size。

    必须修 RIFF size：libsndfile 先读 size 再游走 chunk，写小了会把我们刚加的
    chunk 判为"文件尾垃圾"直接忽略——元数据写了但读不到。
    """
    list(_wav_chunks(data))             # 先校验结构
    body = _encode(payload)
    sub = b"ICMT" + struct.pack("<I", len(body)) + body
    if len(body) & 1:
        sub += b"\x00"
    info = b"INFO" + sub
    chunk = b"LIST" + struct.pack("<I", len(info)) + info
    out = data + chunk
    # RIFF size = 文件总长 - 8
    return out[:4] + struct.pack("<I", len(out) - 8) + out[8:]


def _wav_read(data: bytes) -> dict[str, Any] | None:
    try:
        chunks = list(_wav_chunks(data))
    except ValueError:
        return None
    for cid, off, size, _total in chunks:
        if cid != b"LIST" or data[off:off + 4] != b"INFO":
            continue
        p = off + 4
        end = off + size
        while p + 8 <= end:
            sid = data[p:p + 4]
            (ssz,) = struct.unpack("<I", data[p + 4:p + 8])
            if sid == b"ICMT":
                got = _decode(data[p + 8:p + 8 + ssz])
                if got:
                    return got
            p += 8 + ssz + (ssz & 1)
    return None


def _drop_icmt(info: bytes) -> bytes | None:
    """从 INFO 里摘掉我们的 ICMT 子块；若只剩空壳返回 None（整个 LIST 该丢）。"""
    rest = bytearray()
    p = 4                                # 跳过 "INFO"
    while p + 8 <= len(info):
        sid = info[p:p + 4]
        (ssz,) = struct.unpack("<I", info[p + 4:p + 8])
        end = p + 8 + ssz
        if end > len(info):
            break
        if not (sid == b"ICMT" and _decode(info[p + 8:end])):
            rest += info[p:end]
            if ssz & 1:
                rest += b"\x00"
        p = end + (ssz & 1)
    return b"INFO" + bytes(rest) if rest else None


def _wav_strip(data: bytes) -> bytes:
    """摘掉之前追加的 LIST/INFO（只摘含我们 ICMT 的；别人的 IART/ISFT 保留）。"""
    chunks = list(_wav_chunks(data))
    out = bytearray(data[:12])
    for cid, off, size, total in chunks:
        chunk = data[off - 8:off - 8 + total]
        if cid == b"LIST" and data[off:off + 4] == b"INFO":
            # 传整段 payload（含 "INFO" 四字节）——_drop_icmt 从 p=4 开始走子块。
            # 踩过：传 data[off+4:] 会让它把 'IART' 的 4 字节长度当成子块 id，
            # 走到 break → rest 空 → 返回 None → 整块 LIST 被当"只剩空壳"丢掉，
            # 用户原有的 IART/ISFT 一起没了。
            kept = _drop_icmt(data[off:off + size])
            if kept is None:
                continue
            chunk = b"LIST" + struct.pack("<I", len(kept)) + kept
            if len(kept) & 1:
                chunk += b"\x00"
        out += chunk
    if len(out) < 12:
        return data
    return bytes(out[:4] + struct.pack("<I", len(out) - 8) + out[8:])


# ---------------------------------------------------------------- MP4 / MOV

def _iter_boxes(data: bytes, start: int = 0, end: int | None = None):
    """遍历一层 box，产出 (type, box_offset, total_size)。支持 64 位 largesize。"""
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        (size,) = struct.unpack(">I", data[pos:pos + 4])
        btype = data[pos + 4:pos + 8]
        header = 8
        if size == 1:                    # 64 位 largesize
            if pos + 16 > end:
                return
            (size,) = struct.unpack(">Q", data[pos + 8:pos + 16])
            header = 16
        elif size == 0:                  # 延伸到文件尾
            size = end - pos
        if size < header or pos + size > end:
            return                       # 结构破损，停止
        yield btype, pos, size
        pos += size


def _mp4_insert(data: bytes, payload: dict[str, Any]) -> bytes:
    """在文件尾追加顶层 uuid box。

    为什么不用 moov/udta：moov 在 mdat 之前时，插入会把 mdat 往后推，而
    stco/co64 里存的是绝对偏移 → 全片花屏。追加未知顶层 box 没有这个问题
    （ISO/IEC 14496-12 允许，播放器跳过不认识的 box）。
    """
    if len(data) < 12 or data[4:8] not in (b"ftyp", b"styp", b"moov", b"free",
                                           b"skip", b"wide", b"mdat"):
        raise ValueError("不是 MP4/MOV（找不到合法顶层 box 头）")
    body = _encode(payload)
    box = (struct.pack(">I", 8 + 16 + len(body)) + b"uuid" + _LABEL_UUID + body)
    return data + box


def _mp4_strip(data: bytes) -> bytes:
    """重建顶层 box 序列，丢掉所有我们的标识 box。

    重打标识时先剥后加，保证 content_id 是对**原始内容**算的——否则同一文件
    打两次会得到两个不同的编号，追溯就断了。
    """
    out = bytearray()
    for btype, off, size in _iter_boxes(data):
        if btype == b"uuid" and data[off + 8:off + 24] == _LABEL_UUID:
            continue
        out += data[off:off + size]
    return bytes(out) if out else data


def _mp4_read(data: bytes) -> dict[str, Any] | None:
    try:
        for btype, off, size in _iter_boxes(data):
            if btype == b"uuid" and data[off + 8:off + 24] == _LABEL_UUID:
                got = _decode(data[off + 24:off + size])
                if got:
                    return got
    except (struct.error, IndexError):
        return None
    return None


# ================================================================ 统一入口

_MP4_EXT = {".mp4", ".mov", ".m4v", ".m4a"}


def _kind_of(path: Path) -> str:
    """按魔数判容器，扩展名只做兜底。

    为什么不信扩展名：本轮就踩过 —— 一个叫 ``wav2lip.pth`` 的文件里装的是
    SharePoint 的 HTML 登录页。按扩展名分发会把垃圾写进"图"里还报成功。
    """
    head = path.read_bytes()[:16]
    if head.startswith(_PNG_SIG):
        return "png"
    if head.startswith(b"\xff\xd8"):
        return "jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if len(head) >= 8 and head[4:8] in (b"ftyp", b"moov", b"mdat", b"styp"):
        return "mp4"
    suffix = path.suffix.lower()
    if suffix == ".png":
        return "png"
    if suffix in (".jpg", ".jpeg"):
        return "jpeg"
    if suffix == ".wav":
        return "wav"
    if suffix in _MP4_EXT:
        return "mp4"
    raise ValueError(f"不支持的容器：{path.name}（支持 png / jpg / wav / mp4）")


def stamp(path: str | Path, *, label: str = DEFAULT_LABEL_TEXT,
          provider: str = DEFAULT_PROVIDER, persona_id: str = "",
          note: str = "") -> dict[str, Any]:
    """就地把隐式标识写入文件，返回写入的 payload。

    幂等：重复调用不会叠加多份，``content_id`` 始终针对原始内容。
    """
    p = Path(path)
    data = p.read_bytes()
    kind = _kind_of(p)

    base = data
    if kind == "png":
        base = _png_strip(data)
    elif kind == "jpeg":
        base = _jpeg_strip(data)
    elif kind == "wav":
        base = _wav_strip(data)
    else:
        base = _mp4_strip(data)

    payload = build_payload(label=label, provider=provider,
                            persona_id=persona_id, note=note,
                            content_id=_sha256(base))

    if kind == "png":
        out = _png_insert(base, payload)
    elif kind == "jpeg":
        out = _jpeg_insert(base, payload)
    elif kind == "wav":
        out = _wav_insert(base, payload)
    else:
        out = _mp4_insert(base, payload)

    p.write_bytes(out)
    return payload


def read(path: str | Path) -> dict[str, Any] | None:
    """读回隐式标识；没有则返回 None（不抛错——"没有标识"本身是要检测的状态）。"""
    p = Path(path)
    data = p.read_bytes()
    try:
        kind = _kind_of(p)
    except ValueError:
        return None
    if kind == "png":
        return _png_read(data)
    if kind == "jpeg":
        return _jpeg_read(data)
    if kind == "wav":
        return _wav_read(data)
    return _mp4_read(data)


def verify(path: str | Path) -> tuple[bool, str]:
    """验收：文件是否带完整隐式标识。

    完整性 = 有 spec + kind=AIGC + provider 非空 + content_id 非空。
    只有 spec 不算——那是"打了个空壳"。
    """
    meta = read(path)
    if not meta:
        return False, "文件里没有 AI 标识元数据"
    missing = [k for k in ("kind", "provider", "content_id") if not meta.get(k)]
    if missing:
        return False, f"标识元数据缺字段 {missing}"
    if meta.get("kind") != CONTENT_KIND:
        return False, f"kind 应为 {CONTENT_KIND}，实际 {meta.get('kind')!r}"
    return True, f"已标识（content_id={meta['content_id'][:19]}…）"
