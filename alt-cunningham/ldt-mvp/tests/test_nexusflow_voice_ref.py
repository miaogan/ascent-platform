from __future__ import annotations

from types import SimpleNamespace

from libs import nexusflow_voice


def test_shared_reference_upload_creates_stable_mapping(monkeypatch, tmp_path):
    calls = []

    monkeypatch.setattr(
        nexusflow_voice,
        "_upload_asset",
        lambda *_args: {"asset_id": "asset-ref-1"},
    )

    def fake_json(method, url, provider, payload=None, timeout=60.0):
        calls.append((method, url, payload))
        if url.endswith("/v1/voices/profiles"):
            return {"profile": {"voice_profile_id": "profile-1"}}
        if "/versions/" in url and url.endswith("/publish"):
            return {"version": {"voice_model_version_id": "version-1"}}
        if url.endswith("/versions"):
            return {"version": {"voice_model_version_id": "version-1"}}
        return {"grant": {"grant_id": "grant-1"}}

    monkeypatch.setattr(nexusflow_voice, "_json_request", fake_json)
    dialogue = SimpleNamespace(
        tts_nexusflow_url="http://nexusflow.local",
        tts_nexusflow_token="token",
        tts_nexusflow_account="account-1",
        tts_nexusflow_project="project-1",
        tts_nexusflow_product="alt_cunningham",
        tts_nexusflow_timeout_s=30,
        voice_nexusflow_authorization_source="signed local release",
    )

    mapping = nexusflow_voice.upload_reference(
        tmp_path, dialogue, "persona-1", b"RIFF\x00WAVE"
    )
    assert mapping["reference_asset_id"] == "asset-ref-1"
    assert mapping["voice_profile_id"] == "profile-1"
    assert mapping["voice_model_version_id"] == "version-1"
    assert nexusflow_voice.load_mapping(tmp_path, "persona-1") == mapping
    assert not list((tmp_path / "data").rglob("*.wav"))
    assert [call[0] for call in calls] == ["POST", "POST", "POST", "POST"]
    version_call = next(call for call in calls if call[1].endswith("/versions"))
    assert version_call[2]["engine"] == "voxcpm2"


def test_shared_reference_requires_authorization_source(monkeypatch, tmp_path):
    dialogue = SimpleNamespace(
        tts_nexusflow_url="http://nexusflow.local",
        tts_nexusflow_token="token",
        voice_nexusflow_authorization_source="",
    )
    try:
        nexusflow_voice.upload_reference(
            tmp_path, dialogue, "persona-1", b"RIFF\x00WAVE"
        )
    except RuntimeError as exc:
        assert "authorization_source" in str(exc)
    else:
        raise AssertionError("missing consent source must fail closed")
