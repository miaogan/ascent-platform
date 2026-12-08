from __future__ import annotations

import io
import uuid
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from libs.avatar_media import (
    AvatarMediaInvalid,
    AvatarMediaNotFound,
    AvatarMediaStore,
    build_media_frames,
)

ROOT = Path(__file__).resolve().parents[1]


class _ToneTTS:
    configured_voice = "stable-version"

    def __init__(self, *, seconds: float = 0.8, silent: bool = False,
                 asset_ids: list[str] | None = None) -> None:
        self.seconds = seconds
        self.silent = silent
        self.last_asset_ids = list(
            ["nexus-output-1"] if asset_ids is None else asset_ids
        )

    def produces_audio(self) -> bool:
        return True

    def prosody_parts(self) -> set[str]:
        return set()

    def set_persona(self, _persona_id: str) -> None:
        pass

    def set_voice(self, _voice: str) -> None:
        pass

    def describe(self) -> str:
        return "NexusFlowTTS(test-profile/test-version)"

    def stream(self, _text: str, sample_rate: int, *, prosody=None):
        del prosody
        count = int(sample_rate * self.seconds)
        if self.silent:
            yield np.zeros(count, dtype=np.float32)
            return
        t = np.arange(count, dtype=np.float32) / sample_rate
        yield (0.25 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def _wav_bytes(sample_rate: int = 48000, seconds: float = 1.0) -> bytes:
    t = np.arange(int(sample_rate * seconds), dtype=np.float32) / sample_rate
    pcm = (0.2 * np.sin(2 * np.pi * 180 * t) * 32767).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())
    return out.getvalue()


