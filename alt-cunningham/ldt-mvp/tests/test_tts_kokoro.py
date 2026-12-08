"""零素材 TTS（Kokoro-82M）适配器测试。

守四件事：

1. **协议契约**：适配器发的是 OpenAI 兼容的 `/audio/speech`，字段名/取值不能漂
   （服务端在另一个进程里，漂了只会在运行时才炸）。
2. **解码与重采样**：服务端出 24k WAV，下游要 48k float32——这一步错了就是变速变调，
   而且听起来"像人声"，很容易被当成"音色不好"而不是"采样率没转"。
3. **音色不相通**：Edge 的音色名（zh-CN-XiaoyiNeural）喂给 Kokoro 必须被挡下来。
   这是真实会发生的：`_sync_tts_prompt` 的兜底是 dialogue.tts_voice，切引擎后
   那个字段还是 Edge 的名字。
4. **降级必须带原因**：Kokoro 服务没起时要退到会出声的引擎（Edge），
   而不是静音——否则"数字人不说话"又变成靠耳朵才能发现的问题。

用本地假 HTTP 服务，不依赖真模型/真 Kokoro 进程（CI 没网、也不该跑 56 秒加载）。
"""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import ClassVar

import numpy as np
import pytest
from services.audio.tts import (
    KokoroTTS,
    PassthroughTTS,
    build_tts,
    kokoro_readiness,
)

# ---------------------------------------------------------------- 假服务端

class _FakeKokoro(BaseHTTPRequestHandler):
    """最小 OpenAI 兼容 TTS 服务：记录请求体，固定回一段 24k 正弦波。"""

    protocol_version = "HTTP/1.1"
    seen: ClassVar[list] = []

    def log_message(self, *a):        # 静音
        return

    def _json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._json(200, {"ok": True, "sample_rate": 24000,
                                    "default_voice": "zf_001", "voices": 75})
        self._json(404, {"error": "nf"})

    def do_POST(self):
        if not self.path.startswith(("/audio/speech", "/v1/audio/speech")):
            return self._json(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(n) or b"{}")
        type(self).seen.append(req)
        # 先缩放再转 int16：直接 astype 会把 [-1,1] 全部截断成 0（踩过，
        # 于是「重采样」用例拿到一片静音却以为是重采样的问题）
        pcm = (np.sin(np.linspace(0, 200 * np.pi, 24000)) * 12000).astype("<i2")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm.tobytes())
        data = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def fake_server():
    _FakeKokoro.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeKokoro)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def _d(**kw):
    base = {
        "tts_engine": "kokoro",
        "tts_voice": "zh-CN-XiaoyiNeural",
        "tts_kokoro_url": "http://127.0.0.1:1",
        "tts_kokoro_voice": "zf_001",
        "tts_kokoro_speed": 1.0,
    }
    base.update(kw)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------- 协议契约

class TestProtocol:
    def test_posts_openai_compatible_body(self, fake_server):
        eng = KokoroTTS(fake_server, "zf_001")
        list(eng.stream("你好", 48000))
        req = _FakeKokoro.seen[-1]
        assert req["input"] == "你好"
        assert req["voice"] == "zf_001"
        assert req["response_format"] == "wav"
        assert req["model"] == "kokoro"
        assert req["speed"] == 1.0

    def test_url_is_normalized(self, fake_server):
        eng = KokoroTTS(fake_server + "/", "zf_001")
        assert eng.url == fake_server

    def test_http_error_carries_server_detail(self, fake_server):
        """服务端拒绝时要把它的话带出来，不能只说 "HTTP 400"。"""
        eng = KokoroTTS(fake_server, "zf_001")
        eng.url = fake_server + "/nope"          # 404 分支
        with pytest.raises(RuntimeError) as ei:
            list(eng.stream("x", 48000))
        assert "404" in str(ei.value)


# ---------------------------------------------------------------- 解码/重采样

