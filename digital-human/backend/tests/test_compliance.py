# -*- coding: utf-8 -*-
"""AI 生成内容标识（显式 + 隐式）契约测试。

钉住四件事：
1. **显式标识**：文案/位置/不透明度可配，非法值直接报错而不是静默降级；
   空文案必须被拒——"仪表盘显示已开启、画面上什么都没有"是最坏的失败模式。
2. **隐式标识**：PNG / JPEG / WAV / MP4 四种容器都能写入并原样读回。
3. **幂等**：同一文件重复打标，字节大小不变、content_id 不变
   （content_id 必须针对原始内容，否则追溯链每次打标都断）。
4. **不破坏文件**：打标后字节结构仍合法（PNG chunk 链 / RIFF chunk 链 /
   MP4 box 链完好），strip 能还原成逐字节相同的原文。

PNG/WAV 用本文件里手工构造的最小合法容器（不依赖仓库外素材）；
JPEG 用仓库自带的零素材底图（cb6aa33 起随仓库提供）。
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs import compliance as C  # noqa: E402

PORTRAIT = ROOT / "data" / "figure" / "portrait_synthetic.jpg"


# ---------------------------------------------------------------- 最小合法容器

def _tiny_png(size: int = 4) -> bytes:
    """构造一张 size×size 的灰度 PNG（真的能被解码器读，不是空壳）。"""
    def chunk(ctype: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + ctype + data
                + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)   # 8bit 灰度
    raw = b"".join(b"\x00" + bytes([(x * 40) % 256 for x in range(size)])
                   for _ in range(size))
    return (C._PNG_SIG + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _tiny_wav(seconds: float = 0.05, sr: int = 16000) -> bytes:
    """构造一段静音 WAV（44 字节标准头 + PCM 数据）。"""
    n = int(sr * seconds)
    data = b"\x00\x00" * n
    fmt = struct.pack("<HHIIHH", 1, 1, sr, sr * 2, 2, 16)
    body = (b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"data" + struct.pack("<I", len(data)) + data)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _tiny_mp4() -> bytes:
    """构造 ftyp + moov(空) + mdat 的顶层 box 序列。

    不是能播的视频（没有 sample table），但对"顶层 box 序列"这件事是合法的——
    本组测试验的是 box 遍历/追加/剥离，不是解码。
    """
    ftyp = struct.pack(">I", 16) + b"ftyp" + b"isom" + b"\x00\x00\x02\x00"
    moov = struct.pack(">I", 8) + b"moov"
    mdat = struct.pack(">I", 16) + b"mdat" + b"\xaa" * 8
    return ftyp + moov + mdat


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


# ---------------------------------------------------------------- 显式标识

class TestLabel:
    def test_defaults_are_compliant(self):
        lab = C.AILabel()
        assert lab.text and lab.notice
        assert lab.position in C.POSITIONS
        d = lab.as_dict()
        assert d["spec"] == C.LABEL_VERSION

    @pytest.mark.parametrize("bad", [{"text": "   "}, {"position": "middle"},
                                     {"opacity": 0.0}, {"opacity": 1.5}])
    def test_bad_values_rejected(self, bad):
        with pytest.raises(ValueError):
            C.AILabel(**bad)

    def test_svg_contains_text_and_escapes(self):
        lab = C.AILabel(text="AI 生成 · <虚拟> & 形象")
        svg = C.label_svg(lab)
        assert svg.startswith("<svg")
        assert "&lt;虚拟&gt;" in svg and "&amp;" in svg
        # 转义后不能再出现裸 < >，否则 SVG 直接解析失败（角标整块不显示）
        body = svg[svg.index(">") + 1:]
        assert "<虚拟>" not in body

    def test_svg_notice_is_title(self):
        lab = C.AILabel(notice="这是完整披露语")
        assert "<title>这是完整披露语</title>" in C.label_svg(lab)


# ---------------------------------------------------------------- 隐式标识

class TestPng:
    def test_stamp_and_read(self, tmp_path):
        p = _write(tmp_path, "a.png", _tiny_png())
        assert C.read(p) is None
        meta = C.stamp(p, persona_id="sena", note="t")
        assert meta["kind"] == C.CONTENT_KIND
        assert meta["persona_id"] == "sena"
        got = C.read(p)
        assert got == meta

    def test_idempotent(self, tmp_path):
        p = _write(tmp_path, "a.png", _tiny_png())
        m1 = C.stamp(p, note="t")
        s1 = p.stat().st_size
        m2 = C.stamp(p, note="t")
        m3 = C.stamp(p, note="t")
        assert p.stat().st_size == s1
        assert m1["content_id"] == m2["content_id"] == m3["content_id"]

    def test_strip_restores_original_bytes(self, tmp_path):
        original = _tiny_png()
        p = _write(tmp_path, "a.png", original)
        C.stamp(p, note="t")
        assert C._png_strip(p.read_bytes()) == original
        # 剥掉后仍是合法 PNG：chunk 链能一路走到 IEND
        assert C._png_read(p.read_bytes()) is not None

    def test_keeps_foreign_text_chunk(self, tmp_path):
        """别人的 tEXt（作者/软件名）不能被顺手删掉。"""
        def chunk(ctype: bytes, data: bytes) -> bytes:
            return (struct.pack(">I", len(data)) + ctype + data
                    + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF))
        png = _tiny_png()
        # 在 IEND 前插一个第三方 tEXt
        iend_at = png.rindex(b"\x00\x00\x00\x00IEND")
        foreign = chunk(b"tEXt", b"Author\x00someone")
        p = _write(tmp_path, "a.png", png[:iend_at] + foreign + png[iend_at:])
        C.stamp(p, note="t")
        assert b"someone" in p.read_bytes()


class TestJpeg:
    def test_stamp_and_read(self, tmp_path):
        if not PORTRAIT.exists():
            pytest.skip("仓库未提供零素材底图")
        p = _write(tmp_path, "a.jpg", PORTRAIT.read_bytes())
        assert C.read(p) is None
        C.stamp(p, note="t")
        assert C.read(p)["kind"] == C.CONTENT_KIND
        # SOI 之后第一个段是我们的 COM
        assert p.read_bytes()[2:4] == b"\xff\xfe"

    def test_idempotent_and_strip(self, tmp_path):
        if not PORTRAIT.exists():
            pytest.skip("仓库未提供零素材底图")
        original = PORTRAIT.read_bytes()
        p = _write(tmp_path, "a.jpg", original)
        m1 = C.stamp(p, note="t")
        s1 = p.stat().st_size
        m2 = C.stamp(p, note="t")
        assert p.stat().st_size == s1
        assert m1["content_id"] == m2["content_id"]
        assert C._jpeg_strip(p.read_bytes()) == original

    def test_minimal_marker_chain(self, tmp_path):
        """SOI + APP0 + EOI 也能打标（不要求是真图片，验的是 marker 游走）。"""
        app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        jpg = b"\xff\xd8" + app0 + b"\xff\xd9"
        p = _write(tmp_path, "b.jpg", jpg)
        C.stamp(p, note="t")
        assert C.read(p)["kind"] == C.CONTENT_KIND
        assert C._jpeg_strip(p.read_bytes()) == jpg


class TestWav:
    def test_stamp_and_read(self, tmp_path):
        original = _tiny_wav()
        p = _write(tmp_path, "a.wav", original)
        C.stamp(p, note="t")
        assert C.read(p)["kind"] == C.CONTENT_KIND
        # RIFF size 必须同步更新，否则 libsndfile 按 size 截断会读不到 metadata
        (riff_size,) = struct.unpack("<I", p.read_bytes()[4:8])
        assert riff_size == p.stat().st_size - 8

    def test_idempotent_and_strip(self, tmp_path):
        original = _tiny_wav()
        p = _write(tmp_path, "a.wav", original)
        m1 = C.stamp(p, note="t")
        s1 = p.stat().st_size
        m2 = C.stamp(p, note="t")
        assert p.stat().st_size == s1
        assert m1["content_id"] == m2["content_id"]
        assert C._wav_strip(p.read_bytes()) == original

    def test_keeps_foreign_info_chunk(self, tmp_path):
        """已有的 LIST/INFO（IART 艺术家）不能被动。"""
        original = _tiny_wav()
        info = b"INFO" + b"IART" + struct.pack("<I", 4) + b"bob\x00"
        chunk = b"LIST" + struct.pack("<I", len(info)) + info
        body = original[8:] + chunk
        p = _write(tmp_path, "b.wav",
                   b"RIFF" + struct.pack("<I", len(body)) + body)
        C.stamp(p, note="t")
        raw = p.read_bytes()
        assert b"IART" in raw and b"bob" in raw
        assert C.read(p)["kind"] == C.CONTENT_KIND


class TestMp4:
    def test_stamp_and_read(self, tmp_path):
        p = _write(tmp_path, "a.mp4", _tiny_mp4())
        C.stamp(p, note="t")
        assert C.read(p)["kind"] == C.CONTENT_KIND

    def test_appended_at_tail_and_strip_restores(self, tmp_path):
        """标识必须追加在文件尾：插进 moov 会推移 mdat，stco 绝对偏移全废。"""
        original = _tiny_mp4()
        p = _write(tmp_path, "a.mp4", original)
        C.stamp(p, note="t")
        raw = p.read_bytes()
        assert raw.startswith(original)          # 原有字节一个都没动
        assert raw[len(original) + 4:len(original) + 8] == b"uuid"
        assert C._mp4_strip(raw) == original

    def test_idempotent(self, tmp_path):
        p = _write(tmp_path, "a.mp4", _tiny_mp4())
        m1 = C.stamp(p, note="t")
        s1 = p.stat().st_size
        m2 = C.stamp(p, note="t")
        assert p.stat().st_size == s1
        assert m1["content_id"] == m2["content_id"]

    def test_rejects_non_container(self, tmp_path):
        p = _write(tmp_path, "a.mp4", b"not a video at all")
        with pytest.raises(ValueError):
            C.stamp(p)


# ---------------------------------------------------------------- 验收判定

class TestVerify:
    def test_unstamped_is_false(self, tmp_path):
        p = _write(tmp_path, "a.png", _tiny_png())
        ok, why = C.verify(p)
        assert not ok and "没有" in why

    def test_stamped_is_true(self, tmp_path):
        p = _write(tmp_path, "a.png", _tiny_png())
        C.stamp(p, note="t")
        ok, why = C.verify(p)
        assert ok and "已标识" in why

    def test_incomplete_metadata_fails(self, tmp_path):
        """有 spec 但缺 provider/content_id = 打了个空壳，必须判不合规。"""
        p = _write(tmp_path, "a.png", _tiny_png())
        hollow = {"spec": C.LABEL_VERSION, "kind": C.CONTENT_KIND,
                  "label": "AI 生成", "provider": "", "content_id": ""}
        p.write_bytes(C._png_insert(_tiny_png(), hollow))
        ok, why = C.verify(p)
        assert not ok and "缺字段" in why

    def test_unsupported_file_is_none_not_crash(self, tmp_path):
        p = _write(tmp_path, "a.bin", b"\x00\x01\x02\x03" * 8)
        assert C.read(p) is None
        ok, why = C.verify(p)
        assert not ok


# ---------------------------------------------------------------- 配置 / API

class TestConfig:
    def test_defaults_enabled(self):
        from libs.config import ComplianceConfig
        c = ComplianceConfig()
        assert c.enabled is True and c.embed_metadata is True
        assert c.label_text and c.provider

    def test_empty_label_rejected_when_enabled(self):
        from libs.config import ComplianceConfig
        with pytest.raises(ValueError, match="label_text"):
            ComplianceConfig(label_text="  ")

    def test_disabled_allows_empty_label(self):
        """关掉标识是明确选择，允许空文案；但开着就不许空。"""
        from libs.config import ComplianceConfig
        assert ComplianceConfig(enabled=False, label_text="").enabled is False

    def test_empty_provider_rejected(self):
        from libs.config import ComplianceConfig
        with pytest.raises(ValueError, match="provider"):
            ComplianceConfig(provider=" ")

    def test_position_and_opacity_validated(self):
        from libs.config import ComplianceConfig
        with pytest.raises(ValueError):
            ComplianceConfig(position="center")
        with pytest.raises(ValueError):
            ComplianceConfig(opacity=2.0)


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient

    import services.api.main as api_main
    # TestClient 的来源不是 127.0.0.1，显式当本机 admin（与本地浏览器开发一致），
    # 否则 /compliance/stamp 的 user+ 门槛会 403。
    monkeypatch.setattr(api_main, "_is_local", lambda request: True)
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    with TestClient(api_main.app) as c:
        yield c


class TestApi:
    def test_ai_label(self, client):
        r = client.get("/compliance/ai-label")
        assert r.status_code == 200
        d = r.json()
        assert d["enabled"] is True
        assert d["position"] in C.POSITIONS
        assert d["svg"].startswith("<svg")

    def test_ai_label_svg(self, client):
        r = client.get("/compliance/ai-label.svg", params={"w": 400, "h": 80})
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/svg+xml")
        assert 'width="400"' in r.text and 'height="80"' in r.text

    def test_stamp_and_verify_roundtrip(self, client, tmp_path):
        rel = ROOT / "outputs" / "_cache" / "label_api_test.png"
        rel.parent.mkdir(parents=True, exist_ok=True)
        rel.write_bytes(_tiny_png())
        try:
            r = client.post("/compliance/stamp",
                            json={"path": str(rel), "persona_id": "mio", "note": "api"})
            assert r.status_code == 200, r.text
            assert r.json()["ok"] is True
            v = client.get("/compliance/verify", params={"path": str(rel)})
            assert v.status_code == 200 and v.json()["ok"] is True
            assert v.json()["metadata"]["persona_id"] == "mio"
        finally:
            rel.unlink(missing_ok=True)

    def test_stamp_rejects_path_outside_outputs(self, client):
        r = client.post("/compliance/stamp",
                        json={"path": str(ROOT / "configs" / "default.yaml")})
        assert r.status_code == 400
        assert "outputs" in r.json()["detail"]

    def test_stamp_missing_file(self, client):
        r = client.post("/compliance/stamp",
                        json={"path": "outputs/_cache/不存在.png"})
        assert r.status_code == 404
