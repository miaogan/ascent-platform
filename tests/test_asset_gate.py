from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check-assets.py"
SPEC = importlib.util.spec_from_file_location("asset_gate_under_test", SCRIPT)
assert SPEC and SPEC.loader
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

POLICY_DATE = date(2026, 12, 4)


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def make_fixture(tmp_path: Path) -> tuple[dict, list[str]]:
    asset = tmp_path / "assets" / "case.json"
    evidence = tmp_path / "third-party-licenses" / "MIT.txt"
    asset.parent.mkdir(parents=True, exist_ok=True)
    evidence.parent.mkdir(parents=True, exist_ok=True)
    asset.write_text('{"ok": true}\n', encoding="utf-8")
    evidence.write_text("MIT fixture\n", encoding="utf-8")
    asset_hash = gate.sha256_file(asset)
    evidence_hash = gate.sha256_file(evidence)
    manifest = {
        "schema_version": 1,
        "policy_version": "test",
        "assets": [{
            "id": "fixture-asset",
            "path": "assets/case.json",
            "tier": "green",
            "kind": "persona",
            "title": "Fixture",
            "source": {"type": "self_authored", "revision": "test"},
            "creator": "test",
            "license": "MIT",
            "rights": {
                "commercial": "allowed",
                "public_redistribution": "allowed",
                "modification": "allowed",
                "ai_synthesis": "not_applicable",
            },
            "territory": "worldwide",
            "term": "perpetual",
            "attribution_required": True,
            "attribution_text": "Fixture, MIT.",
            "consent": {"portrait": "not_applicable", "voice": "not_applicable"},
            "evidence": [{
                "path": "third-party-licenses/MIT.txt",
                "sha256": evidence_hash,
                "description": "license text",
            }],
            "sha256": asset_hash,
        }],
    }
    write_json(tmp_path / gate.MANIFEST, manifest)
    write_json(tmp_path / gate.WHITELIST, {"licenses": {"MIT": "permissive"}})
    write_json(tmp_path / gate.EXCEPTIONS, {"exceptions": []})
    write_json(
        tmp_path / gate.LOCAL_INVENTORY,
        {
            "restricted_path_globs": ["alt-cunningham/ldt-mvp/data/consent/**"],
            "restricted_reference_tokens": ["restricted-character"],
            "public_sample_roots": ["sample"],
                "files": [{
                    "path": "local-only.png",
                    "sha256": "f" * 64,
                    "tier": "red",
                    "source": {"type": "unknown", "revision": "test"},
                    "creator": "unknown",
                    "license": "NOASSERTION",
                    "rights": {
                        "commercial": "requires_review",
                        "public_redistribution": "requires_review",
                        "modification": "requires_review",
                        "ai_synthesis": "requires_review",
                    },
                    "consent": {"portrait": "required_missing", "voice": "not_applicable"},
                    "evidence": [],
                    "reason": "test red record",
                }],
        },
    )
    (tmp_path / gate.ATTRIBUTION).write_text(gate.render_attribution(manifest), encoding="utf-8")
    inventory = json.loads((tmp_path / gate.LOCAL_INVENTORY).read_text(encoding="utf-8"))
    (tmp_path / gate.REGISTER).write_text(gate.render_register(manifest, inventory), encoding="utf-8")
    return manifest, ["assets/case.json", "third-party-licenses/MIT.txt", "assets/asset-passports.json",
                      "assets/license-whitelist.json", "assets/exceptions.json",
                      "assets/local-only-inventory.json", "assets/attribution.md",
                      "assets/asset-register.md"]


def assert_rejected(tmp_path: Path, manifest: dict, files: list[str], expected: str) -> None:
    write_json(tmp_path / gate.MANIFEST, manifest)
    failures = gate.validate(tmp_path, files, POLICY_DATE)
    assert any(expected in failure for failure in failures), failures


