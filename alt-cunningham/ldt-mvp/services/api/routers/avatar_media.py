"""Strict digital-human media orchestration over the shared VoxCPM2 runtime."""

from __future__ import annotations

import asyncio
import base64
import os
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from libs import nexusflow_auth
from libs.avatar_media import (
    AvatarMediaError,
    AvatarMediaInvalid,
    AvatarMediaNotFound,
    AvatarMediaStore,
    build_media_frames,
    preview_html,
)
from services.api import _app_ctx as api

router = APIRouter()


class AvatarMediaRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    expr: str | None = None
    intensity: float | None = None
    persona_id: str = ""
    account_id: str = ""
    project_id: str = ""
    voice_profile_id: str = Field(min_length=1, max_length=128)
    voice_model_version_id: str = Field(min_length=1, max_length=128)
    reference_asset_id: str = Field(min_length=1, max_length=128)


def _store() -> AvatarMediaStore:
    existing = api._state.get("avatar_media_store")
    if existing is not None:
        return existing
    root = api._state.get("avatar_media_path")
    if not root:
        root = os.environ.get(
            "LDT_AVATAR_MEDIA_DIR",
            str(Path(api.ROOT) / "data" / "avatar_media"),
        )
    store = AvatarMediaStore(root)
    api._state["avatar_media_store"] = store
    return store


def _make_tts(req: AvatarMediaRequest):
    d = api._state["config"].dialogue
    base_url = str(getattr(d, "tts_nexusflow_url", "") or "").strip()
    if not base_url:
        raise HTTPException(
            status_code=503,
            detail="AVATAR_TTS_UNAVAILABLE: NexusFlow URL is not configured",
        )
    try:
        token_provider = nexusflow_auth.provider_from_dialogue(d)
    except nexusflow_auth.NexusFlowAuthError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"AVATAR_TTS_UNAVAILABLE: {exc}",
        ) from exc
    configured, why = token_provider.configured()
    if not configured:
        raise HTTPException(
            status_code=503,
            detail=f"AVATAR_TTS_UNAVAILABLE: {why}",
        )
    from services.audio.tts import NexusFlowTTS

    engine = NexusFlowTTS(
        base_url=base_url,
        voice_profile_id=req.voice_profile_id,
        voice_model_id=req.voice_model_version_id,
        token_provider=token_provider,
        product_id="alt_cunningham",
        account_id=req.account_id,
        persona_id=req.persona_id,
        project_id=req.project_id,
        timeout=float(getattr(d, "tts_nexusflow_timeout_s", 300.0) or 300.0),
        log=api.log,
    )
    return engine


def _record_urls(record: dict[str, Any]) -> dict[str, Any]:
    return {
        **record,
        "audio_url": f"/avatar/media/{record['media_id']}/audio",
        "frames_url": f"/avatar/media/{record['media_id']}/frames",
        "preview_url": f"/avatar/media/{record['media_id']}/preview",
    }


