"""Read/bind adapter for shared NexusFlow voice profile versions.

The digital-human product no longer owns a voice model state machine, training
runner, local reference store, or product-local model lifecycle. This router
keeps only the product-facing list/detail/preview/bind operations that existing
UI and IP-project bindings need, backed by stable NexusFlow IDs.
"""
from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from libs import nexusflow_voice
from services.api import _app_ctx as api

router = APIRouter()


def _dialogue():
    api._load_state()
    config = api._state.get("config")
    dialogue = getattr(config, "dialogue", None)
    if dialogue is None:
        raise HTTPException(status_code=503, detail="数字人配置未加载")
    return dialogue


class VoiceModelBindRequest(BaseModel):
    persona_id: str | None = None


def _shared_model(mapping: dict[str, Any]) -> dict[str, Any]:
    return {
        "model_id": mapping["voice_model_version_id"],
        "account_id": mapping.get("account_id", ""),
        "persona_id": mapping.get("persona_id", ""),
        "project_id": mapping.get("project_id", ""),
        "name": "Shared voice " + mapping.get("persona_id", ""),
        "description": "NexusFlow stable voice model version",
        "state": "published",
        "base_engine": mapping.get("engine", "voxcpm2"),
        "train_mode": "shared",
        "ref_audio_path": "",
        "ref_audio_duration_s": (
            float(mapping.get("reference_duration_ms", 0)) / 1000.0
        ),
        "ref_text": mapping.get("transcript", ""),
        "extra_samples": [],
        "ckpt_path": "",
        "train_meta": {
            "storage": "nexusflow",
            "voice_profile_id": mapping["voice_profile_id"],
            "voice_model_version_id": mapping["voice_model_version_id"],
            "reference_asset_id": mapping["reference_asset_id"],
            "account_id": mapping.get("account_id", ""),
            "project_id": mapping.get("project_id", ""),
        },
        "demo_audio_path": "",
        "demo_text": "",
        "published_at": None,
        "published_by": "",
        "created_at": None,
        "updated_at": None,
    }


def _mapping(model_id: str) -> dict[str, Any]:
    mapping = nexusflow_voice.find_mapping(api.ROOT, model_id)
    if mapping is None:
        raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
    return mapping


def _can_read(mapping: dict[str, Any], account: str, role: str) -> bool:
    if role == api.ROLE_ADMIN:
        return True
    if role == api.ROLE_GUEST:
        return mapping.get("state", "published") == "published"
    return mapping.get("account_id") == account or mapping.get(
        "state", "published"
    ) == "published"


def _product_owned_error(action: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=(
            f"{action}已迁移到 NexusFlow 语音工作台；数字人只引用稳定 "
            "Profile/版本/产物 ID，不维护本地语音控制面"
        ),
    )


@router.post("/voice/model")
def voice_model_create(request: Request) -> dict[str, Any]:
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    raise _product_owned_error("新建/训练声音")


@router.post("/voice/model/{model_id}/persona")
def voice_model_bind_persona(
    model_id: str, req: VoiceModelBindRequest, request: Request
) -> dict[str, Any]:
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    mapping = _mapping(model_id)
    if not _can_read(mapping, account, role):
        raise HTTPException(status_code=403, detail="无权访问该共享模型")
    if req.persona_id and req.persona_id != mapping.get("persona_id"):
        raise HTTPException(
            status_code=409,
            detail="共享模型的 persona 作用域不可在产品内改写；请重新上传参考音",
        )
    return {"ok": True, "model": _shared_model(mapping), "storage": "nexusflow"}


