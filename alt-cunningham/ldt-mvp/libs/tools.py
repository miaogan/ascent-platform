"""工具实现：file.read / file.write / network.search / calendar。

这些是 ToolGateway 注册表中已声明但 handler=None 的四个工具——现在填上。

安全约束（与 BlackICE 对齐）
---------------------------
1. **file.write** 强制写入根目录白名单（默认工作区 data/ 下），超出一律拒绝
2. **network.search** 默认关闭（BlackICE allow_network=False）；且 urllib SSL 校验
3. 所有 handler 捕获异常返回 "工具出错: XXX"，不让 Cortex 崩
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------- 白名单
DEFAULT_WORKSPACE = Path(__file__).resolve().parents[1]    # ldt-mvp/ldt-mvp/
DEFAULT_ALLOWED_ROOTS = (
    DEFAULT_WORKSPACE / "data",
    DEFAULT_WORKSPACE / "reports",
    DEFAULT_WORKSPACE / "logs",
)


def _resolve_safe_path(path: str | Path, *, allowed_roots: tuple[Path, ...]) -> Path:
    """解析路径并确保在白名单根目录下。超出抛 PermissionError。

    相对路径一律解析到**第一个允许的根目录**下（而不是 cwd），这样 "sub/file.txt"
    在 allow_root=(/tmp/safe,) 下会解析成 /tmp/safe/sub/file.txt。
    """
    p = Path(path).expanduser()
    if not p.is_absolute():
        # 相对路径：挂到第一个允许根下
        p = allowed_roots[0] / p
    p = p.resolve()
    ok = any(str(p).startswith(str(root.resolve())) for root in allowed_roots)
    if not ok:
        raise PermissionError(f"路径 {p} 不在允许的根目录 {[str(r) for r in allowed_roots]} 内")
    return p


# ---------------------------------------------------------------- file.read
def file_read(path: str, *, allowed_roots: tuple[Path, ...] | None = None,
              max_bytes: int = 256 * 1024) -> dict[str, Any]:
    """安全读文件。纯文本返回 content，二进制返回 base64。

    args: path  相对/绝对路径
          max_bytes  最大读取字节数（默认 256KB，防止把大文件塞爆 Cortex 上下文）
    """
    roots = allowed_roots or DEFAULT_ALLOWED_ROOTS
    try:
        safe_path = _resolve_safe_path(path, allowed_roots=roots)
    except PermissionError as e:
        return {"error": str(e), "path": path}
    if not safe_path.exists():
        return {"error": f"文件不存在: {safe_path}", "path": str(safe_path)}
    if safe_path.is_dir():
        return {"error": f"是目录不是文件: {safe_path}", "path": str(safe_path)}

    try:
        size = safe_path.stat().st_size
        with safe_path.open("rb") as f:
            raw = f.read(max_bytes + 1)
        truncated = len(raw) > max_bytes
        if truncated:
            raw = raw[:max_bytes]

        # 尝试 UTF-8 解码，失败则 base64
        try:
            text = raw.decode("utf-8")
            return {
                "path": str(safe_path),
                "size_bytes": size,
                "truncated": truncated,
                "content": text,
            }
        except UnicodeDecodeError:
            import base64
            return {
                "path": str(safe_path),
                "size_bytes": size,
                "truncated": truncated,
                "content_b64": base64.b64encode(raw).decode("ascii"),
                "mime_guess": "binary",
            }
    except Exception as e:           # noqa: BLE001
        return {"error": f"读文件失败: {e}", "path": str(safe_path)}


# ---------------------------------------------------------------- file.write
def file_write(path: str, content: str, *,
               allowed_roots: tuple[Path, ...] | None = None,
               append: bool = False) -> dict[str, Any]:
    """安全写文件。强制 UTF-8，强制在白名单根目录下。"""
    roots = allowed_roots or DEFAULT_ALLOWED_ROOTS
    try:
        safe_path = _resolve_safe_path(path, allowed_roots=roots)
    except PermissionError as e:
        return {"error": str(e), "path": path}

    try:
        safe_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with safe_path.open(mode, encoding="utf-8") as f:
            n = f.write(content)
        return {
            "path": str(safe_path),
            "mode": "append" if append else "overwrite",
            "bytes_written": n,
        }
    except Exception as e:           # noqa: BLE001
        return {"error": f"写文件失败: {e}", "path": str(safe_path)}


# ---------------------------------------------------------------- network.search（可选，默认关闭）
def network_search(query: str, *, max_results: int = 5,
                   timeout_s: float = 5.0,
                   jina_key: str | None = None) -> dict[str, Any]:
    """联网搜索。零依赖 urllib，用 Jina Search 免费 API 做源（比 DuckDuckGo 稳定）。

    默认关闭（BlackICE allow_network=False），需要显式打开。
    返回简化结果列表：title / url / snippet。
    """
    if not query or not query.strip():
        return {"error": "query 不能为空"}

    url = f"https://s.jina.ai/{urllib.parse.quote(query.strip())}"
    headers = {
        "Accept": "application/json",
        "User-Agent": "ldt-mvp-cortex/0.1",
    }
    if jina_key:
        headers["Authorization"] = f"Bearer {jina_key}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except Exception as e:            # noqa: BLE001
        return {"error": f"联网搜索失败: {e}", "query": query}

    results: list[dict[str, str]] = []
    try:
        data = json.loads(body)
        for item in data[:max_results]:
            results.append({
                "title": str(item.get("title", "")).strip(),
                "url": str(item.get("url", "")),
                "snippet": str(item.get("content", item.get("description", ""))).strip()[:300],
            })
    except (json.JSONDecodeError, TypeError, KeyError):
        return {"error": f"搜索结果解析失败", "query": query, "raw_preview": body[:200]}

    return {"query": query, "count": len(results), "results": results}


# ---------------------------------------------------------------- calendar（占位：返回当前时间/简单计算）
def calendar_now(timezone: str | None = None) -> dict[str, Any]:
    """返回当前时间。纯本地，零网络。timezone 参数保留给后续扩展。"""
    ts = time.time()
    return {
        "now_unix": int(ts),
        "now_local": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)),
        "timezone": timezone or "local",
        "ts_ns": int(ts * 1e9),
    }


def calendar_diff(hours: int = 0, minutes: int = 0) -> dict[str, Any]:
    """返回 +/- hours/minutes 后的时间（用于 "3 小时后提醒我" 这种计算）。"""
    offset_s = hours * 3600 + minutes * 60
    ts = time.time() + offset_s
    return {
        "target_unix": int(ts),
        "target_local": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)),
        "offset_h": hours + minutes / 60.0,
    }


# ---------------------------------------------------------------- 注册到 ToolGateway 的便捷工厂
def make_tool_handlers(
    *,
    allowed_roots: tuple[Path, ...] | None = None,
    allow_network: bool = False,
    jina_key: str | None = None,
) -> dict[str, Any]:
    """返回 handler 字典——调用方（ToolGateway 构造时）直接注册即可。

    file.* 永远可用。network.* 仅在 allow_network=True 时才有真正的 handler，
    否则返回一个 stub（明确告知 "network 未打开"）。
    """
    roots = allowed_roots

    def _file_read(path: str, max_bytes: int = 262144):
        return file_read(path, allowed_roots=roots, max_bytes=max_bytes)

    def _file_write(path: str, content: str, append: bool = False):
        return file_write(path, content, allowed_roots=roots, append=append)

    def _network_stub(query: str, max_results: int = 5):
        return {
            "error": "network_search 未打开（BlackICE allow_network=False）。"
                     "需要显式设置 allow_network=True 或加网络信任。",
            "query": query,
        }

    handlers: dict[str, Any] = {
        "file.read": _file_read,
        "file.write": _file_write,
        "calendar.now": calendar_now,
        "calendar.diff": calendar_diff,
    }

    if allow_network:
        def _network_search(query: str, max_results: int = 5):
            return network_search(query, max_results=max_results, jina_key=jina_key)
        handlers["network.search"] = _network_search
    else:
        handlers["network.search"] = _network_stub

    return handlers
