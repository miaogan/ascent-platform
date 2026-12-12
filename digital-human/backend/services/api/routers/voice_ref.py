"""人格参考音路由：只维护 NexusFlow 稳定参考资产与 Profile/版本映射。

产品不再写入本地参考音目录，也不拥有第二套语音状态机。
"""
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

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


@router.post("/persona/{persona_id}/voice-ref")
async def persona_voice_ref_upload(persona_id: str, request: Request) -> dict[str, Any]:
    """上传/替换某人格的 TTS 参考音（admin，raw WAV 字节，≤12MB）。

    建议 3~10 秒、单人、无背景音乐。上传后创建稳定 NexusFlow 参考资产、
    Profile 和已发布版本；产品只保存这些 ID 与授权作用域。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    from libs.personas import PersonaIdError
    try:
        _ = api._persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if persona_id not in _ps.list_personas():
        raise HTTPException(status_code=404,
                            detail=f"人格档案不存在: {persona_id}（先保存人格再上传参考音）")

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > api._VOICE_REF_MAX_BYTES:
        raise HTTPException(status_code=413, detail="参考音不能超过 12MB")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="请求体为空（应直接发送 wav 字节）")
    if len(data) > api._VOICE_REF_MAX_BYTES:
        raise HTTPException(status_code=413, detail="参考音不能超过 12MB")
    dur = api._wav_duration_s(data)
    if dur <= 0:
        raise HTTPException(status_code=415,
                            detail="不是合法 WAV（需要 RIFF/WAVE 头与非空 data 块）")
    if dur < 1.0:
        raise HTTPException(status_code=400,
                            detail=f"参考音太短（{dur:.1f}s），建议 3~10 秒")
    if dur > 30.0:
        # CosyVoice 的 speech tokenizer 硬上限就是 30s（超了推理期直接
        # AssertionError，表现为"合成卡死"）。入库前拦住，别等到合成才炸。
        raise HTTPException(status_code=400,
                            detail=f"参考音太长（{dur:.1f}s），CosyVoice 上限 30s，请裁剪到 3~10 秒")

    try:
        mapping = nexusflow_voice.upload_reference(
            api.ROOT,
            _dialogue(),
            persona_id,
            data,
            duration_ms=int(dur * 1000),
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "ok": True,
        "wav": f"/persona/{persona_id}/voice-ref",
        "duration_ms": int(dur * 1000),
        "bytes": len(data),
        "has_transcript": False,
        "storage": "nexusflow",
        "voice_profile_id": mapping["voice_profile_id"],
        "voice_model_version_id": mapping["voice_model_version_id"],
        "reference_asset_id": mapping["reference_asset_id"],
    }


@router.put("/persona/{persona_id}/voice-ref/transcript")
def persona_voice_ref_transcript(persona_id: str, req: api.VoiceRefTranscriptRequest,
                                 request: Request) -> dict[str, Any]:
    """写/清参考音的逐字稿（admin）。

    有逐字稿 → 零样本（音色+语气最贴）；留空 → 跨语种（只借音色）。
    后者是给「外语原声且没有逐字稿」的人格用的——硬塞空转录走零样本会
    整体幻觉（见 services/audio/tts.py 文件头）。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    try:
        mapping = nexusflow_voice.set_transcript(
            api.ROOT, persona_id, req.text or ""
        )
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="先上传共享参考音") from exc
    return {
        "ok": True,
        "has_transcript": bool(mapping["transcript"]),
        "chars": len(mapping["transcript"]),
        "storage": "nexusflow",
    }


@router.get("/persona/{persona_id}/voice-ref")
def persona_voice_ref_get(persona_id: str):
    """读取某人格的参考音（公开，前端试听/对比用）。没有 → 404。"""
    try:
        raw = nexusflow_voice.get_reference(api.ROOT, _dialogue(), persona_id)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail=f"{persona_id} 没有共享参考音"
        ) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return Response(
        raw,
        media_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/persona/{persona_id}/voice-ref")
def persona_voice_ref_delete(persona_id: str, request: Request) -> dict[str, Any]:
    """解除人格到共享声音版本的映射（admin）；共享资产和审计记录保留。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    try:
        removed = nexusflow_voice.remove_mapping(api.ROOT, persona_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "removed": ["shared_mapping"] if removed else [],
        "storage": "nexusflow",
        "note": "共享资产与审计记录保留；仅解除该人格的映射",
    }


@router.get("/voice-ref/list")
def voice_ref_list(request: Request) -> dict[str, Any]:
    """全部人格的参考音清单（admin）：谁有 wav / 谁有逐字稿 / 谁缺。

    飞升页用它显示「缺参考音」提示——没有这张表，用户只能一个个点开看，
    而缺参考音的人格会**静默**用全局音色说话，听不出来是谁的问题。
    带逐字稿内容是为了编辑弹窗能原样回填（admin 才有权看）。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    items: list[dict[str, Any]] = []
    missing: list[str] = []
    try:
        pids = sorted(_ps.list_personas())
    except Exception:                                     # noqa: BLE001
        pids = []
    for pid in pids:
        mapping = nexusflow_voice.load_mapping(api.ROOT, pid)
        has_shared = mapping is not None
        if not has_shared:
            missing.append(pid)
        items.append({
            "persona_id": pid,
            "has_wav": has_shared,
            "has_transcript": bool((mapping or {}).get("transcript")),
            "duration_ms": int((mapping or {}).get("reference_duration_ms", 0)),
            "bytes": 0,
            "transcript": (mapping or {}).get("transcript", ""),
            "storage": "nexusflow",
            "voice_profile_id": (mapping or {}).get("voice_profile_id", ""),
            "voice_model_version_id": (mapping or {}).get(
                "voice_model_version_id", ""
            ),
        })
    return {"items": items, "missing": sorted(set(missing)), "count": len(items)}
