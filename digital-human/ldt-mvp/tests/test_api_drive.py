"""口型驱动通道（WS /ws/drive）契约测试。

这个通道是 VRM / Live2D 前端的唯一数据源：后端推「开口度 + 眨眼 + 表情」驱动帧，
前端据此渲染形象（见 demo/vrm.html）。协议一旦漂移，前端就会静默失效——
所以这里把协议钉住：

    hello / drive / started / pong / error 帧类型；
    drive 帧必须带 mouth / blink / energy / expr / source / ts_ms；
    source 必须如实反映数据来源（audio / synthetic / idle），不许以假乱真。

覆盖：
    GET  /health            → drive 字段（rate_hz / source / viseme）
    WS   /ws/drive          → hello 握手
    WS   ping               → pong 保活
    WS   speak（有文本）     → started(duration_ms>0) + source="synthetic" 且 mouth>0
    WS   speak（空文本）     → started(0)，随后回 idle
    WS   audio（真 PCM）     → source="audio" 且 mouth>0（合成兜底被顶掉）
    WS   expr               → 后续驱动帧 expr 跟着变
    WS   非法 JSON / 未知类型 → error 帧（不断连）
"""
from __future__ import annotations

import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

DRIVE_KEYS = {"mouth", "blink", "energy", "expr", "source", "ts_ms"}


@pytest.fixture
def client():
    """每测试一个干净的 _state（连带一个全新的 DriveHub），互不污染。"""
    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")

    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0

    with TestClient(api_main.app) as c:
        yield c


def _next(ws, kind: str, tries: int = 80) -> dict:
    """读到第一条指定类型的帧（驱动帧是持续来的，所以要跳过别的类型）。"""
    for _ in range(tries):
        msg = ws.receive_json()
        if msg.get("type") == kind:
            return msg
    raise AssertionError(f"没有收到 type={kind} 的帧")


def _collect(ws, n: int) -> list[dict]:
    return [ws.receive_json() for _ in range(n)]


# ---------------------------------------------------------------- /health
def test_health_has_drive_field(client):
    d = client.get("/health").json()
    assert d["ok"] is True
    assert "drive" in d
    assert d["drive"]["rate_hz"] == 50
    assert d["drive"]["viseme"] is True          # 已接 libs/viseme.py
    assert d["drive"].get("a2d") is True         # 已接 libs/vtuber2d.py
    assert d["drive"]["source"] in ("audio", "synthetic", "idle")


# ---------------------------------------------------------------- 握手
def test_hello_frame(client):
    with client.websocket_connect("/ws/drive") as ws:
        h = _next(ws, "hello", tries=10)
        assert h["rate_hz"] == 50
        assert h["sample_rate"] == 48000
        # viseme 已接上（libs/viseme.py）——不再是"先 RMS"的占位状态
        assert h["viseme"] is True
        # a2d = 2D 虚拟主播参数层（libs/vtuber2d.py）已接上
        assert h.get("a2d") is True
        # 五元组口型键先声明出来（前端可据此预留 UI）
        assert h["viseme_keys"] == ["aa", "ih", "ou", "ee", "oh"]