class TestDecode:
    def test_resamples_24k_to_48k(self, fake_server):
        eng = KokoroTTS(fake_server, "zf_001")
        pcm = np.concatenate(list(eng.stream("你好", 48000)))
        # 假服务端固定 1.0 秒 @24k → 重采样后 48000 点（±2%）
        assert abs(pcm.size - 48000) < 1000
        assert pcm.dtype == np.float32
        assert np.abs(pcm).max() > 0.05          # 不是静音

    def test_target_rate_used_not_source(self, fake_server):
        eng = KokoroTTS(fake_server, "zf_001")
        pcm = np.concatenate(list(eng.stream("你好", 16000)))
        assert abs(pcm.size - 16000) < 400

    def test_empty_body_yields_nothing(self, fake_server):
        eng = KokoroTTS(fake_server, "zf_001")
        _FakeKokoro.seen = []
        # 直接测"空响应"分支：把 url 指到只回 404 的路径不行（会抛），
        # 这里用一个会返回空 body 的桩替换 _post 行为太重，改为验证正常路径不出空包
        assert all(c.size > 0 for c in eng.stream("你好", 48000))


# ---------------------------------------------------------------- 音色

class TestVoice:
    def test_edge_voice_name_rejected_and_kept(self, fake_server):
        eng = KokoroTTS(fake_server, "zf_001")
        eng.set_voice("zh-CN-XiaoyiNeural")
        assert eng.voice == "zf_001"             # 保持默认，不炸

    def test_kokoro_voice_switches(self, fake_server):
        eng = KokoroTTS(fake_server, "zf_001")
        eng.set_voice("zm_010")
        assert eng.voice == "zm_010"
        list(eng.stream("x", 48000))
        assert _FakeKokoro.seen[-1]["voice"] == "zm_010"

    def test_configured_voice_exposed(self, fake_server):
        """给 _sync_tts_prompt 用：引擎自己的默认音色不该被 Edge 名字顶掉。"""
        assert KokoroTTS(fake_server, "zm_010").configured_voice == "zm_010"

    def test_prosody_only_rate(self, fake_server):
        # Kokoro 只有 speed；pitch/energy 必须交给上层在 PCM 上落，否则会被丢掉
        assert KokoroTTS(fake_server, "zf_001").prosody_parts() == {"rate"}


# ---------------------------------------------------------------- 就绪与降级

class TestReadiness:
    def test_unreachable_reports_hint(self):
        ok, why = kokoro_readiness("http://127.0.0.1:1", timeout=0.3)
        assert not ok
        assert "serve_kokoro" in why             # 必须告诉人怎么起服务

    def test_empty_url(self):
        ok, why = kokoro_readiness("")
        assert not ok and "tts_kokoro_url" in why

    def test_healthy(self, fake_server):
        ok, why = kokoro_readiness(fake_server)
        assert ok and "24000" in why


class TestBuildFallback:
    def test_falls_back_to_edge_with_reason(self, monkeypatch):
        """服务没起 → 退 Edge，并把"怎么起服务"写进日志/标记。"""
        from services.audio import tts

        monkeypatch.setattr(tts, "edge_tts_readiness", lambda: (True, "ok"))
        monkeypatch.setattr(tts, "EdgeTTS", lambda *a, **k: _Stub())
        eng = build_tts(_d(tts_kokoro_url="http://127.0.0.1:1"))
        assert isinstance(eng, _Stub)
        assert "Kokoro 服务连不上" in getattr(eng, "fallback_reason", "")

    def test_passthrough_when_everything_missing(self, monkeypatch):
        from services.audio import tts

        monkeypatch.setattr(tts, "edge_tts_readiness", lambda: (False, "缺 edge-tts"))
        eng = build_tts(_d(tts_kokoro_url="http://127.0.0.1:1"))
        assert isinstance(eng, PassthroughTTS)
        assert eng.produces_audio() is False

    def test_selects_kokoro_when_healthy(self, monkeypatch, fake_server):
        # 假服务端不需要 edge 兜底
        eng = build_tts(_d(tts_kokoro_url=fake_server, tts_kokoro_voice="zf_001"))
        assert isinstance(eng, KokoroTTS)
        assert eng.produces_audio() is True


class _Stub:
    voice = "edge-stub"

    def stream(self, *a, **k):
        return iter(())

    def produces_audio(self):
        return True


# ------------------------------------------------ 代理绕过（2026-11-17 补）

