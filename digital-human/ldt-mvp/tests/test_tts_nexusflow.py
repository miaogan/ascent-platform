from __future__ import annotations

import io
import json
import struct
import wave
from types import SimpleNamespace

import numpy as np

from services.audio import tts as tts_mod


class _Response:
    def __init__(self, data: bytes):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self._data


def _wav(sample_rate: int = 24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(struct.pack("<8h", *([1000] * 8)))
    return out.getvalue()


def test_nexusflow_tts_uses_stable_ids_and_downloads_asset(monkeypatch):
    requests = []
    wav = _wav()

    def fake_open(req, _timeout):
        requests.append(req)
        if req.full_url.endswith("/v1/audio/speech"):
            body = json.loads(req.data)
            assert body["voice_profile_id"] == "vp-1"
            assert body["voice_model_version_id"] == "vm-1"
            assert body["product_id"] == "alt_cunningham"
            assert body["persona_id"] == "persona-1"
            return _Response(json.dumps({"asset_id": "asset-1"}).encode())
        assert req.full_url.endswith("/v1/assets/asset-1")
        return _Response(wav)

    monkeypatch.setattr(tts_mod, "_open_local", fake_open)
    engine = tts_mod.NexusFlowTTS(
        base_url="http://nexusflow.local",
        token="token",
        voice_profile_id="vp-1",
        voice_model_id="vm-1",
        account_id="account-1",
        persona_id="persona-1",
        project_id="project-1",
    )
    chunks = list(engine.stream("hello", 48000))
    assert len(chunks) == 1
    assert chunks[0].dtype == np.float32
    assert chunks[0].size == 16  # 8 frames resampled from 24 kHz to 48 kHz
    assert requests[0].headers["Authorization"] == "Bearer token"
    assert requests[1].headers["Authorization"] == "Bearer token"


def test_nexusflow_persona_model_switch_is_explicit():
    engine = tts_mod.NexusFlowTTS(
        base_url="http://nexusflow.local",
        token="token",
        voice_profile_id="vp-1",
        voice_model_id="vm-default",
        persona_models={"persona-1": "vm-persona"},
    )
    engine.set_persona("persona-1")
    assert engine.voice_model_id == "vm-persona"
    engine.set_voice("zh-CN-XiaoyiNeural")
    assert engine.voice_model_id == "vm-persona"


def test_nexusflow_readiness_fails_closed_without_stable_ids():
    ok, reason = tts_mod.nexusflow_readiness(
        "http://nexusflow.local", "token", "", "vm-1"
    )
    assert not ok
    assert "tts_nexusflow_voice_profile" in reason


def test_nexusflow_build_fails_closed_instead_of_switching_voice():
    cfg = SimpleNamespace(
        tts_engine="nexusflow",
        tts_nexusflow_url="",
        tts_nexusflow_token="",
        tts_nexusflow_voice_profile="",
        tts_nexusflow_voice_model="",
    )
    engine = tts_mod.build_tts(cfg)
    assert isinstance(engine, tts_mod.PassthroughTTS)
    assert not engine.produces_audio()
