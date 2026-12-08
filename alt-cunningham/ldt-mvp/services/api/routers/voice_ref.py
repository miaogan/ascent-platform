"""人格参考音路由：TTS 零样本参考音的上传/逐字稿/试听/删除/清单。

目录与 WAV 头解析 helper、``_XB3_VOICES_DIR``（测试 patch 点）留 main.py，
router 经 ``api.`` 运行时代理访问。
"""
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from libs import nexusflow_voice
from services.api import _app_ctx as api

router = APIRouter()


def _shared_dialogue():
    config = api._state.get("config")
    dialogue = getattr(config, "dialogue", None)
    return dialogue if nexusflow_voice.enabled(dialogue) else None


@router.post("/persona/{persona_id}/voice-ref")
async def persona_voice_ref_upload(persona_id: str, request: Request) -> dict[str, Any]:
    """上传/替换某人格的 TTS 参考音（admin，raw WAV 字节，≤12MB）。

    建议 3~10 秒、单人、无背景音乐。上传后立刻生效：下一次合成会热切换
    参考音（_sync_tts_prompt），不用重启、不用重载模型。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import personas as _ps
    from libs.personas import PersonaIdError
    try:
        folder = api._voice_ref_dir(persona_id)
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

    shared = _shared_dialogue()
    if shared is not None:
        try:
            mapping = nexusflow_voice.upload_reference(
                api.ROOT, shared, persona_id, data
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

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "prompt.wav").write_bytes(data)
    txt = folder / "prompt.txt"
    api.log.info("参考音已上传: %s（%.1fs，%s bytes，逐字稿=%s）",
                 persona_id, dur, len(data), "有" if txt.is_file() else "无")
    return {"ok": True, "wav": f"/persona/{persona_id}/voice-ref",
            "duration_ms": int(dur * 1000), "bytes": len(data),
            "has_transcript": txt.is_file()}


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
    shared = _shared_dialogue()
    if shared is not None:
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
    from libs.personas import PersonaIdError
    try:
        folder = api._voice_ref_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not (folder / "prompt.wav").is_file():
        raise HTTPException(status_code=404, detail="先上传参考音，再写逐字稿")
    text = (req.text or "").strip()
    path = folder / "prompt.txt"
    if text:
        path.write_text(text + "\n", encoding="utf-8")
    elif path.is_file():
        path.unlink()
    return {"ok": True, "has_transcript": bool(text), "chars": len(text)}


@router.get("/persona/{persona_id}/voice-ref")
def persona_voice_ref_get(persona_id: str):
    """读取某人格的参考音（公开，前端试听/对比用）。没有 → 404。"""
    shared = _shared_dialogue()
    if shared is not None:
        try:
            raw = nexusflow_voice.get_reference(api.ROOT, shared, persona_id)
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
    from libs.personas import PersonaIdError
    try:
        folder = api._voice_ref_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    path = folder / "prompt.wav"
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"{persona_id} 没有上传过参考音")
    return FileResponse(path, media_type="audio/wav",
                        headers={"Cache-Control": "no-store"})


@router.delete("/persona/{persona_id}/voice-ref")
def persona_voice_ref_delete(persona_id: str, request: Request) -> dict[str, Any]:
    """删除参考音 + 逐字稿（admin）。之后回退全局参考音（_prompt_for 的回退链）。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    shared = _shared_dialogue()
    if shared is not None:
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
    from libs.personas import PersonaIdError
    try:
        folder = api._voice_ref_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    removed: list[str] = []
    for name in ("prompt.wav", "prompt.txt"):
        p = folder / name
        if p.is_file():
            p.unlink()
            removed.append(name)
    api.log.info("参考音已删除: %s（%s）", persona_id, removed or "无文件")
    return {"ok": True, "removed": removed}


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
    shared = _shared_dialogue()
    items: list[dict[str, Any]] = []
    missing: list[str] = []
    try:
        pids = sorted(_ps.list_personas())
    except Exception:                                     # noqa: BLE001
        pids = []
    for pid in pids:
        if shared is not None:
            mapping = nexusflow_voice.load_mapping(api.ROOT, pid)
            has_shared = mapping is not None
            if not has_shared:
                missing.append(pid)
            items.append({
                "persona_id": pid,
                "has_wav": has_shared,
                "has_transcript": bool((mapping or {}).get("transcript")),
                "duration_ms": 0,
                "bytes": 0,
                "transcript": (mapping or {}).get("transcript", ""),
                "storage": "nexusflow",
                "voice_profile_id": (mapping or {}).get("voice_profile_id", ""),
                "voice_model_version_id": (mapping or {}).get(
                    "voice_model_version_id", ""
                ),
            })
            continue
        folder = api._XB3_VOICES_DIR / pid
        wav = folder / "prompt.wav"
        txt = folder / "prompt.txt"
        has_wav = wav.is_file()
        dur, size, transcript = 0.0, 0, ""
        if has_wav:
            try:
                data = wav.read_bytes()
                size = len(data)
                dur = api._wav_duration_s(data)
            except OSError:
                has_wav = False
        if has_wav and txt.is_file():
            try:
                transcript = txt.read_text(encoding="utf-8").strip()
            except OSError:
                transcript = ""
        if not has_wav:
            missing.append(pid)
        items.append({"persona_id": pid, "has_wav": has_wav,
                      "has_transcript": bool(transcript),
                      "duration_ms": int(dur * 1000), "bytes": size,
                      "transcript": transcript})
    return {"items": items, "missing": sorted(set(missing)), "count": len(items)}