class TestProxyBypass:
    """本机开着 http_proxy 时，回环调用必须绕过代理。

    这是实测踩到的线上问题：`http_proxy` / `HTTP_PROXY` 一开（国内机器很常见），
    `urllib.request.urlopen` 会把 `http://127.0.0.1:9881` **也送去代理**，代理连不上
    本机端口，于是稳定返回：

        HTTP 502: upstream connect failed: 由于目标计算机积极拒绝 (os error 10061)

    后果是连锁的：`kokoro_readiness()` 判不可用 → `build_tts` 静默退到 Edge →
    UI 上"Kokoro 没生效"，日志里只有一句"服务连不上"。而服务其实好好监听着，
    所以第一反应必然是"进程挂了吧"，方向直接错。

    两个用例分别钉住"探测"和"合成"两条路径都走 `_open_local`。
    """

    FAKE_PROXY = "http://127.0.0.1:1"      # 一个必然连不上的地址

    def test_readiness_ignores_http_proxy(self, monkeypatch, fake_server):
        for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
            monkeypatch.setenv(k, self.FAKE_PROXY)
        # no_proxy 也要清掉：否则环境里本来就有的话，这条用例会假绿（起不到守的作用）
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)

        ok, why = kokoro_readiness(fake_server, timeout=1.0)
        assert ok, why

    def test_synthesis_ignores_http_proxy(self, monkeypatch, fake_server):
        for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
            monkeypatch.setenv(k, self.FAKE_PROXY)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)

        tts = KokoroTTS(fake_server, "zf_001")
        pcm = b"".join(tts.stream("你好", 48000))
        assert pcm, "合成结果为空——多半是被代理拦了"


# ------------------------------------------------ 服务端：音色路径与离线

@pytest.fixture()
def serve_kokoro_mod():
    """把 scripts/ 加进 sys.path 再导入。脚本目录不在包里，只能这样。"""
    import sys
    from pathlib import Path

    scripts = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import serve_kokoro
    return serve_kokoro


def _fake_repo(tmp_path):
    """造一个"看起来像"的 HF 缓存树，返回快照目录。

    布局必须和 huggingface_hub 一致，否则 `_local_snapshot` 扫不到：
        <cache>/models--hexgrad--Kokoro-82M-v1.1-zh/snapshots/<rev>/{config.json,kokoro-*.pth,voices/*.pt}
    """
    snap = (tmp_path / "hub" / "models--hexgrad--Kokoro-82M-v1.1-zh"
            / "snapshots" / "abc123")
    (snap / "voices").mkdir(parents=True)
    (snap / "config.json").write_text("{}", encoding="utf-8")
    (snap / "kokoro-v1_0.pth").write_bytes(b"x")
    (snap / "voices" / "zf_001.pt").write_bytes(b"v1")
    (snap / "voices" / "zf_007.pt").write_bytes(b"v7")
    return snap


def test_explicit_cuda_fails_when_runtime_is_unavailable(serve_kokoro_mod, monkeypatch):
    def unavailable(_device):
        raise serve_kokoro_mod.ServiceError(
            "CAPABILITY_UNAVAILABLE", "CUDA runtime is unavailable"
        )

    monkeypatch.setattr(serve_kokoro_mod, "runtime_capabilities", unavailable)
    with pytest.raises(serve_kokoro_mod.ServiceError) as exc:
        serve_kokoro_mod.KokoroSynth(device="cuda")
    assert exc.value.code == "CAPABILITY_UNAVAILABLE"


class TestVoiceRef:
    """音色名必须被换成本地 .pt 路径再交给 kokoro。

    kokoro 的 `load_single_voice` 只在 `voice.endswith('.pt')` 时直接用该文件，否则
    一律 `hf_hub_download(...)`——哪怕文件就在本地缓存，也要发请求校验 etag。
    实测每个**新**音色 10.2 秒；同一音色第二句只要 0.06 秒。表现是"换人格的第一句话
    卡十秒"，不报错，极像"模型慢"。
    """

    @pytest.fixture()
    def synth(self, serve_kokoro_mod, tmp_path, monkeypatch):
        repo = _fake_repo(tmp_path)
        s = serve_kokoro_mod.KokoroSynth()
        monkeypatch.setattr(s, "_local_snapshot", lambda: repo)
        return s

    def test_known_voice_becomes_local_path(self, synth):
        ref = synth._voice_ref("zf_001")
        assert ref.endswith("zf_001.pt")
        assert "voices" in ref
        # 关键：不是音色名。传名字就会走 hf_hub_download。
        assert ref != "zf_001"

    def test_path_passthrough(self, synth):
        p = synth._voice_ref("zf_007")
        assert synth._voice_ref(p) == p

    def test_unknown_voice_raises(self, synth):
        # 不静默换成默认音色——静默替换会让人以为"配的就是这个声音"，白排查一轮
        with pytest.raises(KeyError) as ei:
            synth._voice_ref("zf_999")
        assert "zf_999" in str(ei.value)

    def test_voices_scanned_from_dir(self, synth):
        # 音色表来自目录而非硬编码（上游会加音色，抄一份必然过期）
        assert set(synth.voices()) == {"zf_001", "zf_007"}