@router.post("/avatar/media", status_code=201)
async def create_avatar_media(
    req: AvatarMediaRequest, request: Request
) -> dict[str, Any]:
    """Generate, persist and broadcast one complete avatar speech asset."""
    api._load_state()
    owner, _role = api.require_role(request, api.ROLE_USER)
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    if req.expr is not None and req.expr not in api.EMOTION_LABELS:
        raise HTTPException(
            status_code=400,
            detail=f"expr 必须是 {sorted(api.EMOTION_LABELS)} 之一",
        )
    engine = _make_tts(req)
    media_id = str(uuid.uuid4())
    hub = api._drive_hub()
    api._clear_tts_outbox()
    try:
        duration_ms = await asyncio.to_thread(
            hub.speak,
            text,
            expr=req.expr,
            intensity=req.intensity,
            persona_id=req.persona_id or None,
            request_id=media_id,
            tts_override=engine,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"AVATAR_TTS_UNAVAILABLE: {exc}",
        ) from exc
    audio = hub._last_tts
    source_asset_ids = list(
        getattr(hub, "_last_source_asset_ids", [])
        or getattr(engine, "last_asset_ids", [])
        or []
    )
    if duration_ms <= 0 or audio is None:
        raise HTTPException(
            status_code=503,
            detail="AUDIO_SYNTHESIS_FAILED: no real audio was produced",
        )
    if not source_asset_ids:
        raise HTTPException(
            status_code=503,
            detail="VOICE_OUTPUT_ASSET_MISSING: NexusFlow returned no stable asset ID",
        )
    wav_b64, actual_duration_ms = audio
    try:
        wav_bytes = base64.b64decode(wav_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=503,
            detail=f"AUDIO_DECODE_FAILED: {exc}",
        ) from exc
    spoken = str(getattr(hub, "_last_spoken_text", "") or text)
    # The compliance prefix is included in the real audio and therefore must
    # drive the same viseme timeline. The hub records the exact spoken text via
    # its active viseme track; the public text remains the requested line.
    expr = str(hub._expr)
    frames = build_media_frames(
        spoken,
        duration_ms=int(actual_duration_ms),
        expr=expr,
        request_id=media_id,
    )
    try:
        record = _store().create(
            media_id=media_id,
            owner_account_id=owner,
            text=text,
            expr=expr,
            persona_id=req.persona_id,
            account_id=req.account_id,
            project_id=req.project_id,
            voice_profile_id=req.voice_profile_id,
            voice_model_version_id=req.voice_model_version_id,
            reference_asset_id=req.reference_asset_id,
            source_asset_ids=source_asset_ids,
            audio=wav_bytes,
            frames=frames,
            engine=engine.describe(),
        )
    except AvatarMediaInvalid as exc:
        raise HTTPException(
            status_code=503,
            detail=f"AVATAR_MEDIA_INVALID: {exc}",
        ) from exc
    except (AvatarMediaError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail=f"AVATAR_MEDIA_STORE_UNAVAILABLE: {exc}",
        ) from exc

    await api._broadcast(
        {
            "type": "started",
            "media_id": record["media_id"],
            "request_id": record["media_id"],
            "duration_ms": record["duration_ms"],
            "expr": record["expr"],
            "source": "nexusflow",
        }
    )
    api._queue_tts_audio(
        wav_b64,
        record["duration_ms"],
        record["expr"],
        media_id=record["media_id"],
        source_asset_ids=record["source_asset_ids"],
    )
    return _record_urls(record)


@router.get("/avatar/media")
def list_avatar_media(request: Request, limit: int = 20) -> dict[str, Any]:
    api._load_state()
    owner, _role = api.require_role(request, api.ROLE_USER)
    return {"items": _store().list(owner, limit=limit)}


@router.get("/avatar/media/{media_id}")
def get_avatar_media(media_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    owner, _role = api.require_role(request, api.ROLE_USER)
    try:
        return _record_urls(_store().get(media_id, owner))
    except AvatarMediaNotFound as exc:
        raise HTTPException(status_code=404, detail="media not found") from exc


@router.get("/avatar/media/{media_id}/audio")
def get_avatar_media_audio(media_id: str, request: Request) -> FileResponse:
    api._load_state()
    owner, _role = api.require_role(request, api.ROLE_USER)
    try:
        record = _store().get(media_id, owner)
        path = _store().audio_path(media_id, owner)
    except AvatarMediaNotFound as exc:
        raise HTTPException(status_code=404, detail="media not found") from exc
    return FileResponse(
        path,
        media_type=record["mime_type"],
        filename=f"{media_id}.wav",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/avatar/media/{media_id}/frames")
def get_avatar_media_frames(media_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    owner, _role = api.require_role(request, api.ROLE_USER)
    try:
        record = _store().get(media_id, owner)
        frames = _store().frames(media_id, owner)
    except AvatarMediaNotFound as exc:
        raise HTTPException(status_code=404, detail="media not found") from exc
    return {
        "media_id": media_id,
        "request_id": media_id,
        "frame_summary": record["frame_summary"],
        "frames": frames,
    }


@router.get("/avatar/media/{media_id}/preview", response_class=HTMLResponse)
def get_avatar_media_preview(media_id: str, request: Request) -> HTMLResponse:
    api._load_state()
    owner, _role = api.require_role(request, api.ROLE_USER)
    try:
        record = _store().get(media_id, owner)
        audio = _store().audio_bytes(media_id, owner)
        frames = _store().frames(media_id, owner)
    except AvatarMediaNotFound as exc:
        raise HTTPException(status_code=404, detail="media not found") from exc
    return HTMLResponse(
        preview_html(record, audio, frames),
        headers={
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": (
                "default-src 'none'; img-src data:; media-src data:; "
                "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )
