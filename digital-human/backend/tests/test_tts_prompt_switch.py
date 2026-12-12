"""Local per-persona reference files are no longer a product control plane."""
from types import SimpleNamespace

from services.api import main as api_main


def test_local_prompt_resolution_uses_only_explicit_rollback_config(monkeypatch):
    api_main._state["config"] = SimpleNamespace(
        dialogue=SimpleNamespace(
            tts_prompt_wav="rollback.wav",
            tts_prompt_text="rollback transcript",
        )
    )
    monkeypatch.setattr(
        api_main,
        "_scope_for",
        lambda persona_id=None: (_ for _ in ()).throw(
            AssertionError("shared voice must not inspect local persona files")
        ),
    )
    try:
        assert api_main._prompt_for("persona-a") == (
            "rollback.wav",
            "rollback transcript",
        )
    finally:
        api_main._state.pop("config", None)


def test_sync_shared_voice_uses_persona_selector(monkeypatch):
    calls: list[str | None] = []

    class Engine:
        def set_persona(self, persona_id):
            calls.append(persona_id)

    api_main._state["config"] = SimpleNamespace(
        dialogue=SimpleNamespace(
            tts_prompt_wav="rollback.wav",
            tts_prompt_text="rollback transcript",
            tts_persona_voice={},
            tts_voice="",
        )
    )
    try:
        api_main._sync_tts_prompt(Engine(), "persona-a")
    finally:
        api_main._state.pop("config", None)
    assert calls == ["persona-a"]
