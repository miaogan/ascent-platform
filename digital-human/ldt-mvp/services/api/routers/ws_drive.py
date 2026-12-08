"""口型驱动帧流 WS：/ws/drive。

全链路最敏感的通道（50Hz 帧调度 + TTS 抢播 + 音频广播）。所有全局状态
（hub / 客户端集合 / outbox / 解码与广播 helper）留 main，router 经 ``api.``
访问；message handler 内嵌在本路由内，不复制任何状态。
"""
import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from services.api import _app_ctx as api

router = APIRouter()


@router.websocket("/ws/drive")
async def ws_drive(ws: WebSocket) -> None:
    """口型驱动通道：服务端按固定帧率推驱动量，客户端推"说什么/什么音频"。

    为什么推"驱动量"而不是"画面"
    ----------------------------
    虚拟主播（Live2D / VRM）从不逐帧生成画面——只吃一个开口度 + 几个表情权重，
    渲染交给前端 GPU。于是后端不必跑 Wav2Lip、不必传 720p 帧，
    显存和带宽都省掉，还能出全身与待机动作（静态图 + 嘴动做不到这点）。

    协议（全部 JSON 文本帧）
    ------------------------
    客户端 → 服务端：
        {"type": "speak", "text": "...", "expr": "excited"?, "intensity": 0.8?}
            让数字人"说"这段文本。没音频时走合成包络（source="synthetic"）。
            两者都不给 → 后端逐句自己分析情绪（语气来源：显式 > 自动）。
        {"type": "audio", "pcm_b64": "...", "sample_rate": 48000}
            float32 小端裸 PCM（单声道）。真音频一到位就停合成包络。
        {"type": "expr", "expr": "angry"}
        {"type": "ping"}
    服务端 → 客户端：
        {"type": "hello", "rate_hz": 50, "viseme": true, "a2d": true, ...}
        {"type": "drive", "mouth": 0.42, "blink": 0.0, "energy": 0.5,
         "expr": "positive", "source": "synthetic", "ts_ms": 123,
         "visemes": {"aa": 0.6, ...},
         "a2d": {brow_raise: ..., mouth_width: ..., gaze_x: ..., ...}}
        {"type": "started", "duration_ms": 1400, "expr": "positive"}
        {"type": "pong", "ts": 123}
        {"type": "error", "detail": "..."}

    ``visemes`` / ``a2d`` 是**可选字段**：viseme 只在有 viseme 轨道时出现；
    ``a2d`` 只在 2D 参数层算成功时出现。前端按字段有无走不同渲染路径，
    不认识的字段直接忽略——这也是 3D（vrm.html）和 2D（vtuber2d.html）
    能共用同一条 WS 的原因。

    前端必须把 ``source`` 显示出来：``synthetic`` 是兜底、不是真口型。
    """
    await ws.accept()
    hub = api._drive_hub()
    api._DRIVE_CLIENTS.add(ws)
    step = 1.0 / max(1, hub.rate_hz)
    await ws.send_json({
        "type": "hello",
        "rate_hz": hub.rate_hz,
        "sample_rate": api.DEFAULT_SAMPLE_RATE,
        "viseme": True,                      # 已接 libs/viseme.py
        "viseme_keys": ["aa", "ih", "ou", "ee", "oh"],
        "a2d": True,                         # 已接 libs/vtuber2d.py（2D 虚拟主播参数）
    })

    async def _handle(msg: str) -> bool:
        """处理一条客户端消息。返回 False 表示要断开。"""
        try:
            data = json.loads(msg)
        except json.JSONDecodeError:
            await ws.send_json({"type": "error", "detail": "不是合法 JSON"})
            return True
        t = data.get("type", "")
        if t == "ping":
            await ws.send_json({"type": "pong", "ts": api._now_ms()})
        elif t == "speak":
            text = str(data.get("text", ""))
            # 现场选人：带上 persona_id，TTS 才会切到该人格的参考音。
            # 此前这里没传，2D 页选了人格只改对话文本、音色永远是全局那份。
            pid = data.get("persona_id") or None
            request_id = str(data.get("request_id") or "")
            speak_extra = {"request_id": request_id} if request_id else {}
            api._clear_tts_outbox()               # 抢播：上一句还没播的就丢掉
            if text.strip() and api._tts_would_speak():
                # TTS 合成是联网/耗时的活，不能在 event loop 里干等——
                # 否则这 1~2 秒内 50Hz 的驱动帧全停，前端看到脸卡住。
                dur = await asyncio.to_thread(
                    hub.speak, text, expr=data.get("expr"),
                    intensity=data.get("intensity"), persona_id=pid,
                    **speak_extra)
            else:
                dur = hub.speak(text, expr=data.get("expr"),
                                intensity=data.get("intensity"), persona_id=pid,
                                **speak_extra)
            started = {"type": "started", "duration_ms": dur,
                       "expr": hub.frame(api._now_ms()).expr}
            if request_id:
                started["request_id"] = request_id
            await ws.send_json(started)
            # 语音广播给所有渲染端：驱动量本来就是全局单例，音频若只回发话者，
            # 多端同看时就会出现"别人只见嘴动、不闻其声"。与 /chat 那条路一致走 _broadcast。
            audio = hub._last_tts                             # noqa: SLF001
            if audio:
                wav_b64, dur_ms = audio
                await api._broadcast({
                    "type": "say", "audio_b64": wav_b64,
                    "mime": "audio/wav", "duration_ms": int(dur_ms),
                    "sample_rate": api.DEFAULT_SAMPLE_RATE,
                    "expr": hub._expr,                    # noqa: SLF001
                    **({"request_id": request_id} if request_id else {}),
                })
        elif t == "audio":
            try:
                pcm = api._decode_pcm(data.get("pcm_b64", ""),
                                      data.get("sample_rate", api.DEFAULT_SAMPLE_RATE))
            except Exception as e:                    # noqa: BLE001
                await ws.send_json({"type": "error", "detail": f"音频解析失败: {e}"})
                return True
            hub.push_audio(pcm, api._now_ms(), expr=data.get("expr"))
        elif t == "stop":
            # 打断：清待播队列 + 停口型，并广播 stop 让各端停掉正在播的音源
            api._clear_tts_outbox()
            hub.stop_speaking()
            await api._broadcast({"type": "stop", "reason": "user", "ts_ms": api._now_ms()})
        elif t == "expr":
            # 纯变脸（不说话）：改的是单例 hub 的表情，所有渲染端下一帧就跟着变。
            # intensity 可选——聊天室控制台的强度滑杆靠它生效。
            hub._expr = str(data.get("expr") or "neutral")   # noqa: SLF001
            # 手动点的表情是「强制」的：不设这个标记，8 秒后会被自动收回到中性，
            # 控制台选了「生气」却自己变回默认脸会很像 bug。
            hub._expr_forced = True                          # noqa: SLF001
            if data.get("intensity") is not None:
                try:
                    k = float(data.get("intensity"))
                except (TypeError, ValueError):
                    k = None
                if k is not None:
                    hub._expr_intensity = max(0.0, min(1.0, k))   # noqa: SLF001
        else:
            await ws.send_json({"type": "error", "detail": f"unsupported type {t!r}"})
        return True

    # 收消息**不能**用「带超时的 receive」来顺带控节奏：实测（Windows + uvicorn）
    # 那个 `wait_for(receive, 0.02)` 几乎每次立刻抛 TimeoutError——循环空转约 2 万次/秒、
    # 吃 0.7 核，同进程的 TTS 线程被 GIL 抢，同一句从 3.7s 拖到 8~10s。
    # 改成「独立任务一直收 + 主循环 sleep 到截止时刻」，实测 50 帧/秒、CPU 0.008 核。
    inbox: "asyncio.Queue[str]" = asyncio.Queue()
    closed = asyncio.Event()

    async def _pump() -> None:
        try:
            while True:
                inbox.put_nowait(await ws.receive_text())
        except WebSocketDisconnect:
            closed.set()
        except Exception:                                # noqa: BLE001
            closed.set()

    pump = asyncio.create_task(_pump())

    # 帧调度用「绝对截止时刻 + 补帧」，不是「每次等 step」。
    # Windows 的事件循环定时器粒度约 15.6ms，`sleep(0.02)` 实际睡到 31ms，
    # 不补帧平均只有 ~31Hz，而 hello 通告的是 50Hz（2026-11-09 soak_live.py 实测）。
    next_tick = time.monotonic() + step
    try:
        while not closed.is_set():
            # 先把待下发的音频推掉——它比下一帧驱动量重要
            try:
                pending = api._TTS_OUTBOX.get_nowait()
            except Exception:                                # noqa: BLE001, S110
                pending = None
            if pending:
                await api._broadcast(pending)
            while not inbox.empty():
                if not await _handle(inbox.get_nowait()):
                    return
            delay = next_tick - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
                # 客户端可能在 sleep 期间关闭（含对端 1MiB 帧上限触发的 1009）。
                # 不在这里重查就会往已关闭的 socket 再发一帧，uvicorn 抛
                # "Unexpected ASGI message ... after websocket.close"，日志里
                # 看着像服务端故障，实际只是断连竞态。
                if closed.is_set():
                    break
            now = time.monotonic()
            sent = 0
            while not closed.is_set() and now >= next_tick and sent < 3:
                frame = hub.frame(api._now_ms())
                try:
                    await ws.send_json({"type": "drive", **frame.to_dict()})
                except RuntimeError as e:
                    # send 与 receive 并发：receive 侧刚收到 close，send 侧就撞上
                    # ASGI 状态机报错。这是正常断连，不是 handler 异常。
                    if "websocket" not in str(e).lower():
                        raise
                    closed.set()
                    break
                next_tick += step
                sent += 1
                now = time.monotonic()
            # 落后超过一帧（例如 TTS 合成卡了一秒）：重置基准，不一次性补上百帧
            if not closed.is_set() and next_tick < now - step:
                next_tick = now + step
    except WebSocketDisconnect:
        api.log.info("ws drive client disconnected")
    except RuntimeError as e:
        if "websocket" in str(e).lower():
            api.log.info("ws drive client disconnected during send")
        else:
            api.log.exception("ws drive handler error: %s", e)
    except Exception as e:                            # noqa: BLE001
        api.log.exception("ws drive handler error: %s", e)
    finally:
        pump.cancel()
        api._DRIVE_CLIENTS.discard(ws)
