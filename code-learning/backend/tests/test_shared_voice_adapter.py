from __future__ import annotations

import importlib.util
import io
import wave
from pathlib import Path

import numpy as np

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "tts" / "synthesize.py"
SPEC = importlib.util.spec_from_file_location("spoken_synthesize", MODULE_PATH)
synthesize = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(synthesize)


def test_shared_voice_is_the_default_backend():
    assert synthesize.DEFAULT_BACKEND == "nexusflow"


def test_local_voxcpm_control_path_is_removed():
    assert synthesize.AVAILABLE_BACKENDS == ("nexusflow", "mock")
    assert not hasattr(synthesize, "VoxCPM2Backend")


def _wav(sample_rate: int = 48000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(np.full(48000, 1000, dtype="<i2").tobytes())
    return out.getvalue()


def _unit(text: str) -> dict:
    return {
        "lines": [text],
        "speaker": "narrator",
        "emotion": "setup",
        "pauseBeforeMs": 0,
        "pauseAfterMs": 0,
    }


def test_nexusflow_backend_uses_stable_voice_ids(monkeypatch):
    calls = []

    def fake_json(url, token, body, timeout):
        calls.append(("json", url, token, body, timeout))
        return {"asset_id": "asset-1"}

    def fake_bytes(url, token, timeout):
        calls.append(("bytes", url, token, timeout))
        return _wav()

    monkeypatch.setattr(synthesize, "_voice_http_json", fake_json)
    monkeypatch.setattr(synthesize, "_voice_http_bytes", fake_bytes)
    backend = synthesize.NexusFlowVoiceBackend(
        base_url="http://nexusflow.local",
        token="token",
        voice_profile_id="vp-1",
        voice_model_id="vm-1",
        account_id="account-1",
        persona_id="persona-1",
        project_id="project-1",
    )
    pcm, duration_ms = backend.synthesize(_unit("hello"))

    assert duration_ms == 1000
    assert len(pcm) == 24000 * 2
    body = calls[0][3]
    assert body["voice_profile_id"] == "vp-1"
    assert body["voice_model_version_id"] == "vm-1"
    assert body["product_id"] == "code_learning"
    assert body["account_id"] == "account-1"
    assert calls[1][1].endswith("/v1/assets/asset-1")


def test_wav_decode_rejects_invalid_audio():
    try:
        synthesize._wav_to_pcm16(b"not-a-wave", target_rate=24000)
    except RuntimeError as exc:
        assert "invalid WAV" in str(exc)
    else:
        raise AssertionError("invalid WAV should fail")
