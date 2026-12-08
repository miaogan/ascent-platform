"""形象素材来源（N1 人格创建向导 · 第②步「形象」）。

职责只有三件：
  1. ``search_art()``      去外部检索服务找「已有 IP 角色」的原型图；
  2. 候选图落盘 + 来源/授权标记持久化（``save_candidate`` / ``read_art_meta``）；
  3. 只放行「可商用或明确授权」的素材（§8.1 版权口径）。

不负责生图（见 ``libs/image_gen.py``），不负责构图检查（见
``libs/portrait_check.py``）。所有网络函数都**不抛异常**：服务没配、超时、
无结果时返回 ``ok=False`` + ``reason``，让向导能降级到「AI 生图 / 上传」。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

log = __import__("logging").getLogger("art_source")

CANDIDATE_DIR = "art_candidates"
CANDIDATE_META = "meta.json"
ART_META = "art_meta.json"

MAX_BYTES = 8 * 1024 * 1024          # 单张上限 8MB，和 /persona/{id}/art 一致
DEFAULT_TIMEOUT = 8.0
MAX_CANDIDATES = 40                  # 每人最多留 40 张候选，超出删最旧的

# 这些授权都允许商用（署名/相同方式共享不影响商用）
_COMMERCIAL_LICENSES = {
    "cc0", "public-domain", "publicdomain", "pd", "cc-by", "cc-by-sa",
    "commercial", "authorized", "授权", "可商用",
}

_MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}


def sniff_image(data: bytes) -> str | None:
    """按 magic bytes 认图片格式（不信文件名 / Content-Type）。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def _host(url: str) -> str:
    m = re.match(r"^https?://([^/]+)", (url or "").strip(), re.I)
    return m.group(1) if m else ""


def _norm_license(text: str) -> str:
    return re.sub(r"[\s_]+", "-", (text or "").strip().lower())


def _allowed(item: dict[str, Any]) -> bool:
    """可商用 or 明确授权才放行；未标注的第三方素材一律丢掉。"""
    if item.get("commercial_ok") is True:
        return True
    lic = _norm_license(str(item.get("license") or ""))
    return lic in _COMMERCIAL_LICENSES


