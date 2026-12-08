#!/usr/bin/env python3
"""Validate managed-asset passports, rights, hashes, and public isolation."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("assets/asset-passports.json")
WHITELIST = Path("assets/license-whitelist.json")
EXCEPTIONS = Path("assets/exceptions.json")
LOCAL_INVENTORY = Path("assets/local-only-inventory.json")
ATTRIBUTION = Path("assets/attribution.md")
REGISTER = Path("assets/asset-register.md")
KOKORO_LOCK = Path("assets/kokoro-model-lock.json")
KOKORO_VOICE = Path("assets/kokoro-voice-zf-001.json")
PUBLIC_VOICE_CONFIG = Path("alt-cunningham/ldt-mvp-desktop/src/quick-case/voice.json")

REQUIRED_ASSET_FIELDS = {
    "id",
    "path",
    "tier",
    "kind",
    "title",
    "source",
    "creator",
    "license",
    "rights",
    "territory",
    "term",
    "attribution_required",
    "attribution_text",
    "consent",
    "evidence",
    "sha256",
}
REQUIRED_EVIDENCE_FIELDS = {"path", "sha256", "description"}
RIGHTS_FIELDS = {"commercial", "public_redistribution", "modification", "ai_synthesis"}
PERMISSIONS = {"allowed", "not_allowed", "not_applicable", "requires_review"}
TIERS = {"green", "yellow", "red"}
SOURCE_TYPES = {"upstream", "self_authored", "ai_assisted", "procedural", "runtime_capability"}
ASSET_KINDS = {
    "avatar",
    "persona",
    "texture",
    "font",
    "voice",
    "audio",
    "video",
    "scene",
    "icon",
    "sound",
    "model",
    "runtime",
    "document",
}
MANAGED_SUFFIXES = {
    ".avif",
    ".blend",
    ".ckpt",
    ".flac",
    ".gif",
    ".glb",
    ".gltf",
    ".ico",
    ".jpeg",
    ".jpg",
    ".m4a",
    ".moc3",
    ".model3.json",
    ".motion3.json",
    ".mov",
    ".mp3",
    ".mp4",
    ".obj",
    ".ogg",
    ".onnx",
    ".otf",
    ".png",
    ".pt",
    ".pth",
    ".safetensors",
    ".svg",
    ".ttf",
    ".vrm",
    ".vroid",
    ".wav",
    ".webm",
    ".webp",
    ".woff",
    ".woff2",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ASSET_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tracked_files(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        check=True,
        stdout=subprocess.PIPE,
    )
    return [
        item
        for item in result.stdout.decode("utf-8").split("\0")
        if item and (root / item).is_file()
    ]


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def is_managed_path(relative: str) -> bool:
    path = PurePosixPath(relative)
    lower = relative.lower()
    # Screenshots in the ERIS-21 acceptance report are generated runtime
    # observations, not redistributable creative assets. Their existence,
    # non-empty PNG signature, and Markdown references are enforced by
    # scripts/check-e2e-scenarios.py instead.
    if relative.startswith("docs/e2e-scenarios/") and path.suffix == ".png":
        return False
    # Live2D runtime evidence captures the locally licensed validation model to
    # document observable behavior. The model and Cubism Core remain excluded;
    # these captures are not redistributed creative source assets.
    if (
        relative.startswith("alt-cunningham/docs/evidence/live2d-avatar/")
        and path.suffix == ".png"
    ):
        return False
    if relative.startswith("alt-cunningham/ldt-mvp-desktop/public/vendor/") and path.suffix == ".js":
        return True
    if any(lower.endswith(suffix) for suffix in MANAGED_SUFFIXES):
        return True
    return relative.startswith("alt-cunningham/ldt-mvp-desktop/src/quick-case/") and path.suffix == ".json"


def safe_relative(relative: str) -> bool:
    path = PurePosixPath(relative)
    return bool(relative) and not path.is_absolute() and ".." not in path.parts


def exception_matches(
    exception: dict[str, Any],
    asset: dict[str, Any],
    policy_date: date,
    root: Path,
) -> bool:
    if exception.get("asset_id") not in (None, asset.get("id")):
        return False
    if exception.get("license") not in (None, asset.get("license")):
        return False
    if exception.get("scope") not in {"public", "public-build"}:
        return False
    if not exception.get("approved_by") or not exception.get("rationale"):
        return False
    try:
        expires = date.fromisoformat(str(exception.get("expires_at", "")))
    except ValueError:
        return False
    if expires < policy_date:
        return False
    evidence = exception.get("evidence")
    if not isinstance(evidence, dict):
        return False
    relative = evidence.get("path")
    digest = evidence.get("sha256")
    if not isinstance(relative, str) or not safe_relative(relative):
        return False
    path = root / relative
    return path.is_file() and isinstance(digest, str) and SHA256_RE.fullmatch(digest) is not None and sha256_file(path) == digest


def render_attribution(manifest: dict[str, Any]) -> str:
    rows = [
        asset
        for asset in manifest.get("assets", [])
        if asset.get("attribution_required") and asset.get("tier") == "green"
    ]
    lines = [
        "# Public asset attribution",
        "",
        "Generated by `python scripts/check-assets.py --write-attribution`.",
        "Do not edit by hand.",
        "",
    ]
    if not rows:
        lines.extend(["No public assets currently require attribution.", ""])
        return "\n".join(lines)
    for asset in sorted(rows, key=lambda item: item["id"]):
        lines.extend([
            f"## {asset['title']}",
            "",
            f"- Asset ID: `{asset.get('id', '')}`",
            f"- Path: `{asset.get('path', '')}`",
            f"- License: `{asset.get('license', '')}`",
            f"- Attribution: {asset.get('attribution_text', '')}",
            "",
        ])
    return "\n".join(lines)


def render_register(manifest: dict[str, Any], inventory: dict[str, Any]) -> str:
    public = manifest.get("assets", [])
    local = inventory.get("files", [])
    unknown_license = sum(1 for item in local if item.get("license") in (None, "", "NOASSERTION", "UNKNOWN"))
    missing_portrait = sum(
        1 for item in local
        if isinstance(item.get("consent"), dict) and item["consent"].get("portrait") == "required_missing"
    )
    missing_voice = sum(
        1 for item in local
        if isinstance(item.get("consent"), dict) and item["consent"].get("voice") == "required_missing"
    )
    lines = [
        "# Managed asset register",
        "",
        "Generated by `python scripts/check-assets.py --write-attribution`.",
        "Do not edit by hand.",
        "",
        "## Summary",
        "",
        f"- Public managed assets: {len(public)} green",
        f"- Local-only records: {len(local)} (red or restricted to explicit local comparison)",
        f"- Local records without an asserted license: {unknown_license}",
        f"- Local records missing portrait consent: {missing_portrait}",
        f"- Local records missing voice consent: {missing_voice}",
        "",
        "## Public assets",
        "",
        "| ID | Kind | License | SHA-256 prefix | Path |",
        "| --- | --- | --- | --- | --- |",
    ]
    for asset in sorted(public, key=lambda item: item.get("id", "")):
        lines.append(
            f"| `{asset.get('id', '')}` | {asset.get('kind', '')} | `{asset.get('license', '')}` | "
            f"`{str(asset.get('sha256', ''))[:12]}` | `{asset.get('path', '')}` |"
        )
    lines.extend([
        "",
        "## Local-only records",
        "",
        "The machine-readable rights, consent, and evidence state for every row is in",
        "[local-only-inventory.json](local-only-inventory.json).",
        "",
        "| Tier | License | SHA-256 prefix | Path |",
        "| --- | --- | --- | --- |",
    ])
    for item in sorted(local, key=lambda row: row.get("path", "")):
        lines.append(
            f"| {item.get('tier', '')} | `{item.get('license', '')}` | "
            f"`{str(item.get('sha256', ''))[:12]}` | `{item.get('path', '')}` |"
        )
    lines.append("")
    return "\n".join(lines)


def validate_kokoro_records(root: Path, manifest: dict[str, Any]) -> list[str]:
    """Require separate, machine-readable code/model/voice provenance for Kokoro."""
    failures: list[str] = []
    asset_ids = {
        item.get("id")
        for item in manifest.get("assets", [])
        if isinstance(item, dict)
    }
    if "kokoro-tts-model-lock" not in asset_ids or "kokoro-zh-voice-zf-001" not in asset_ids:
        failures.append("Kokoro model lock and zf_001 voice must have public asset passports")
        return failures

    paths = (KOKORO_LOCK, KOKORO_VOICE, PUBLIC_VOICE_CONFIG)
    for relative in paths:
        if not (root / relative).is_file():
            failures.append(f"missing Kokoro provenance file: {relative}")
    if failures:
        return failures
    try:
        model = read_json(root / KOKORO_LOCK)
        voice = read_json(root / KOKORO_VOICE)
        public_voice = read_json(root / PUBLIC_VOICE_CONFIG)
    except (OSError, ValueError) as error:
        return [f"Kokoro provenance JSON is invalid: {error}"]

    model_sha = model.get("weights", {}).get("sha256", "")
    if model.get("source", {}).get("repository") != "hexgrad/Kokoro-82M-v1.1-zh":
        failures.append("Kokoro model source must be pinned to hexgrad/Kokoro-82M-v1.1-zh")
    if model.get("release") != "Kokoro-82M-v1.1-zh":
        failures.append("Kokoro model release must be pinned to Kokoro-82M-v1.1-zh")
    if model.get("license", {}).get("code") != "Apache-2.0":
        failures.append("Kokoro code/model license must be Apache-2.0")
    if not SHA256_RE.fullmatch(str(model_sha)):
        failures.append("Kokoro model SHA-256 is missing or invalid")
    evidence_path = model.get("license", {}).get("evidence")
    if not isinstance(evidence_path, str) or not (root / evidence_path).is_file():
        failures.append("Kokoro license evidence file is missing")

    if voice.get("model_sha256") != model_sha:
        failures.append("Kokoro voice descriptor does not reference the pinned model digest")
    if voice.get("voice_id") != "zf_001" or voice.get("license") != "Apache-2.0":
        failures.append("Kokoro voice must pin zf_001 with Apache-2.0")
    voice_sha = model.get("voices", {}).get("sha256", "")
    if not SHA256_RE.fullmatch(str(voice_sha)):
        failures.append("Kokoro voice package SHA-256 is missing or invalid")
    if voice.get("voice_sha256") != voice_sha:
        failures.append("Kokoro voice descriptor hash does not match the model lock")
    if public_voice.get("engine") != "kokoro-self-hosted-http":
        failures.append("public quick case must use the self-hosted Kokoro engine")
    if public_voice.get("voice_id") != voice.get("voice_id"):
        failures.append("public quick case voice does not match its passport")
    if "No automatic browser speech fallback" not in str(public_voice.get("fallback", "")):
        failures.append("public quick case must explicitly forbid browser speech fallback")
    return failures


def validate(root: Path, files: list[str], policy_date: date) -> list[str]:
    failures: list[str] = []
    manifest_path = root / MANIFEST
    whitelist_path = root / WHITELIST
    exceptions_path = root / EXCEPTIONS
    inventory_path = root / LOCAL_INVENTORY

    for required in (manifest_path, whitelist_path, exceptions_path, inventory_path):
        if not required.is_file():
            failures.append(f"missing required asset-control file: {required.relative_to(root)}")
    if failures:
        return failures

    manifest = read_json(manifest_path)
    whitelist = read_json(whitelist_path)
    exceptions_doc = read_json(exceptions_path)
    inventory = read_json(inventory_path)
    if manifest.get("schema_version") != 1:
        failures.append("asset passport schema_version must be 1")
    if not isinstance(manifest.get("assets"), list):
        failures.append("asset passport assets must be an array")
        return failures

    allowed_licenses = set(whitelist.get("licenses", {}))
    exceptions = exceptions_doc.get("exceptions", [])
    if not isinstance(exceptions, list):
        failures.append("asset exceptions must be an array")
        exceptions = []

    tracked = set(files)
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    passed_ids: set[str] = set()

    for index, asset in enumerate(manifest["assets"]):
        prefix = f"asset[{index}]"
        if not isinstance(asset, dict):
            failures.append(f"{prefix}: must be an object")
            continue
        missing = REQUIRED_ASSET_FIELDS - set(asset)
        if missing:
            failures.append(f"{prefix}: missing fields: {', '.join(sorted(missing))}")
            continue
        asset_id = asset["id"]
        prefix = f"asset {asset_id or index}"
        if not isinstance(asset_id, str) or not ASSET_ID_RE.fullmatch(asset_id):
            failures.append(f"{prefix}: invalid id")
        elif asset_id in seen_ids:
            failures.append(f"{prefix}: duplicate id")
        else:
            seen_ids.add(asset_id)

        relative = asset["path"]
        if not isinstance(relative, str) or not safe_relative(relative):
            failures.append(f"{prefix}: path must be a safe repository-relative path")
            continue
        if relative in seen_paths:
            failures.append(f"{prefix}: duplicate path {relative}")
        seen_paths.add(relative)
        if relative not in tracked:
            failures.append(f"{prefix}: path is not tracked: {relative}")
        path = root / relative
        if not path.is_file():
            failures.append(f"{prefix}: missing file {relative}")
        elif sha256_file(path) != asset["sha256"]:
            failures.append(f"{prefix}: asset hash mismatch: {relative}")

        if asset["tier"] not in TIERS:
            failures.append(f"{prefix}: invalid tier {asset['tier']!r}")
        elif asset["tier"] != "green":
            failures.append(f"{prefix}: {asset['tier']} asset cannot be tracked in the public tree")
        if asset["kind"] not in ASSET_KINDS:
            failures.append(f"{prefix}: invalid kind {asset['kind']!r}")

        source = asset["source"]
        if not isinstance(source, dict) or source.get("type") not in SOURCE_TYPES or not source.get("revision"):
            failures.append(f"{prefix}: source requires a valid type and revision")

        rights = asset["rights"]
        if not isinstance(rights, dict) or not RIGHTS_FIELDS.issubset(rights):
            failures.append(f"{prefix}: rights must contain {', '.join(sorted(RIGHTS_FIELDS))}")
        elif any(rights[field] not in PERMISSIONS for field in RIGHTS_FIELDS):
            failures.append(f"{prefix}: rights contain an invalid permission")
        elif asset["tier"] == "green":
            for field in ("commercial", "public_redistribution", "modification"):
                if rights[field] != "allowed":
                    failures.append(f"{prefix}: green asset right {field} must be allowed")

        consent = asset["consent"]
        if not isinstance(consent, dict) or consent.get("portrait") == "required_missing" or consent.get("voice") == "required_missing":
            failures.append(f"{prefix}: required portrait or voice consent is missing")

        license_id = asset["license"]
        has_exception = any(
            isinstance(item, dict) and exception_matches(item, asset, policy_date, root)
            for item in exceptions
        )
        if license_id not in allowed_licenses and not has_exception:
            failures.append(f"{prefix}: license is not whitelisted and has no valid exception: {license_id}")

        evidence = asset["evidence"]
        if not isinstance(evidence, list) or not evidence:
            failures.append(f"{prefix}: at least one evidence record is required")
        else:
            for evidence_index, item in enumerate(evidence):
                ep = f"{prefix} evidence[{evidence_index}]"
                if not isinstance(item, dict) or not REQUIRED_EVIDENCE_FIELDS.issubset(item):
                    failures.append(f"{ep}: missing required fields")
                    continue
                evidence_path = item["path"]
                if not isinstance(evidence_path, str) or not safe_relative(evidence_path):
                    failures.append(f"{ep}: unsafe path")
                    continue
                full = root / evidence_path
                if not full.is_file():
                    failures.append(f"{ep}: missing evidence file {evidence_path}")
                elif not SHA256_RE.fullmatch(str(item["sha256"])) or sha256_file(full) != item["sha256"]:
                    failures.append(f"{ep}: evidence hash mismatch: {evidence_path}")

        if asset["attribution_required"] and not str(asset.get("attribution_text", "")).strip():
            failures.append(f"{prefix}: attribution is required but attribution_text is empty")
        if asset["tier"] == "green":
            passed_ids.add(asset_id)

    for relative in files:
        if is_managed_path(relative) and relative not in seen_paths:
            failures.append(f"managed asset has no passport: {relative}")

    local_required = {
        "path",
        "sha256",
        "tier",
        "source",
        "creator",
        "license",
        "rights",
        "consent",
        "evidence",
        "reason",
    }
    local_files = inventory.get("files", [])
    if not isinstance(local_files, list):
        failures.append("local-only inventory files must be an array")
        local_files = []
    for index, item in enumerate(local_files):
        prefix = f"local-only record[{index}]"
        if not isinstance(item, dict):
            failures.append(f"{prefix}: must be an object")
            continue
        missing = local_required - set(item)
        if missing:
            failures.append(f"{prefix}: missing fields: {', '.join(sorted(missing))}")
            continue
        if item["tier"] not in TIERS:
            failures.append(f"{prefix}: invalid tier")
        if not isinstance(item["path"], str) or not safe_relative(item["path"]):
            failures.append(f"{prefix}: unsafe path")
        if not isinstance(item["sha256"], str) or not SHA256_RE.fullmatch(item["sha256"]):
            failures.append(f"{prefix}: invalid sha256")
        local_rights = item["rights"]
        if not isinstance(local_rights, dict) or not RIGHTS_FIELDS.issubset(local_rights):
            failures.append(f"{prefix}: incomplete rights matrix")
        elif any(local_rights[field] not in PERMISSIONS for field in RIGHTS_FIELDS):
            failures.append(f"{prefix}: invalid rights permission")
        local_consent = item["consent"]
        if not isinstance(local_consent, dict):
            failures.append(f"{prefix}: consent must be an object")
        elif "required_missing" in {local_consent.get("portrait"), local_consent.get("voice")} and item["tier"] != "red":
            failures.append(f"{prefix}: missing identity consent must remain red")
        if item["license"] in {"NOASSERTION", "UNKNOWN", "", None} and item["tier"] != "red":
            failures.append(f"{prefix}: unknown license must remain red")

    path_patterns = inventory.get("restricted_path_globs", [])
    reference_tokens = inventory.get("restricted_reference_tokens", [])
    file_hashes = {
        item.get("sha256")
        for item in local_files
        if isinstance(item, dict) and item.get("sha256")
    }
    for relative in files:
        for pattern in path_patterns:
            if Path(relative).match(pattern):
                failures.append(f"restricted public path matched {pattern!r}: {relative}")
        path = root / relative
        if path.is_file() and sha256_file(path) in file_hashes:
            failures.append(f"file hash matches local-only inventory: {relative}")

    public_sample_roots = inventory.get("public_sample_roots", [])
    for relative in files:
        if not any(relative == sample or relative.startswith(sample.rstrip("/") + "/") for sample in public_sample_roots):
            continue
        path = root / relative
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for token in reference_tokens:
            if token.lower() in text.lower():
                failures.append(f"public sample references restricted token {token!r}: {relative}")

    attribution_path = root / ATTRIBUTION
    expected = render_attribution(manifest)
    if not attribution_path.is_file():
        failures.append(f"missing generated attribution file: {ATTRIBUTION}")
    elif attribution_path.read_text(encoding="utf-8") != expected:
        failures.append("attribution file is stale; run python scripts/check-assets.py --write-attribution")
    for asset in manifest["assets"]:
        if (
            asset.get("attribution_required")
            and asset.get("tier") == "green"
            and asset.get("attribution_text") not in expected
        ):
            failures.append(f"asset {asset.get('id')}: attribution text was not generated")

    register_path = root / REGISTER
    expected_register = render_register(manifest, inventory)
    if not register_path.is_file():
        failures.append(f"missing generated asset register: {REGISTER}")
    elif register_path.read_text(encoding="utf-8") != expected_register:
        failures.append("asset register is stale; run python scripts/check-assets.py --write-attribution")

    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--write-attribution", action="store_true")
    parser.add_argument("--policy-date", default=date.today().isoformat())
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        policy_date = date.fromisoformat(args.policy_date)
    except ValueError:
        print("policy date must be YYYY-MM-DD", file=sys.stderr)
        return 2

    try:
        files = tracked_files(root)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"Asset check could not enumerate tracked files: {error}", file=sys.stderr)
        return 2

    if args.write_attribution:
        manifest = read_json(root / MANIFEST)
        (root / ATTRIBUTION).write_text(render_attribution(manifest), encoding="utf-8")
        inventory = read_json(root / LOCAL_INVENTORY)
        (root / REGISTER).write_text(render_register(manifest, inventory), encoding="utf-8")

    manifest = read_json(root / MANIFEST)
    failures = validate(root, files, policy_date)
    failures.extend(validate_kokoro_records(root, manifest))
    if failures:
        print("Asset passport check failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print(
        f"Asset passport check passed: {len(manifest['assets'])} managed assets; "
        f"{sum(1 for item in manifest['assets'] if item['tier'] == 'green')} green; "
        "no red/yellow tracked public assets."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
