"""精调流水线（voice/model）路由（12 端点，从 main.py 拆出）。

「模型工厂」流程：新建 → 上传素材 → 训练 → demo 试听 → 版本调整 → 发布
RBAC：
  admin  全量 CRUD + 任意 train + publish/archive/delete 任何人的模型
  user   CRUD 自己的模型 + train 自己的 + 试听自己的 demo（不能 publish）
  guest  只读已发布列表 + 试听已发布 demo（不能创建/上传/训练）

_voice_model_dict helper 只在本域使用，随路由一起搬。
共享符号（voice_model_pg / voice_train_runner / require_role / ROLE_* /
_current_identity / _load_state / ROOT / DEFAULT_SAMPLE_RATE / log）走 api. 前缀，
保住测试对 api_main 的 monkeypatch（这些模块对象 patch 后 api.xxx 拿到同一实例）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from libs import nexusflow_auth, nexusflow_voice
from services.api import _app_ctx as api

router = APIRouter()


def _shared_dialogue():
    config = api._state.get("config")
    dialogue = getattr(config, "dialogue", None)
    return dialogue if nexusflow_voice.enabled(dialogue) else None


def _shared_model(mapping: dict[str, Any]) -> dict[str, Any]:
    return {
        "model_id": mapping["voice_model_version_id"],
        "account_id": mapping.get("account_id", ""),
        "persona_id": mapping.get("persona_id", ""),
        "project_id": mapping.get("project_id", ""),
        "name": "Shared voice " + mapping.get("persona_id", ""),
        "description": "NexusFlow stable voice model version",
        "state": "published",
        "base_engine": "cosyvoice",
        "train_mode": "shared",
        "ref_audio_path": "",
        "ref_audio_duration_s": 0,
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


def _shared_mapping(model_id: str) -> dict[str, Any] | None:
    for mapping in nexusflow_voice.list_mappings(api.ROOT):
        if mapping.get("voice_model_version_id") == model_id:
            return mapping
    return None


class VoiceModelCreateRequest(BaseModel):
    name: str
    description: str = ""
    base_engine: str = "cosyvoice2"     # cosyvoice2 | soulx_singer | gpt_sovits | rvc
    train_mode: str = "quick"           # quick（5~10min）| full（30min+）
    persona_id: str | None = None       # 绑定人格（飞升人格音色训练入口用）


class VoiceModelBindRequest(BaseModel):
    persona_id: str | None = None       # None/空 = 解绑


class VoiceModelUploadRequest(BaseModel):
    ref_audio_path: str
    duration_s: float
    ref_text: str
    extra_samples: list[dict] = []


class VoiceModelTrainRequest(BaseModel):
    executor: str = "placeholder"       # local_lora | cloud_gpu | placeholder
    train_config: dict = {}


def _voice_model_dict(m: api.voice_model_pg.VoiceModel) -> dict[str, Any]:
    return {
        "model_id": m.model_id, "account_id": m.account_id,
        "persona_id": m.persona_id,
        "name": m.name, "description": m.description,
        "state": m.state, "base_engine": m.base_engine, "train_mode": m.train_mode,
        "ref_audio_path": m.ref_audio_path,
        "ref_audio_duration_s": m.ref_audio_duration_s,
        "ref_text": m.ref_text,
        "extra_samples": m.extra_samples,
        "ckpt_path": m.ckpt_path, "train_meta": m.train_meta,
        "demo_audio_path": m.demo_audio_path, "demo_text": m.demo_text,
        "published_at": m.published_at.isoformat() if m.published_at else None,
        "published_by": m.published_by,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


@router.post("/voice/model")
def voice_model_create(req: VoiceModelCreateRequest, request: Request) -> dict[str, Any]:
    """新建音色模型。user+（guest 不能建）。"""
    api._load_state()
    account, _role = api.require_role(request, api.ROLE_USER)
    if _shared_dialogue() is not None:
        raise HTTPException(
            status_code=409,
            detail="共享模式请先上传人格参考音，由 NexusFlow 创建稳定 Profile/版本",
        )
    if req.persona_id:
        from libs import personas as _ps
        if req.persona_id not in _ps.list_personas():
            raise HTTPException(status_code=400,
                                detail=f"人格 {req.persona_id} 不存在")
    try:
        m = api.voice_model_pg.create(account, req.name, req.description,
                                      req.base_engine, req.train_mode,
                                      persona_id=req.persona_id)
    except api.voice_model_pg.VoiceModelError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "model": _voice_model_dict(m)}


@router.post("/voice/model/{model_id}/persona")
def voice_model_bind_persona(model_id: str, req: VoiceModelBindRequest,
                             request: Request) -> dict[str, Any]:
    """绑定/解绑人格（persona_id=null 解绑）。user+ 且属主（admin 任意）。"""
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    if _shared_dialogue() is not None:
        mapping = _shared_mapping(model_id)
        if mapping is None:
            raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
        if req.persona_id and req.persona_id != mapping.get("persona_id"):
            raise HTTPException(
                status_code=409,
                detail="共享模型的 persona 绑定不可跨作用域修改；请重新上传参考音",
            )
        return {"ok": True, "model": _shared_model(mapping), "storage": "nexusflow"}
    if role != api.ROLE_ADMIN and not api.voice_model_pg.is_owner(model_id, account):
        raise HTTPException(status_code=403, detail="只能改自己的模型")
    if req.persona_id:
        from libs import personas as _ps
        if req.persona_id not in _ps.list_personas():
            raise HTTPException(status_code=400,
                                detail=f"人格 {req.persona_id} 不存在")
    try:
        m = api.voice_model_pg.set_persona(model_id, req.persona_id, account)
    except api.voice_model_pg.VoiceModelNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True, "model": _voice_model_dict(m)}


@router.get("/voice/model/list")
def voice_model_list(request: Request, mine: bool = False,
                     state: str | None = None,
                     persona_id: str | None = None) -> dict[str, Any]:
    """列出音色模型。guest 只读已发布；user 自己的+已发布；admin 全部。"""
    api._load_state()
    account, role = api._current_identity(request)
    if _shared_dialogue() is not None:
        models = [
            _shared_model(item)
            for item in nexusflow_voice.list_mappings(api.ROOT)
            if (not persona_id or item.get("persona_id") == persona_id)
            and (not mine or item.get("account_id") == account)
        ]
        return {
            "ok": True,
            "models": models,
            "role": role,
            "account_id": account,
            "storage": "nexusflow",
        }
    try:
        if role == api.ROLE_ADMIN:
            models = api.voice_model_pg.list_models(state=state, persona_id=persona_id)
        elif role == api.ROLE_USER:
            if mine:
                models = api.voice_model_pg.list_models(account_id=account, state=state,
                                                        persona_id=persona_id)
            else:
                pub = api.voice_model_pg.list_models(published_only=True,
                                                     persona_id=persona_id)
                own = api.voice_model_pg.list_models(account_id=account, state=state,
                                                     persona_id=persona_id)
                seen = {m.model_id for m in own}
                models = own + [m for m in pub if m.model_id not in seen]
        else:  # guest
            models = api.voice_model_pg.list_models(published_only=True,
                                                    persona_id=persona_id)
    except Exception as e:                     # noqa: BLE001
        api.log.warning("音色列表读取失败（存储不可用）: %s", e)
        raise HTTPException(
            status_code=503,
            detail="存储暂不可用：PostgreSQL 未连接，请稍后重试")
    return {"ok": True, "models": [_voice_model_dict(m) for m in models],
            "role": role, "account_id": account}


@router.get("/voice/model/{model_id}")
def voice_model_get(model_id: str, request: Request) -> dict[str, Any]:
    """查看单个模型详情。admin 任意；user 自己的/已发布；guest 已发布。"""
    api._load_state()
    account, role = api._current_identity(request)
    if _shared_dialogue() is not None:
        mapping = _shared_mapping(model_id)
        if mapping is None:
            raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
        return {"ok": True, "model": _shared_model(mapping), "storage": "nexusflow"}
    m = api.voice_model_pg.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"模型 {model_id} 不存在")
    if role == api.ROLE_ADMIN:
        pass  # 全量可见
    elif role == api.ROLE_USER:
        if m.account_id != account and m.state != "published":
            raise HTTPException(status_code=403, detail="只能看自己的或已发布的")
    else:  # guest
        if m.state != "published":
            raise HTTPException(status_code=403, detail="仅已发布模型对访客可见")
    return {"ok": True, "model": _voice_model_dict(m)}


@router.post("/voice/model/{model_id}/upload")
def voice_model_upload(model_id: str, req: VoiceModelUploadRequest,
                       request: Request) -> dict[str, Any]:
    """上传参考音素材。user+ 且必须是模型属主（admin 可任意改）。"""
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    if _shared_dialogue() is not None:
        raise HTTPException(
            status_code=409,
            detail="共享模式不接受本机素材路径，请通过人格 voice-ref 上传参考音",
        )
    if role != api.ROLE_ADMIN and not api.voice_model_pg.is_owner(model_id, account):
        raise HTTPException(status_code=403, detail="只能改自己的模型")
    try:
        m = api.voice_model_pg.upload_ref(model_id, account,
                                          req.ref_audio_path, req.duration_s,
                                          req.ref_text, req.extra_samples)
    except api.voice_model_pg.VoiceModelNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (api.voice_model_pg.InvalidStateTransition,
            api.voice_model_pg.InsufficientMaterial) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "model": _voice_model_dict(m)}


@router.post("/voice/model/{model_id}/train")
def voice_model_train(model_id: str, req: VoiceModelTrainRequest,
                      request: Request) -> dict[str, Any]:
    """触发训练。user+ 且必须是属主（admin 可任意触发）。"""
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    shared = _shared_dialogue()
    if shared is not None:
        mapping = _shared_mapping(model_id)
        if mapping is None:
            raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
        try:
            provider = nexusflow_auth.provider_from_dialogue(shared)
            response = nexusflow_voice._json_request(
                "POST",
                str(shared.tts_nexusflow_url).rstrip("/")
                + f"/v1/voices/profiles/{mapping['voice_profile_id']}/training-jobs",
                provider,
                {
                    "engine": req.train_config.get("engine", "rvc"),
                    "executor": req.executor,
                    "config": req.train_config,
                },
                float(getattr(shared, "tts_nexusflow_timeout_s", 300.0) or 300.0),
            )
        except (RuntimeError, nexusflow_auth.NexusFlowAuthError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        job = response.get("training_job") or {}
        nexusflow_voice.record_training_job(
            api.ROOT, mapping["persona_id"], job.get("training_job_id", "")
        )
        return {
            "ok": True,
            "job_id": job.get("training_job_id", ""),
            "training_job": job,
            "storage": "nexusflow",
        }
    if role != api.ROLE_ADMIN and not api.voice_model_pg.is_owner(model_id, account):
        raise HTTPException(status_code=403, detail="只能训练自己的模型")
    executor = (req.executor or "").strip()
    cfg = dict(req.train_config or {})
    if executor == "rvc":
        if not str(cfg.get("dataset_dir") or "").strip():
            raise HTTPException(
                status_code=400,
                detail="RVC 训练必须提供 train_config.dataset_dir（音频目录）")
        cfg.setdefault("exp_name", model_id)
        if cfg.get("dry_run"):
            report = api.voice_train_runner.preflight(cfg)
            return {"ok": report["ok"], "dry_run": True,
                    "preflight": report,
                    "note": "RVC 预检完成（未真正训练）。"}
    try:
        job_id = api.voice_model_pg.start_train(model_id, account,
                                                executor=req.executor,
                                                train_config=cfg)
    except api.voice_model_pg.VoiceModelNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (api.voice_model_pg.InvalidStateTransition,
            api.voice_model_pg.InsufficientMaterial,
            api.voice_model_pg.VoiceModelError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    if executor == "rvc":
        api.voice_train_runner.start(job_id, model_id, account, cfg)
        return {"ok": True, "job_id": job_id,
                "note": "RVC 训练已启动（本机 GPU，串行执行）。"
                        "进度看 /voice/model/{id}/train/status。"}
    return {"ok": True, "job_id": job_id,
            "note": f"训练任务已入队（executor={req.executor}）。"
                    "placeholder 执行器尚未接入真实训练，任务会一直停在 "
                    "queued 不落权重；接本地 LoRA/云 GPU 才会有进度。"}


@router.post("/voice/model/{model_id}/train/cancel")
def voice_model_train_cancel(model_id: str, request: Request) -> dict[str, Any]:
    """请求中止该模型当前训练。user+ 且属主（admin 任意）。只置取消标志。"""
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    if role != api.ROLE_ADMIN and not api.voice_model_pg.is_owner(model_id, account):
        raise HTTPException(status_code=403, detail="只能取消自己的模型训练")
    if not api.voice_model_pg.get(model_id):
        raise HTTPException(status_code=404, detail=f"模型 {model_id} 不存在")
    active = api.voice_model_pg.get_active_job(model_id)
    if not active:
        return {"ok": True, "cancelled": False, "note": "没有进行中的训练"}
    api.voice_train_runner.cancel()
    return {"ok": True, "cancelled": True, "job_id": active.get("job_id"),
            "note": "已请求中止（执行器会在 1s 内杀进程并回写 cancelled）"}


@router.get("/voice/model/{model_id}/train/status")
def voice_model_train_status(model_id: str, request: Request) -> dict[str, Any]:
    """查询训练状态（当前 active job + 历史 job 列表）。"""
    api._load_state()
    account, role = api._current_identity(request)
    shared = _shared_dialogue()
    if shared is not None:
        mapping = _shared_mapping(model_id)
        if mapping is None:
            raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
        job_id = mapping.get("training_job_id", "")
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
            job = nexusflow_voice.training_status(shared, job_id)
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
    m = api.voice_model_pg.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"模型 {model_id} 不存在")
    if role == api.ROLE_GUEST and m.state != "published":
        raise HTTPException(status_code=403, detail="仅已发布模型对访客可见")
    if role == api.ROLE_USER and m.account_id != account and m.state != "published":
        raise HTTPException(status_code=403, detail="只能看自己的或已发布的")
    active = api.voice_model_pg.get_active_job(model_id)
    history = api.voice_model_pg.list_train_jobs(model_id, limit=20)
    return {"ok": True, "model_id": model_id, "state": m.state,
            "active_job": active, "history": history}


@router.get("/voice/model/{model_id}/demo")
def voice_model_demo(model_id: str, request: Request) -> dict[str, Any]:
    """试听 demo（30s 短音频）。guest 仅已发布；user 自己的/已发布；admin 任意。"""
    api._load_state()
    account, role = api._current_identity(request)
    shared = _shared_dialogue()
    if shared is not None:
        mapping = _shared_mapping(model_id)
        if mapping is None:
            raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
        text = "共享语音模型试听。"
        try:
            raw = nexusflow_voice.synthesize_demo(shared, mapping, text)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        import base64

        sample_rate = int.from_bytes(raw[24:28], "little") if raw[:4] == b"RIFF" else 0
        return {
            "ok": True,
            "model_id": model_id,
            "demo_text": text,
            "audio_b64": base64.b64encode(raw).decode(),
            "sample_rate": sample_rate or api.DEFAULT_SAMPLE_RATE,
            "storage": "nexusflow",
        }
    m = api.voice_model_pg.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"模型 {model_id} 不存在")
    if role == api.ROLE_GUEST and m.state != "published":
        raise HTTPException(status_code=403, detail="仅已发布模型对访客可见")
    if role == api.ROLE_USER and m.account_id != account and m.state != "published":
        raise HTTPException(status_code=403, detail="只能听自己的或已发布的")
    if not m.demo_audio_path:
        raise HTTPException(status_code=404, detail="暂无 demo（先训练）")
    demo_file = api.ROOT / m.demo_audio_path
    if not demo_file.is_file():
        raise HTTPException(status_code=404,
                            detail=f"demo 文件不存在: {m.demo_audio_path}")
    import base64
    raw = demo_file.read_bytes()
    # 采样率从 WAV 头读真实值：RVC 模型的 demo 是 40k，不是主链路的 48k。
    # 之前一律回 DEFAULT_SAMPLE_RATE，前端若拿这个字段播放就会变速。
    sr = int.from_bytes(raw[24:28], "little") if raw[:4] == b"RIFF" else 0
    audio_b64 = base64.b64encode(raw).decode()
    return {"ok": True, "model_id": model_id, "demo_text": m.demo_text,
            "audio_b64": audio_b64, "sample_rate": sr or api.DEFAULT_SAMPLE_RATE}


@router.post("/voice/model/{model_id}/publish")
def voice_model_publish(model_id: str, request: Request) -> dict[str, Any]:
    """发布：ready → published。**仅 admin**（审核动作，user 不能自发布）。"""
    api._load_state()
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    if _shared_dialogue() is not None:
        mapping = _shared_mapping(model_id)
        if mapping is None:
            raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
        return {
            "ok": True,
            "model": _shared_model(mapping),
            "note": "共享版本在上传参考音时已发布",
        }
    try:
        m = api.voice_model_pg.publish(model_id, account)
    except api.voice_model_pg.VoiceModelNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (api.voice_model_pg.InvalidStateTransition,
            api.voice_model_pg.VoiceModelError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "model": _voice_model_dict(m)}


@router.post("/voice/model/{model_id}/archive")
def voice_model_archive(model_id: str, request: Request) -> dict[str, Any]:
    """归档：任何非终态 → archived。属主或 admin。"""
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    if _shared_dialogue() is not None:
        raise HTTPException(
            status_code=409,
            detail="共享模型版本不可由产品归档；请通过 NexusFlow 生命周期接口处理",
        )
    if role != api.ROLE_ADMIN and not api.voice_model_pg.is_owner(model_id, account):
        raise HTTPException(status_code=403, detail="只能归档自己的模型")
    try:
        m = api.voice_model_pg.archive(model_id, account)
    except api.voice_model_pg.VoiceModelNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True, "model": _voice_model_dict(m)}


@router.delete("/voice/model/{model_id}")
def voice_model_delete(model_id: str, request: Request) -> dict[str, Any]:
    """硬删（含训练 job 级联）。仅 archived 状态可删；属主或 admin。"""
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    if _shared_dialogue() is not None:
        raise HTTPException(
            status_code=409,
            detail="共享模型不可由产品硬删除；审计和版本必须保留",
        )
    if role != api.ROLE_ADMIN and not api.voice_model_pg.is_owner(model_id, account):
        raise HTTPException(status_code=403, detail="只能删除自己的模型")
    try:
        api.voice_model_pg.delete(model_id, account)
    except api.voice_model_pg.VoiceModelNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except api.voice_model_pg.InvalidStateTransition as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "model_id": model_id, "deleted": True}


@router.get("/voice/model/{model_id}/audit")
def voice_model_audit(model_id: str, request: Request, limit: int = 50) -> dict[str, Any]:
    """模型操作历史（新→旧）。属主或 admin；已发布模型 guest 也能看公开历史。"""
    api._load_state()
    account, role = api._current_identity(request)
    shared = _shared_dialogue()
    if shared is not None:
        mapping = _shared_mapping(model_id)
        if mapping is None:
            raise HTTPException(status_code=404, detail=f"共享模型 {model_id} 不存在")
        try:
            events = nexusflow_voice.audit(
                shared, mapping["voice_profile_id"], limit=limit
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "ok": True,
            "model_id": model_id,
            "audit": events,
            "storage": "nexusflow",
        }
    m = api.voice_model_pg.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail=f"模型 {model_id} 不存在")
    if role == api.ROLE_GUEST and m.state != "published":
        raise HTTPException(status_code=403, detail="仅已发布模型对访客可见")
    if role == api.ROLE_USER and m.account_id != account and m.state != "published":
        raise HTTPException(status_code=403, detail="只能看自己的或已发布的")
    return {"ok": True, "model_id": model_id,
            "audit": api.voice_model_pg.list_audit(model_id, limit=limit)}