def test_valid_fixture_passes(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    write_json(tmp_path / gate.MANIFEST, manifest)
    assert gate.validate(tmp_path, files, POLICY_DATE) == []


def test_runtime_e2e_screenshot_is_not_a_creative_asset():
    assert not gate.is_managed_path(
        "docs/e2e-scenarios/01-platform-health/01-health.png"
    )


def test_red_file_in_public_path_fails(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    restricted = tmp_path / "alt-cunningham" / "ldt-mvp" / "data" / "consent" / "voice.wav"
    restricted.parent.mkdir(parents=True)
    restricted.write_bytes(b"restricted")
    files.append("alt-cunningham/ldt-mvp/data/consent/voice.wav")
    assert_rejected(tmp_path, manifest, files, "restricted public path")


def test_missing_license_fails(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    del manifest["assets"][0]["license"]
    assert_rejected(tmp_path, manifest, files, "missing fields: license")


def test_asset_hash_mismatch_fails(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    manifest["assets"][0]["sha256"] = "0" * 64
    assert_rejected(tmp_path, manifest, files, "asset hash mismatch")


def test_unknown_license_fails(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    manifest["assets"][0]["license"] = "Unknown-Proprietary"
    assert_rejected(tmp_path, manifest, files, "license is not whitelisted")


def test_restricted_public_reference_fails(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    sample = tmp_path / "sample" / "page.tsx"
    sample.parent.mkdir()
    sample.write_text("const character = 'restricted-character';", encoding="utf-8")
    files.append("sample/page.tsx")
    assert_rejected(tmp_path, manifest, files, "references restricted token")


def test_missing_attribution_fails(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    manifest["assets"][0]["attribution_text"] = ""
    assert_rejected(tmp_path, manifest, files, "attribution is required")


def test_evidence_hash_mismatch_fails(tmp_path: Path):
    manifest, files = make_fixture(tmp_path)
    manifest["assets"][0]["evidence"][0]["sha256"] = "1" * 64
    assert_rejected(tmp_path, manifest, files, "evidence hash mismatch")


def make_kokoro_fixture(tmp_path: Path) -> dict:
    manifest = {"assets": [
        {"id": "kokoro-tts-model-lock"},
        {"id": "kokoro-zh-voice-zf-001"},
    ]}
    write_json(tmp_path / gate.KOKORO_LOCK, {
        "release": "Kokoro-82M-v1.1-zh",
        "source": {"repository": "hexgrad/Kokoro-82M-v1.1-zh"},
        "license": {
            "code": "Apache-2.0",
            "evidence": "third-party-licenses/Apache-2.0.txt",
        },
        "weights": {"sha256": "a" * 64},
        "voices": {"sha256": "c" * 64},
    })
    write_json(tmp_path / gate.KOKORO_VOICE, {
        "model_sha256": "a" * 64,
        "voice_sha256": "c" * 64,
        "voice_id": "zf_001",
        "license": "Apache-2.0",
    })
    write_json(tmp_path / gate.PUBLIC_VOICE_CONFIG, {
        "engine": "kokoro-self-hosted-http",
        "voice_id": "zf_001",
        "fallback": "No automatic browser speech fallback.",
    })
    evidence = tmp_path / "third-party-licenses" / "Apache-2.0.txt"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text("Apache fixture\n", encoding="utf-8")
    return manifest


def test_kokoro_provenance_requires_separate_model_and_voice_records(tmp_path: Path):
    manifest = make_kokoro_fixture(tmp_path)
    (tmp_path / gate.KOKORO_VOICE).unlink()
    failures = gate.validate_kokoro_records(tmp_path, manifest)
    assert any("missing Kokoro provenance file" in failure for failure in failures), failures


def test_kokoro_model_hash_must_match_voice_record(tmp_path: Path):
    manifest = make_kokoro_fixture(tmp_path)
    voice = json.loads((tmp_path / gate.KOKORO_VOICE).read_text(encoding="utf-8"))
    voice["model_sha256"] = "b" * 64
    write_json(tmp_path / gate.KOKORO_VOICE, voice)
    failures = gate.validate_kokoro_records(tmp_path, manifest)
    assert any("pinned model digest" in failure for failure in failures), failures


def test_kokoro_public_case_must_forbid_browser_speech_fallback(tmp_path: Path):
    manifest = make_kokoro_fixture(tmp_path)
    config = json.loads((tmp_path / gate.PUBLIC_VOICE_CONFIG).read_text(encoding="utf-8"))
    config["fallback"] = "Use the browser if needed."
    write_json(tmp_path / gate.PUBLIC_VOICE_CONFIG, config)
    failures = gate.validate_kokoro_records(tmp_path, manifest)
    assert any("forbid browser speech fallback" in failure for failure in failures), failures
