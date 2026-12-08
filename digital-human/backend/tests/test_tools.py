"""工具层测试：file.read / file.write / network.search(stub) / calendar。"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import pytest

from libs.tools import (
    DEFAULT_ALLOWED_ROOTS,
    _resolve_safe_path,
    calendar_diff,
    calendar_now,
    file_read,
    file_write,
    make_tool_handlers,
    network_search,
)


# ============================================================ Safe Path
class TestSafePath:
    def test_inside_allowed(self, tmp_path):
        allowed = (tmp_path,)
        # 相对路径挂到 allowed root 下
        p = _resolve_safe_path("sub/file.txt", allowed_roots=allowed)
        assert str(tmp_path) in str(p)
        assert "sub" in str(p)
        assert "file.txt" in str(p)

    def test_outside_blocked(self, tmp_path):
        allowed = (tmp_path,)
        with pytest.raises(PermissionError):
            _resolve_safe_path("/etc/passwd", allowed_roots=allowed)

    def test_traversal_blocked(self, tmp_path):
        allowed = (tmp_path,)
        with pytest.raises(PermissionError):
            _resolve_safe_path("../../etc/passwd", allowed_roots=allowed)

    def test_multiple_roots(self, tmp_path):
        a = tmp_path / "a"; a.mkdir()
        b = tmp_path / "b"; b.mkdir()
        allowed = (a, b)
        p = _resolve_safe_path("x.txt", allowed_roots=allowed)
        # 相对路径挂到第一个允许根下
        assert str(a) in str(p)


# ============================================================ file.read
class TestFileRead:
    def test_read_ok(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        f = safe_root / "hello.txt"
        # newline="" 关掉写入时的换行翻译：Windows 上 write_text 默认会把 \n
        # 改写成 \r\n，于是断言 "Hello World\nSecond line" 永远不符——
        # 那是平台差异，不是 file_read 的 bug。
        f.write_text("Hello World\nSecond line", newline="")

        result = file_read(str(f), allowed_roots=(safe_root,))
        assert result["path"] == str(f.resolve())
        assert result["content"] == "Hello World\nSecond line"
        assert result["size_bytes"] == len(f.read_bytes())
        assert not result.get("truncated", False)

    def test_read_outside_blocked(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        result = file_read("/etc/passwd", allowed_roots=(safe_root,))
        assert "error" in result

    def test_read_nonexistent(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        result = file_read(str(safe_root / "nope.txt"), allowed_roots=(safe_root,))
        assert "不存在" in result["error"]

    def test_read_dir_not_file(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        result = file_read(str(safe_root), allowed_roots=(safe_root,))
        assert "目录" in result["error"]

    def test_truncation(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        f = safe_root / "big.txt"
        f.write_text("x" * 10000)

        result = file_read(str(f), allowed_roots=(safe_root,), max_bytes=100)
        assert result["truncated"] is True
        assert len(result["content"]) == 100

    def test_binary_gives_base64(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        f = safe_root / "bin.dat"
        f.write_bytes(b"\x00\x01\x02\xff\xfe\xfd")

        result = file_read(str(f), allowed_roots=(safe_root,))
        assert result.get("content_b64")
        assert result["mime_guess"] == "binary"


# ============================================================ file.write
class TestFileWrite:
    def test_write_ok(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()

        result = file_write(str(safe_root / "out.txt"), "hello", allowed_roots=(safe_root,))
        assert result["bytes_written"] == 5
        assert (safe_root / "out.txt").read_text() == "hello"

    def test_write_outside_blocked(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        result = file_write("/tmp/evil.txt", "xx", allowed_roots=(safe_root,))
        assert "error" in result
        assert not Path("/tmp/evil.txt").exists()

    def test_write_creates_parent_dirs(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        result = file_write(str(safe_root / "a" / "b" / "c.txt"), "deep",
                            allowed_roots=(safe_root,))
        assert "error" not in result
        assert (safe_root / "a" / "b" / "c.txt").read_text() == "deep"

    def test_append(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        file_write(str(safe_root / "log.txt"), "a", allowed_roots=(safe_root,))
        file_write(str(safe_root / "log.txt"), "b", allowed_roots=(safe_root,), append=True)
        assert (safe_root / "log.txt").read_text() == "ab"


# ============================================================ network.search 默认真联网（sandbox egress 可能失败）
class TestNetwork:
    def test_direct_network_search_empty_query(self):
        """直接调用 network_search 会真联网——空查询必然报错。"""
        r = network_search("")
        assert "error" in r

    def test_stub_factory_handles_net(self):
        """make_tool_handlers(allow_network=False) 返回 stub。"""
        h = make_tool_handlers(allow_network=False)
        r = h["network.search"]("anything")
        assert "error" in r
        assert "未打开" in r["error"]


# ============================================================ calendar
class TestCalendar:
    def test_now(self):
        r = calendar_now()
        assert "now_local" in r
        assert "now_unix" in r
        assert isinstance(r["ts_ns"], int)
        assert r["now_unix"] > int(time.time()) - 1

    def test_diff(self):
        r = calendar_diff(hours=1, minutes=30)
        assert "target_local" in r
        assert abs(r["offset_h"] - 1.5) < 0.001


# ============================================================ make_tool_handlers 工厂
class TestFactory:
    def test_all_handlers_returned(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        h = make_tool_handlers(allowed_roots=(safe_root,), allow_network=False)
        assert "file.read" in h
        assert "file.write" in h
        assert "network.search" in h
        assert "calendar.now" in h
        assert "calendar.diff" in h

    def test_handlers_callable(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        h = make_tool_handlers(allowed_roots=(safe_root,), allow_network=False)
        r = h["file.write"](str(safe_root / "h.txt"), "handlers work")
        assert "error" not in r
        assert (safe_root / "h.txt").read_text() == "handlers work"

    def test_network_stub_by_default(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        h = make_tool_handlers(allowed_roots=(safe_root,), allow_network=False)
        r = h["network.search"]("anything")
        assert "error" in r

    def test_network_real_when_enabled(self, tmp_path):
        safe_root = tmp_path / "data"
        safe_root.mkdir()
        h = make_tool_handlers(allowed_roots=(safe_root,), allow_network=True)
        r = h["network.search"]("digital-human", max_results=2)
        err = r.get("error", "")
        assert "未打开" not in err


# ============================================================ 与 ToolGateway 集成
class TestIntegrationWithGateway:
    def test_gateway_can_use_real_handlers(self):
        from libs.cortex import BlackICE, ToolGateway, ToolSpec, RiskLevel, ToolCall, CortexContext

        with tempfile.TemporaryDirectory() as td:
            safe_root = Path(td)
            handlers = make_tool_handlers(allowed_roots=(safe_root,), allow_network=False)

            gateway = ToolGateway(
                BlackICE(max_risk=RiskLevel.MEDIUM, allow_network=False),
            )
            gateway.register(ToolSpec("file.read", RiskLevel.LOW, "读文件",
                                     handler=handlers["file.read"]))
            gateway.register(ToolSpec("file.write", RiskLevel.MEDIUM, "写文件",
                                     handler=handlers["file.write"]))

            ctx = CortexContext(trace_id="int-test", user_input="test")

            call_w = ToolCall(tool="file.write", args={"path": str(safe_root / "x.txt"),
                                                       "content": "hi"})
            status, result, audit = gateway.execute(call_w, ctx)
            assert status.value == "ok"
            assert "error" not in result

            call_r = ToolCall(tool="file.read", args={"path": str(safe_root / "x.txt")})
            status2, result2, _ = gateway.execute(call_r, ctx)
            assert status2.value == "ok"
            assert result2["content"] == "hi"