def search_art(query: str, limit: int = 6, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """检索「已有 IP 角色」原型候选。

    外部服务通过 ``LDT_ART_SEARCH_URL`` 配置（POST JSON：
    ``{query, limit, license}`` → ``{results: [...]}``），可选
    ``LDT_ART_SEARCH_KEY`` 作 Bearer 令牌。未配置时返回 ok=False，
    这是**预期状态**——向导会引导用户走 AI 生图或上传。
    """
    q = (query or "").strip()
    base = {"query": q, "candidates": [], "provider": ""}
    if not q:
        return {**base, "ok": False, "reason": "检索词为空"}
    url = os.getenv("LDT_ART_SEARCH_URL", "").strip()
    if not url:
        return {**base, "ok": False,
                "reason": "未配置网络检索服务（LDT_ART_SEARCH_URL），可改用 AI 生图或本地上传"}

    limit = max(1, min(int(limit or 6), 8))
    body = json.dumps({"query": q, "limit": limit, "license": "commercial"}).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "ldt-art-source/1.0"}
    key = os.getenv("LDT_ART_SEARCH_KEY", "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310
            parsed = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace"))
    except Exception as e:                                              # noqa: BLE001
        log.warning("art search 失败: %s", e)
        return {**base, "ok": False, "provider": _host(url), "reason": f"检索服务不可用：{e}"}

    items = parsed.get("results") if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        items = parsed.get("items") if isinstance(parsed, dict) else []
    out: list[dict[str, Any]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        image_url = str(it.get("image_url") or it.get("url") or it.get("thumb_url") or "").strip()
        if not image_url:
            continue
        if not _allowed(it):
            continue                     # 版权口径：不可商用/未授权的直接丢弃
        out.append({
            "title": str(it.get("title") or "").strip() or "未命名素材",
            "image_url": image_url,
            "page_url": str(it.get("page_url") or "").strip(),
            "source": str(it.get("source") or "").strip() or _host(image_url),
            "license": str(it.get("license") or "未标注").strip(),
            "commercial_ok": True,
        })
        if len(out) >= limit:
            break
    return {"query": q, "candidates": out, "ok": True, "provider": _host(url),
            "reason": "" if out else "没有找到可商用/明确授权的素材，可改用 AI 生图"}


def fetch_image(url: str, timeout: float = DEFAULT_TIMEOUT, max_bytes: int = MAX_BYTES) -> bytes:
    """下载候选图并校验格式/大小；失败抛异常（由调用方记进 skipped）。"""
    if not re.match(r"^https?://", (url or "").strip(), re.I):
        raise ValueError("候选图地址必须是 http(s)")
    req = urllib.request.Request(url, headers={"User-Agent": "ldt-art-source/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:          # noqa: S310
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("图片超过 8MB")
    if sniff_image(data) is None:
        raise ValueError("不是支持的图片格式（png/jpg/webp/gif）")
    return data


# ---------------------------------------------------------------- 候选落盘

def _cand_dir(folder: Path) -> Path:
    return Path(folder) / CANDIDATE_DIR


def _meta_path(folder: Path) -> Path:
    return _cand_dir(folder) / CANDIDATE_META


def _load_meta(folder: Path) -> dict[str, dict[str, Any]]:
    p = _meta_path(folder)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:                                                   # noqa: BLE001
        return {}


def _save_meta(folder: Path, meta: dict[str, dict[str, Any]]) -> None:
    p = _meta_path(folder)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def to_public(persona_id: str, rec: dict[str, Any]) -> dict[str, Any]:
    cid = rec.get("candidate_id", "")
    return {
        "candidate_id": cid,
        "preview_url": f"/persona/{persona_id}/art/candidates/{cid}",
        "content_type": rec.get("content_type", ""),
        "bytes": rec.get("bytes", 0),
        "title": rec.get("title", ""),
        "source": rec.get("source", ""),
        "source_url": rec.get("source_url", ""),
        "license": rec.get("license", ""),
        "commercial_ok": bool(rec.get("commercial_ok", False)),
        "ai_generated": bool(rec.get("ai_generated", False)),
        "origin": rec.get("origin", ""),
        "created_ms": rec.get("created_ms", 0),
    }


def save_candidate(persona_id: str, folder: Path, data: bytes,
                   meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """把一张候选图存进 ``<persona>/art_candidates/`` 并登记来源标记。"""
    ext = sniff_image(data)
    if ext is None:
        raise ValueError("不是支持的图片格式（png/jpg/webp/gif）")
    if len(data) > MAX_BYTES:
        raise ValueError("图片超过 8MB")
    cdir = _cand_dir(folder)
    cdir.mkdir(parents=True, exist_ok=True)
    cid = uuid.uuid4().hex[:12]
    (cdir / f"{cid}.{ext}").write_bytes(data)

    rec = {
        "candidate_id": cid,
        "file": f"{cid}.{ext}",
        "content_type": _MIME.get(ext, "application/octet-stream"),
        "bytes": len(data),
        "created_ms": int(time.time() * 1000),
        **(meta or {}),
    }
    all_meta = _load_meta(folder)
    all_meta[cid] = rec
    # 只留最近 MAX_CANDIDATES 张，避免候选目录无限膨胀
    if len(all_meta) > MAX_CANDIDATES:
        for stale in sorted(all_meta, key=lambda k: all_meta[k].get("created_ms", 0))[:-MAX_CANDIDATES]:
            try:
                (cdir / str(all_meta[stale].get("file", ""))).unlink(missing_ok=True)
            except OSError:
                pass
            all_meta.pop(stale, None)
    _save_meta(folder, all_meta)
    return to_public(persona_id, rec)


def list_candidates(persona_id: str, folder: Path) -> list[dict[str, Any]]:
    recs = _load_meta(folder).values()
    return [to_public(persona_id, r) for r in
            sorted(recs, key=lambda x: x.get("created_ms", 0), reverse=True)]


def get_candidate(folder: Path, candidate_id: str) -> tuple[Path, dict[str, Any]] | None:
    rec = _load_meta(folder).get(candidate_id or "")
    if not rec:
        return None
    path = _cand_dir(folder) / str(rec.get("file", ""))
    if not path.is_file():
        return None
    return path, rec


# ---------------------------------------------------------------- 已选定立绘的来源标记

def save_art_meta(folder: Path, meta: dict[str, Any]) -> None:
    p = Path(folder) / ART_META
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def read_art_meta(folder: Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(folder) / ART_META).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:                                                   # noqa: BLE001
        return {}