def test_ping_pong(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_json({"type": "ping"})
        assert _next(ws, "pong", tries=10)["ts"] > 0


def test_unsupported_type_yields_error_and_stays_open(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_json({"type": "nope"})
        assert "unsupported" in _next(ws, "error", tries=10)["detail"]
        # 报错之后连接还在，仍能收到驱动帧
        assert _next(ws, "drive", tries=10)["source"] in ("audio", "synthetic", "idle")


def test_invalid_json_yields_error(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_text("{不是 JSON")
        assert "JSON" in _next(ws, "error", tries=10)["detail"]


# ---------------------------------------------------------------- 驱动帧形状
def test_idle_drive_frame_shape(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        f = _next(ws, "drive", tries=10)
        assert DRIVE_KEYS <= set(f)
        assert f["source"] == "idle"              # 什么都没说 → 静默
        assert f["mouth"] == 0.0


# ---------------------------------------------------------------- 合成兜底
def test_speak_starts_synthetic_envelope(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_json({"type": "speak", "text": "你好，我是一个虚拟主播。"})
        started = _next(ws, "started", tries=10)
        assert started["duration_ms"] > 0
        # 包络要真的张开嘴：在前若干帧里找 source=synthetic 且 mouth>0
        frames = _collect(ws, 25)
        synthetic = [f for f in frames if f.get("source") == "synthetic"]
        assert synthetic, "没有合成帧"
        assert all(DRIVE_KEYS <= set(f) for f in synthetic)
        assert any(f["mouth"] > 0 for f in synthetic), "合成包络没让嘴张开"
        assert started["expr"] in (
            "positive", "negative", "curious", "excited",
            "neutral", "tired", "hesitant", "angry",
        )


def test_empty_speak_is_zero_duration_then_idle(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_json({"type": "speak", "text": "   "})
        assert _next(ws, "started", tries=10)["duration_ms"] == 0
        f = _next(ws, "drive", tries=10)
        assert f["source"] == "idle" and f["mouth"] == 0.0


# ---------------------------------------------------------------- 真实音频
def _pcm_b64(seconds: float = 0.5, freq: int = 220, amp: float = 0.5) -> str:
    sr = 48000
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    wave = (amp * np.sin(2 * np.pi * freq * t)).astype("<f4")
    return base64.b64encode(wave.tobytes()).decode("ascii")


def test_audio_replaces_synthetic_and_drives_mouth(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_json({"type": "audio", "pcm_b64": _pcm_b64(), "sample_rate": 48000})
        # 真音频一到，帧的 source 应变成 audio，且嘴张开
        frames = _collect(ws, 12)
        audio = [f for f in frames if f.get("source") == "audio"]
        assert audio, "喂了真音频却没有 audio 帧"
        assert any(f["mouth"] > 0 for f in audio), "真音频没驱动出口型"
        assert all(f["expr"] for f in audio)


def test_bad_sample_rate_yields_error(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_json({"type": "audio", "pcm_b64": _pcm_b64(), "sample_rate": 44100})
        assert "音频解析失败" in _next(ws, "error", tries=10)["detail"]


# ---------------------------------------------------------------- 表情
def test_expr_command_changes_frame_expr(client):
    with client.websocket_connect("/ws/drive") as ws:
        _next(ws, "hello", tries=10)
        ws.send_json({"type": "expr", "expr": "angry"})
        # 表情会写进下一个驱动帧
        frames = _collect(ws, 6)
        assert any(f.get("expr") == "angry" for f in frames)


# ---------------------------------------------------------------- 多端广播（B 场景）
def _fake_hub_with_audio(monkeypatch, b64: str = "QUJD", dur_ms: int = 1200):
    """把 hub.speak 换成"确实产出了音频"的假实现。

    真 TTS 依赖权重/网络，测试里不碰；这里只验证"音频往哪发"，
    所以让 speak 直接往单例上塞一份音频就够了。
    """
    import services.api.main as api_main

    monkeypatch.setattr(api_main, "_tts_would_speak", lambda: False)
    hub = api_main._drive_hub()

    def fake_speak(text, expr=None, intensity=None, persona_id=None):
        hub._last_tts = (b64, dur_ms)          # noqa: SLF001 —— 测试里显式造假
        return dur_ms

    monkeypatch.setattr(hub, "speak", fake_speak)
    return hub


def test_speak_audio_is_broadcast_to_all_clients(client, monkeypatch):
    """A 触发 speak 产出的语音，B 也必须收到——否则多端同看时 B 只见嘴动不闻声。"""
    _fake_hub_with_audio(monkeypatch)
    with client.websocket_connect("/ws/drive") as a, \
            client.websocket_connect("/ws/drive") as b:
        _next(a, "hello", tries=10)
        _next(b, "hello", tries=10)

        a.send_json({"type": "speak", "text": "大家好"})
        assert _next(a, "say", tries=200)["audio_b64"] == "QUJD"
        say_b = _next(b, "say", tries=200)
        assert say_b["audio_b64"] == "QUJD"
        assert say_b["mime"] == "audio/wav"
        assert say_b["duration_ms"] == 1200


def test_broadcast_drops_dead_clients():
    """广播不能因为一条连接死了就中断——死了就摘掉，其余照发。"""
    import asyncio

    import services.api.main as api_main

    class FakeWS:
        def __init__(self, fail: bool = False):
            self.fail = fail
            self.got: list[str] = []

        async def send_text(self, msg: str) -> None:
            if self.fail:
                raise RuntimeError("连接已断")
            self.got.append(msg)

    alive, dead = FakeWS(), FakeWS(fail=True)
    api_main._DRIVE_CLIENTS.clear()
    api_main._DRIVE_CLIENTS.update({alive, dead})
    try:
        asyncio.run(api_main._broadcast({"type": "say", "audio_b64": "x"}))
        assert alive.got and '"say"' in alive.got[0]
        assert dead not in api_main._DRIVE_CLIENTS
    finally:
        api_main._DRIVE_CLIENTS.clear()
