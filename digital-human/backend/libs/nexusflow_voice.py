"""Digital-human adapter for shared NexusFlow voice assets.

This module stores only stable IDs and the reference transcript. Reference audio
and model artifacts never return to product-local paths. The metadata JSON is
only a product-to-shared-ID mapping, not a second voice control plane.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from libs import nexusflow_auth

_PERSONA_ID = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")


def _mapping_path(root: Path, persona_id: str) -> Path:
    if not _PERSONA_ID.fullmatch(persona_id or ""):
        raise ValueError("invalid persona_id")
    return root / "data" / "voice_nexusflow_refs" / (persona_id + ".json")


def _request(
    method: str,
    url: str,
    provider: nexusflow_auth.NexusFlowTokenProvider,
    *,
    body: bytes | None = None,
    content_type: str = "",
    timeout: float = 60.0,
) -> bytes:
    try:
        return provider.request(
            method,
            url,
            body=body,
            content_type=content_type,
            timeout=timeout,
        )
    except nexusflow_auth.NexusFlowAuthError as exc:
        raise RuntimeError(str(exc)) from exc


def _json_request(
    method: str,
    url: str,
    provider: nexusflow_auth.NexusFlowTokenProvider,
    payload: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    raw = _request(
        method,
        url,
        provider,
        body=body,
        content_type="application/json" if body is not None else "",
        timeout=timeout,
    )
    return json.loads(raw or b"{}")


def _upload_asset(
    base_url: str,
    provider: nexusflow_auth.NexusFlowTokenProvider,
    persona_id: str,
    raw: bytes,
    timeout: float,
) -> dict[str, Any]:
    boundary = "----ascent-" + uuid.uuid4().hex
    filename = persona_id + "-reference.wav"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode("ascii") + raw + f"\r\n--{boundary}--\r\n".encode("ascii")
    response = _request(
        "POST",
        base_url.rstrip("/") + "/v1/assets",
        provider,
        body=body,
        content_type=f"multipart/form-data; boundary={boundary}",
        timeout=timeout,
    )
    return json.loads(response)["asset"]


def upload_reference(
    root: Path,
    dialogue: Any,
    persona_id: str,
    raw: bytes,
    *,
    duration_ms: int = 0,
) -> dict[str, Any]:
    base_url = str(getattr(dialogue, "tts_nexusflow_url", "") or "")
    authorization_source = str(
        getattr(dialogue, "voice_nexusflow_authorization_source", "") or ""
    ).strip()
    if not base_url:
        raise RuntimeError("NexusFlow URL is not configured")
    if not authorization_source:
        raise RuntimeError(
            "dialogue.voice_nexusflow_authorization_source is required"
        )
    try:
        provider = nexusflow_auth.provider_from_dialogue(dialogue)
    except nexusflow_auth.NexusFlowAuthError as exc:
        raise RuntimeError(str(exc)) from exc
    timeout = float(getattr(dialogue, "tts_nexusflow_timeout_s", 300.0) or 300.0)
    asset = _upload_asset(base_url, provider, persona_id, raw, timeout)
    account_id = str(getattr(dialogue, "tts_nexusflow_account", "") or "")
    project_id = str(getattr(dialogue, "tts_nexusflow_project", "") or "")
    product_id = str(
        getattr(dialogue, "tts_nexusflow_product", "alt_cunningham")
        or "alt_cunningham"
    )
    engine = str(
        getattr(dialogue, "tts_nexusflow_engine", "voxcpm2") or "voxcpm2"
    ).strip().lower()
    if engine not in {"voxcpm2", "cosyvoice", "rvc"}:
        raise RuntimeError(
            "dialogue.tts_nexusflow_engine must be voxcpm2, cosyvoice or rvc"
        )
    profile = _json_request(
        "POST",
        base_url.rstrip("/") + "/v1/voices/profiles",
        provider,
        {
            "name": "Digital human " + persona_id,
            "description": "Migrated from digital-human persona reference",
            "account_id": account_id,
            "persona_id": persona_id,
            "project_id": project_id,
            "reference_asset_id": asset["asset_id"],
            "reference_source": "alt-cunningham persona upload",
            "authorization": {
                "status": "documented",
                "source": authorization_source,
            },
        },
        timeout,
    )["profile"]
    _json_request(
        "POST",
        base_url.rstrip("/")
        + f"/v1/voices/profiles/{profile['voice_profile_id']}/grants",
        provider,
        {
            "product_id": product_id,
            "account_id": account_id,
            "persona_id": persona_id,
            "project_id": project_id,
            "permissions": ["preview", "inference"],
        },
        timeout,
    )
    version = _json_request(
        "POST",
        base_url.rstrip("/")
        + f"/v1/voices/profiles/{profile['voice_profile_id']}/versions",
        provider,
        {
            "engine": engine,
            "mode": "zero_shot",
            "status": "ready",
            "metadata": {"source": "alt-cunningham persona reference"},
        },
        timeout,
    )["version"]
    version = _json_request(
        "POST",
        base_url.rstrip("/")
        + f"/v1/voices/profiles/{profile['voice_profile_id']}/versions/"
        + version["voice_model_version_id"]
        + "/publish",
        provider,
        {},
        timeout,
    )["version"]
    mapping = {
        "persona_id": persona_id,
        "reference_asset_id": asset["asset_id"],
        "voice_profile_id": profile["voice_profile_id"],
        "voice_model_version_id": version["voice_model_version_id"],
        "product_id": product_id,
        "account_id": account_id,
        "project_id": project_id,
        "transcript": "",
        "engine": engine,
        "reference_duration_ms": max(0, int(duration_ms)),
    }
    path = _mapping_path(root, persona_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return mapping


def load_mapping(root: Path, persona_id: str) -> dict[str, Any] | None:
    path = _mapping_path(root, persona_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def list_mappings(root: Path) -> list[dict[str, Any]]:
    folder = root / "data" / "voice_nexusflow_refs"
    if not folder.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(item, dict):
            items.append(item)
    return items


def find_mapping(root: Path, voice_model_version_id: str) -> dict[str, Any] | None:
    version_id = (voice_model_version_id or "").strip()
    if not version_id:
        return None
    for mapping in list_mappings(root):
        if mapping.get("voice_model_version_id") == version_id:
            return mapping
    return None


def get_reference(root: Path, dialogue: Any, persona_id: str) -> bytes:
    mapping = load_mapping(root, persona_id)
    if not mapping:
        raise FileNotFoundError(persona_id)
    base_url = str(getattr(dialogue, "tts_nexusflow_url", "") or "").rstrip("/")
    timeout = float(getattr(dialogue, "tts_nexusflow_timeout_s", 300.0) or 300.0)
    try:
        provider = nexusflow_auth.provider_from_dialogue(dialogue)
    except nexusflow_auth.NexusFlowAuthError as exc:
        raise RuntimeError(str(exc)) from exc
    return _request(
        "GET",
        base_url + "/v1/assets/" + mapping["reference_asset_id"],
        provider,
        timeout=timeout,
    )


def set_transcript(
    root: Path, persona_id: str, text: str
) -> dict[str, Any]:
    mapping = load_mapping(root, persona_id)
    if mapping is None:
        raise FileNotFoundError(persona_id)
    mapping["transcript"] = (text or "").strip()
    path = _mapping_path(root, persona_id)
    path.write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return mapping


def remove_mapping(root: Path, persona_id: str) -> bool:
    path = _mapping_path(root, persona_id)
    if path.is_file():
        path.unlink()
        return True
    return False


def audit(
    dialogue: Any, profile_id: str, limit: int = 100
) -> list[dict[str, Any]]:
    base_url = str(getattr(dialogue, "tts_nexusflow_url", "") or "").rstrip("/")
    timeout = float(getattr(dialogue, "tts_nexusflow_timeout_s", 300.0) or 300.0)
    try:
        provider = nexusflow_auth.provider_from_dialogue(dialogue)
    except nexusflow_auth.NexusFlowAuthError as exc:
        raise RuntimeError(str(exc)) from exc
    payload = _json_request(
        "GET",
        base_url
        + f"/v1/voices/audit?profile_id={profile_id}&limit={int(limit)}",
        provider,
        timeout=timeout,
    )
    events = payload.get("events") or []
    return events if isinstance(events, list) else []


def training_status(dialogue: Any, job_id: str) -> dict[str, Any]:
    base_url = str(getattr(dialogue, "tts_nexusflow_url", "") or "").rstrip("/")
    timeout = float(getattr(dialogue, "tts_nexusflow_timeout_s", 300.0) or 300.0)
    try:
        provider = nexusflow_auth.provider_from_dialogue(dialogue)
    except nexusflow_auth.NexusFlowAuthError as exc:
        raise RuntimeError(str(exc)) from exc
    return _json_request(
        "GET",
        base_url + "/v1/voices/training-jobs/" + job_id,
        provider,
        timeout=timeout,
    ).get("training_job") or {}


def record_training_job(
    root: Path, persona_id: str, job_id: str
) -> dict[str, Any] | None:
    mapping = load_mapping(root, persona_id)
    if mapping is None:
        return None
    mapping["training_job_id"] = job_id
    path = _mapping_path(root, persona_id)
    path.write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return mapping


def synthesize_demo(
    dialogue: Any, mapping: dict[str, Any], text: str
) -> bytes:
    base_url = str(getattr(dialogue, "tts_nexusflow_url", "") or "").rstrip("/")
    timeout = float(getattr(dialogue, "tts_nexusflow_timeout_s", 300.0) or 300.0)
    try:
        provider = nexusflow_auth.provider_from_dialogue(dialogue)
    except nexusflow_auth.NexusFlowAuthError as exc:
        raise RuntimeError(str(exc)) from exc
    output = _json_request(
        "POST",
        base_url + "/v1/audio/speech",
        provider,
        {
            "text": text,
            "voice_profile_id": mapping["voice_profile_id"],
            "voice_model_version_id": mapping["voice_model_version_id"],
            "product_id": mapping.get("product_id", "alt_cunningham"),
            "account_id": mapping.get("account_id", ""),
            "persona_id": mapping.get("persona_id", ""),
            "project_id": mapping.get("project_id", ""),
            "operation": "preview",
            "format": "wav",
        },
        timeout,
    )
    return _request(
        "GET",
        base_url + "/v1/assets/" + output["asset_id"],
        provider,
        timeout=timeout,
    )