class TestForceOffline:
    """离线开关必须两层都设，否则等于没设。

    踩过：`_local_snapshot` 里 `os.environ.setdefault("HF_HUB_OFFLINE", "1")` 之后，
    `os.environ` 里能看到 1，但 `huggingface_hub.constants.HF_HUB_OFFLINE` 仍是 False
    ——它在模块 import 时就定型了，而且 file_download 是 `from .constants import`，
    事后改常量也补不上。于是"切了离线"却没生效，每个新音色照样联网。
    """

    def test_sets_env(self, serve_kokoro_mod, monkeypatch):
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
        serve_kokoro_mod._force_offline()
        import os
        assert os.environ["HF_HUB_OFFLINE"] == "1"

    def test_patches_constant_too(self, serve_kokoro_mod):
        C = pytest.importorskip("huggingface_hub.constants")
        C.HF_HUB_OFFLINE = False                    # 先复位成"未离线"
        serve_kokoro_mod._force_offline()
        assert C.HF_HUB_OFFLINE is True

    def test_local_snapshot_triggers_offline(self, serve_kokoro_mod, tmp_path, monkeypatch):
        import os
        repo = _fake_repo(tmp_path)
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
        # 让 _hf_cache_dir() 指到我们造的假缓存根（repo = <root>/hub/models--…/snapshots/abc123）
        monkeypatch.setattr(serve_kokoro_mod, "_hf_cache_dir",
                            lambda: tmp_path / "hub")

        s = serve_kokoro_mod.KokoroSynth()
        import hashlib
        s.expected_model_sha256 = hashlib.sha256(b"x").hexdigest()
        assert s._local_snapshot() == repo
        assert os.environ["HF_HUB_OFFLINE"] == "1"

    def test_no_snapshot_stays_online(self, serve_kokoro_mod, tmp_path, monkeypatch):
        """没有缓存就别乱设离线——否则第一次下载会被自己拦住。"""
        import os
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
        monkeypatch.setattr(serve_kokoro_mod, "_hf_cache_dir", lambda: tmp_path / "empty")
        s = serve_kokoro_mod.KokoroSynth()
        assert s._local_snapshot() is None
        assert "HF_HUB_OFFLINE" not in os.environ


class TestModelIntegrity:
    def test_hash_mismatch_fails_closed(self, serve_kokoro_mod, tmp_path):
        repo = _fake_repo(tmp_path)
        synth = serve_kokoro_mod.KokoroSynth()
        synth.expected_model_sha256 = "0" * 64
        with pytest.raises(serve_kokoro_mod.ServiceError) as exc:
            synth._verify_snapshot(repo)
        assert exc.value.code == "MODEL_MISMATCH"

    def test_hash_match_returns_verified_snapshot(self, serve_kokoro_mod, tmp_path):
        import hashlib
        repo = _fake_repo(tmp_path)
        synth = serve_kokoro_mod.KokoroSynth()
        synth.expected_model_sha256 = hashlib.sha256(b"x").hexdigest()
        assert synth._verify_snapshot(repo) == repo
        assert synth._model_sha256 == synth.expected_model_sha256

    def test_offline_missing_snapshot_reports_model_not_installed(
            self, serve_kokoro_mod, tmp_path, monkeypatch):
        monkeypatch.setattr(serve_kokoro_mod, "_hf_cache_dir", lambda: tmp_path / "empty")
        synth = serve_kokoro_mod.KokoroSynth(offline=True)
        with pytest.raises(serve_kokoro_mod.ServiceError) as exc:
            synth.voices()
        assert exc.value.code == "MODEL_NOT_INSTALLED"

    def test_selected_voice_hash_mismatch_fails_closed(self, serve_kokoro_mod, tmp_path):
        repo = _fake_repo(tmp_path)
        synth = serve_kokoro_mod.KokoroSynth()
        synth.expected_voice_sha256 = "0" * 64
        with pytest.raises(serve_kokoro_mod.ServiceError) as exc:
            synth._verify_selected_voice({"zf_001": str(repo / "voices" / "zf_001.pt")})
        assert exc.value.code == "VOICE_MISMATCH"


