"""语音试听台 + 情绪驾驶舱路由（4 端点，从 main.py 拆出）。

唯一能"听到声音"的页面：输入文本 → 合成 wav → 前端播放；
以及带指定情绪说话（/drive/emotion），广播到 /ws/drive 实时变脸+变语气。

共享符号（_drive_hub / _gate_output / _clear_tts_outbox / _queue_tts_audio /
EMOTION_LABELS 等）一律走 ``api.`` 前缀以保住 monkeypatch。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


@router.post("/tts/speak")
def tts_speak(req: api.TtsSpeakRequest, request: Request) -> dict[str, Any]:
    """合成一句文本成 wav（base64）。可选顺手让数字人开口（broadcast=True）。

    复用 _DriveHub._synth_tts（情绪韵律、按句合成、切空白、缺口 PCM 补全）。
    TTS 合成**耗算力** → user+。
    """
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    if req.expr is not None and req.expr not in api.EMOTION_LABELS:
        raise HTTPException(status_code=400,
                            detail=f"expr 必须是 {sorted(api.EMOTION_LABELS)} 之一")
    hub = api._drive_hub()
    if req.broadcast:
        # 红线过闸（批 3）：广播=数字人对公开场景开口，命中即拦
        text, hit = api._gate_output(text, actor="tts_speak")
        if not hit.ok:
            return {"ok": True, "blocked": True, "category": hit.category,
                    "text": text, "broadcast": True, "has_audio": False,
                    "audio_b64": "", "note": "内容触发红线，已替换为话术"}
        # 全链路：口型 + 情绪 + 音频，广播到 /ws/drive，数字人真的开口
        api._clear_tts_outbox()                       # 新的一句抢播：丢掉还没播的旧句
        dur = hub.speak(text, expr=req.expr, intensity=req.intensity,
                        persona_id=req.persona_id)
        audio = hub._last_tts                              # noqa: SLF001
        if audio:
            api._queue_tts_audio(audio[0], audio[1], hub._expr)  # noqa: SLF001
        return {"ok": True, "duration_ms": int(dur), "expr": hub._expr,  # noqa: SLF001
                "broadcast": True, "has_audio": audio is not None,
                "audio_b64": audio[0] if audio else ""}
    # 只试听不开口：直接合成，不动口型轨。
    if req.expr is not None:
        hub._expr_forced = True                          # noqa: SLF001
        hub._expr = req.expr                             # noqa: SLF001
        hub._expr_intensity = (0.85 if req.intensity is None
                               else max(0.0, min(1.0, float(req.intensity))))  # noqa: SLF001
    else:
        hub._expr_forced = False                         # noqa: SLF001
    dur_ms, wav_b64, _announce = hub._synth_tts(text, persona_id=req.persona_id)  # noqa: SLF001
    if not wav_b64:
        raise HTTPException(status_code=503,
                            detail="TTS 引擎未就绪或未产出音频（见服务端日志）")
    return {"ok": True, "duration_ms": dur_ms, "expr": req.expr or "auto",
            "broadcast": False, "has_audio": True, "audio_b64": wav_b64,
            "sample_rate": api.DEFAULT_SAMPLE_RATE}


@router.post("/tts/stop")
async def tts_stop(request: Request) -> dict[str, Any]:
    """打断当前说话：清空待播队列 + 停口型，并广播 stop 让各端停掉正在播的音频。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    cleared = api._clear_tts_outbox()
    api._drive_hub().stop_speaking()
    await api._broadcast({"type": "stop", "reason": "user", "ts_ms": api._now_ms()})
    return {"ok": True, "cleared": cleared}


@router.post("/drive/emotion")
def drive_emotion(req: api.DriveEmotionRequest, request: Request) -> dict[str, Any]:
    """带指定情绪说一句话，广播到 /ws/drive（情绪演绎驱动开口，耗算力 → user+）。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    if req.expr not in api.EMOTION_LABELS:
        raise HTTPException(status_code=400,
                            detail=f"expr 必须是 {sorted(api.EMOTION_LABELS)} 之一")
    hub = api._drive_hub()
    dur = hub.speak(text, expr=req.expr, intensity=req.intensity)
    audio = hub._last_tts                                  # noqa: SLF001
    if audio:
        api._queue_tts_audio(audio[0], audio[1], hub._expr)  # noqa: SLF001
    return {"ok": True, "expr": req.expr, "duration_ms": int(dur),
            "has_audio": audio is not None,
            "intensity": round(hub._expr_intensity, 3)}      # noqa: SLF001


@router.get("/drive/emotions")
def drive_emotions() -> dict[str, Any]:
    """情绪标签清单（前端按钮网格用）。RBAC：公开端点（guest 可看）。"""
    return {"emotions": sorted(api.EMOTION_LABELS)}