def _payload() -> dict:
    return {
        "text": "共享语音底座已完成数字人媒体验证",
        "expr": "positive",
        "persona_id": "persona-media-e2e",
        "account_id": "account-media-e2e",
        "project_id": "project-media-e2e",
        "voice_profile_id": "profile-media-e2e",
        "voice_model_version_id": "version-media-e2e",
        "reference_asset_id": "reference-media-e2e",
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    import services.api.main as api_main
    from libs.cortex import Cortex, ToolGateway

    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    api_main._state["avatar_media_path"] = tmp_path / "avatar-media"
    api_main._DRIVE_CLIENTS.clear()
    while not api_main._TTS_OUTBOX.empty():
        api_main._TTS_OUTBOX.get_nowait()

    class _Announcer:
        def due(self) -> bool:
            return False

    monkeypatch.setattr(api_main, "_audio_announcer", lambda: _Announcer())
    with TestClient(api_main.app) as test_client:
        yield test_client
    api_main._DRIVE_CLIENTS.clear()


def test_media_store_persists_record_and_isolates_accounts(tmp_path):
    store = AvatarMediaStore(tmp_path)
    frames = build_media_frames(
        "你好世界", duration_ms=1000, expr="neutral", request_id="draft"
    )
    record = store.create(
        media_id=str(uuid.uuid4()),
        owner_account_id="owner-a",
        text="你好世界",
        expr="neutral",
        persona_id="persona-a",
        account_id="scope-account",
        project_id="scope-project",
        voice_profile_id="profile-a",
        voice_model_version_id="version-a",
        reference_asset_id="reference-a",
        source_asset_ids=["output-a"],
        audio=_wav_bytes(),
        frames=frames,
        engine="NexusFlowTTS(test/test)",
    )
    media_id = record["media_id"]
    assert store.get(media_id, "owner-a")["source_asset_ids"] == ["output-a"]
    assert store.audio_path(media_id, "owner-a").is_file()
    persisted = store.frames(media_id, "owner-a")
    assert persisted and all(item["request_id"] == media_id for item in persisted)
    assert record["frame_summary"]["non_zero_frames"] > 0
    with pytest.raises(AvatarMediaNotFound):
        store.get(media_id, "owner-b")
    with pytest.raises(AvatarMediaNotFound):
        store.audio_path(media_id, "owner-b")
    store.close()


def test_media_store_rejects_silent_audio(tmp_path):
    store = AvatarMediaStore(tmp_path)
    frames = build_media_frames(
        "你好世界", duration_ms=1000, expr="neutral", request_id="draft"
    )
    silent = np.zeros(48000, dtype="<i2").tobytes()
    data = io.BytesIO()
    with wave.open(data, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(silent)
    with pytest.raises(AvatarMediaInvalid, match="silent"):
        store.create(
            media_id=str(uuid.uuid4()),
            owner_account_id="owner",
            text="你好世界",
            expr="neutral",
            persona_id="persona",
            account_id="account",
            project_id="project",
            voice_profile_id="profile",
            voice_model_version_id="version",
            reference_asset_id="reference",
            source_asset_ids=["output"],
            audio=data.getvalue(),
            frames=frames,
            engine="NexusFlowTTS(test/test)",
        )
    store.close()


def test_build_media_frames_is_aligned_nonempty_and_request_scoped():
    frames = build_media_frames(
        "数字人共享语音验证",
        duration_ms=1200,
        expr="positive",
        request_id="media-1",
    )
    assert len(frames) == 60
    assert frames[0]["offset_ms"] == 0
    assert frames[-1]["offset_ms"] == 1180
    assert all(item["request_id"] == "media-1" for item in frames)
    assert all(item["source"] == "tts" for item in frames)
    assert any(item["mouth"] > 0 for item in frames)
    assert any(item.get("visemes") for item in frames)
    assert all("a2d" in item for item in frames)


def test_avatar_media_api_persists_and_pushes_ws_frames(client, monkeypatch):
    from services.api.routers import avatar_media

    monkeypatch.setattr(avatar_media, "_make_tts", lambda _req: _ToneTTS())
    response = client.post("/avatar/media", json=_payload())
    assert response.status_code == 201, response.text
    record = response.json()
    assert record["status"] == "ready"
    assert record["source_asset_ids"] == ["nexus-output-1"]
    assert record["frame_summary"]["non_zero_frames"] > 0
    assert record["audio_url"].endswith("/audio")

    media = client.get(f"/avatar/media/{record['media_id']}")
    assert media.status_code == 200
    assert media.json()["voice_profile_id"] == "profile-media-e2e"
    frames = client.get(f"/avatar/media/{record['media_id']}/frames").json()
    assert frames["frames"]
    assert all(
        item["request_id"] == record["media_id"] for item in frames["frames"]
    )
    audio = client.get(f"/avatar/media/{record['media_id']}/audio")
    assert audio.status_code == 200
    assert audio.headers["content-type"].startswith("audio/wav")
    preview = client.get(f"/avatar/media/{record['media_id']}/preview")
    assert preview.status_code == 200
    assert record["media_id"] in preview.text
    assert "data:audio/wav;base64," in preview.text


def test_avatar_media_api_requires_stable_output_asset(client, monkeypatch):
    from services.api.routers import avatar_media

    monkeypatch.setattr(
        avatar_media, "_make_tts", lambda _req: _ToneTTS(asset_ids=[])
    )
    response = client.post("/avatar/media", json=_payload())
    assert response.status_code == 503
    assert "VOICE_OUTPUT_ASSET_MISSING" in response.text


def test_avatar_media_api_rejects_silent_model_output(client, monkeypatch):
    from services.api.routers import avatar_media

    monkeypatch.setattr(
        avatar_media, "_make_tts", lambda _req: _ToneTTS(silent=True)
    )
    response = client.post("/avatar/media", json=_payload())
    assert response.status_code == 503
    assert "AUDIO_SYNTHESIS_FAILED" in response.text


def test_avatar_media_api_propagates_store_failure(client, monkeypatch):
    from services.api.routers import avatar_media

    class _BrokenStore:
        def create(self, **_kwargs):
            raise OSError("disk unavailable")

    monkeypatch.setattr(avatar_media, "_make_tts", lambda _req: _ToneTTS())
    monkeypatch.setattr(avatar_media, "_store", lambda: _BrokenStore())
    response = client.post("/avatar/media", json=_payload())
    assert response.status_code == 503
    assert "AVATAR_MEDIA_STORE_UNAVAILABLE" in response.text


def test_avatar_media_api_rejects_blank_text(client, monkeypatch):
    from services.api.routers import avatar_media

    monkeypatch.setattr(avatar_media, "_make_tts", lambda _req: _ToneTTS())
    payload = {**_payload(), "text": "   "}
    response = client.post("/avatar/media", json=payload)
    assert response.status_code == 400


def test_new_request_does_not_reuse_old_request_id(client, monkeypatch):
    import services.api.main as api_main

    hub = api_main._drive_hub()
    monkeypatch.setattr(api_main, "_tts", lambda: _ToneTTS(seconds=0.2))
    first = hub.speak("第一句", request_id="request-1")
    assert first > 0
    first_frame = hub.frame(api_main._now_ms())
    assert first_frame.request_id == "request-1"
    second = hub.speak("第二句", request_id="request-2")
    assert second > 0
    second_frame = hub.frame(api_main._now_ms())
    assert second_frame.request_id == "request-2"
    assert second_frame.request_id != first_frame.request_id