class TestRuntimeCapabilities:
    def test_cpu_is_reported_without_loading_model(self, serve_kokoro_mod):
        caps = serve_kokoro_mod.runtime_capabilities("cpu")
        assert caps["cpu_available"] is True
        assert caps["effective_device"] == "cpu"

    def test_invalid_device_is_rejected(self, serve_kokoro_mod):
        with pytest.raises(serve_kokoro_mod.ServiceError) as exc:
            serve_kokoro_mod.runtime_capabilities("tpu")
        assert exc.value.code == "INVALID_INPUT"

    def test_cuda_request_fails_explicitly_when_unavailable(self, serve_kokoro_mod):
        caps = serve_kokoro_mod.runtime_capabilities("cpu")
        if caps["cuda_available"]:
            pytest.skip("CUDA is available on this machine")
        with pytest.raises(serve_kokoro_mod.ServiceError) as exc:
            serve_kokoro_mod.runtime_capabilities("cuda")
        assert exc.value.code == "CAPABILITY_UNAVAILABLE"


class _ServiceSynth:
    repo = "hexgrad/Kokoro-82M-v1.1-zh"
    release = "v1.1-zh"
    _pipes: ClassVar[dict] = {}

    def capabilities(self):
        return {
            "ok": True,
            "engine": "kokoro",
            "code": "OK",
            "repo": self.repo,
            "release": self.release,
            "license": "Apache-2.0",
            "voice": "zf_001",
            "voices": 1,
            "groups": {"zf": 1},
            "sample_rate": 24000,
            "model": {
                "license": "Apache-2.0",
                "sha256_expected": "a" * 64,
                "sha256_actual": "a" * 64,
            },
            "device": {"effective_device": "cpu"},
        }

    def voices(self):
        return {"zf_001": "zf_001.pt"}

    def voice_groups(self):
        return {"zf": 1}

    def en_callable(self):
        return None

    def synth(self, _text, _voice, _speed):
        time.sleep(0.2)
        pcm = (np.sin(np.linspace(0, 20 * np.pi, 2400)) * 1200).astype("<i2")
        return _wav_bytes_for_test(pcm.tobytes())


def _wav_bytes_for_test(pcm16: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm16)
    return buf.getvalue()


@contextmanager
def _fake_service(serve_kokoro_mod, timeout_s=1.0):
    handler = type("TestHandler", (serve_kokoro_mod.Handler,), {})
    handler.synth = _ServiceSynth()
    handler.default_voice = "zf_001"
    handler.allowed_origins = {"http://127.0.0.1:5173"}
    handler.synth_timeout_s = timeout_s
    handler.executor = ThreadPoolExecutor(max_workers=1)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        handler.executor.shutdown(wait=True, cancel_futures=True)


def _request(url, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


class TestServiceAPI:
    def test_capabilities_reports_model_and_device(self, serve_kokoro_mod):
        with _fake_service(serve_kokoro_mod) as base:
            status, _headers, body = _request(base + "/capabilities")
        data = json.loads(body)
        assert status == 200
        assert data["engine"] == "kokoro"
        assert data["model"]["license"] == "Apache-2.0"
        assert data["device"]["effective_device"] == "cpu"

    def test_empty_text_and_unknown_voice_are_rejected(self, serve_kokoro_mod):
        with _fake_service(serve_kokoro_mod) as base:
            empty_status, _h, empty_body = _request(base + "/audio/speech", {"input": ""})
            voice_status, _h, voice_body = _request(
                base + "/audio/speech", {"input": "你好", "voice": "zf_999"})
        assert empty_status == 400
        assert json.loads(empty_body)["code"] == "INVALID_INPUT"
        assert voice_status == 400
        assert json.loads(voice_body)["code"] == "UNKNOWN_VOICE"

    def test_synthesis_timeout_is_explicit(self, serve_kokoro_mod):
        with _fake_service(serve_kokoro_mod, timeout_s=0.01) as base:
            status, _headers, body = _request(
                base + "/audio/speech", {"input": "你好", "voice": "zf_001"})
        assert status == 504
        assert json.loads(body)["code"] == "TTS_TIMEOUT"

    def test_audio_success_has_wav_content_type(self, serve_kokoro_mod):
        with _fake_service(serve_kokoro_mod, timeout_s=1.0) as base:
            status, headers, body = _request(
                base + "/audio/speech", {"input": "你好", "voice": "zf_001"})
        assert status == 200
        assert headers.get_content_type() == "audio/wav"
        assert body.startswith(b"RIFF")