@router.get("/voice/model/list")
def voice_model_list(
    request: Request,
    mine: bool = False,
    state: str | None = None,
    persona_id: str | None = None,
) -> dict[str, Any]:
    api._load_state()
    account, role = api._current_identity(request)
    models: list[dict[str, Any]] = []
    for mapping in nexusflow_voice.list_mappings(api.ROOT):
        if not _can_read(mapping, account, role):
            continue
        if persona_id and mapping.get("persona_id") != persona_id:
            continue
        if mine and mapping.get("account_id") != account:
            continue
        if state and mapping.get("state", "published") != state:
            continue
        models.append(_shared_model(mapping))
    return {
        "ok": True,
        "models": models,
        "role": role,
        "account_id": account,
        "storage": "nexusflow",
    }


@router.get("/voice/model/{model_id}")
def voice_model_get(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    account, role = api._current_identity(request)
    mapping = _mapping(model_id)
    if not _can_read(mapping, account, role):
        raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
    return {"ok": True, "model": _shared_model(mapping), "storage": "nexusflow"}


@router.post("/voice/model/{model_id}/upload")
def voice_model_upload(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    _mapping(model_id)
    raise HTTPException(
        status_code=409,
        detail="共享模式不接受本机素材路径，请通过人格 voice-ref 上传参考音",
    )


@router.post("/voice/model/{model_id}/train")
def voice_model_train(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    _mapping(model_id)
    raise _product_owned_error("训练")


@router.post("/voice/model/{model_id}/train/cancel")
def voice_model_train_cancel(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    _mapping(model_id)
    raise _product_owned_error("取消训练")


@router.get("/voice/model/{model_id}/train/status")
def voice_model_train_status(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    account, role = api._current_identity(request)
    mapping = _mapping(model_id)
    if not _can_read(mapping, account, role):
        raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
    job_id = str(mapping.get("training_job_id") or "")
    if not job_id:
        return {
            "ok": True,
            "model_id": model_id,
            "state": "published",
            "active_job": None,
            "history": [],
            "storage": "nexusflow",
        }
    try:
        job = nexusflow_voice.training_status(_dialogue(), job_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "ok": True,
        "model_id": model_id,
        "state": "training" if job.get("status") in ("queued", "running") else "ready",
        "active_job": job,
        "history": [job],
        "storage": "nexusflow",
    }


@router.get("/voice/model/{model_id}/demo")
def voice_model_demo(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    account, role = api._current_identity(request)
    mapping = _mapping(model_id)
    if not _can_read(mapping, account, role):
        raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
    text = "共享语音模型试听。"
    try:
        raw = nexusflow_voice.synthesize_demo(_dialogue(), mapping, text)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    sample_rate = int.from_bytes(raw[24:28], "little") if raw[:4] == b"RIFF" else 0
    return {
        "ok": True,
        "model_id": model_id,
        "demo_text": text,
        "audio_b64": base64.b64encode(raw).decode(),
        "sample_rate": sample_rate or api.DEFAULT_SAMPLE_RATE,
        "storage": "nexusflow",
    }


@router.post("/voice/model/{model_id}/publish")
def voice_model_publish(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    mapping = _mapping(model_id)
    return {
        "ok": True,
        "model": _shared_model(mapping),
        "note": "共享版本在上传参考音时已发布",
        "storage": "nexusflow",
    }


@router.post("/voice/model/{model_id}/archive")
def voice_model_archive(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    _mapping(model_id)
    raise _product_owned_error("归档")


@router.delete("/voice/model/{model_id}")
def voice_model_delete(model_id: str, request: Request) -> dict[str, Any]:
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    _mapping(model_id)
    raise _product_owned_error("硬删除")


@router.get("/voice/model/{model_id}/audit")
def voice_model_audit(
    model_id: str, request: Request, limit: int = 50
) -> dict[str, Any]:
    api._load_state()
    account, role = api._current_identity(request)
    mapping = _mapping(model_id)
    if not _can_read(mapping, account, role):
        raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
    try:
        events = nexusflow_voice.audit(
            _dialogue(), mapping["voice_profile_id"], limit=limit
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "ok": True,
        "model_id": model_id,
        "audit": events,
        "storage": "nexusflow",
    }
