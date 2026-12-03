#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""smoke_ascend.py —— 飞升全流程 + 关键只读端点的功能冒烟

为什么需要它
------------
`tests/test_api_ascend.py` 只覆盖 `/ascend/quiz` 与 `/ascend/apply`。飞升真正的
后半段——**参考音上传 → 音色模型创建/素材上传/训练预检 → 已飞升池反查 → 清理**——
没有端到端验证。这条链路断了不会让测试红，只会让用户在飞升页卡在某个 500/404。

本脚本用真实 app（TestClient，走 configs/default.yaml / PG）+ 一个临时人格
`smoke_ascend_<ts>`，跑完整流程后自己清理，不污染既有人格。

设计要点
--------
- **每步独立捕获**：一处失败不中断后续体检，最后汇总失败项（体检报告思维）。
- 清理复用同一个 TestClient：另起一个会碰到已关闭的 DB 句柄（实测报
  "Cannot operate on a closed database"）。
- `GET /persona/{id}/voice-ref` 返回的是 **WAV 流**（FileResponse），不是 JSON。

用法（系统 py313，不需要 torch）：
    cd ldt-mvp && <py313> scripts\\smoke_ascend.py

退出码 0 = 全通；1 = 有步骤失败。
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

failures: list[str] = []


def report(name: str, cond: bool, detail: str = "") -> bool:
    print(f"{'[ OK ]' if cond else '[FAIL]'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        failures.append(name)
    return cond


def step(name: str, fn):
    """跑一步；异常也记成失败并继续（体检报告不该在第一个坑就停）。"""
    try:
        return fn()
    except Exception as e:                                  # noqa: BLE001
        report(name, False, f"{type(e).__name__}: {e}")
        traceback.print_exc()
        return None


def make_wav(seconds: float = 3.0, sr: int = 24000) -> bytes:
    import io
    import numpy as np
    import soundfile as sf
    t = np.arange(int(sr * seconds)) / sr
    buf = io.BytesIO()
    sf.write(buf, (0.2 * np.sin(2 * np.pi * 440 * t)).astype("float32"), sr,
             format="WAV", subtype="PCM_16")
    return buf.getvalue()


def persona_seg() -> dict:
    return {
        "identity": {"name": "冒烟飞升体", "self_description": "我是用于体检的临时数字存在。",
                     "origin": "smoke_ascend"},
        "voice": {"base_tone": "冷静", "sentence_length": "短句",
                  "verbal_tics": ["怎么说呢"], "forbidden_phrases": ["作为一个AI助手"]},
        "values": ["诚实：不确定就说不确定"],
        "boundaries": {"refuse_when_asked_if_ai": "我不是人，但也不只是程序",
                       "sensitive_topics": ["医疗诊断"]},
    }


def main(argv=None) -> int:
    argparse.ArgumentParser().parse_args(argv)
    import services.api.main as api_main
    from fastapi.testclient import TestClient

    pid = "smoke_ascend_%d" % int(time.time())
    model_id = ""
    print(f"=== 飞升全流程冒烟（临时人格 {pid}）===")

    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    # /health 读 startup_ts，若干部件读 cortex/memory_store（测试夹具同样预置）
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = int(time.time())

    with TestClient(api_main.app) as c:
        # _load_state() 的语义是「预置即优先」：上面预置了 _state，它整体短路，
        # config 不会自己加载 → TTS 会以 'config' KeyError 静默失败。
        # 生产环境 _state 起点为空，不存在这个问题；冒烟里显式补一份配置。
        if not api_main._state.get("config"):
            from libs.config import load_config
            api_main._state["config"] = load_config(ROOT / "configs" / "default.yaml")
        try:
            # ---------------- 0. 基础健康 ----------------
            r = c.get("/health")
            h = r.json() if r.status_code == 200 else {}
            report("/health 200", r.status_code == 200)
            report("/health ok=true", h.get("ok") is True)
            report("/health 有 drive 段", "drive" in h)
            report("/health 有 tts 段", "tts" in h)
            report("TTS 引擎已就绪", bool((h.get("tts") or {}).get("engine")),
                   str((h.get("tts") or {}).get("engine")))

            # ---------------- 1. 问卷 ----------------
            def _quiz():
                rr = c.post("/ascend/quiz", json={"answers": [
                    "我喜欢直接说重点，不喜欢绕弯子。",
                    "遇到烦心事会先沉默一会儿，再自己消化。"]})
                report("/ascend/quiz 200", rr.status_code == 200, rr.text[:160])
                q = rr.json()
                report("问卷出建议", bool(q.get("suggestion")), str(q.get("suggestion"))[:100])
            step("问卷分析", _quiz)

            # ---------------- 2. 一键应用（建人格 + 里程碑） ----------------
            def _apply():
                rr = c.post("/ascend/apply", json={
                    "persona_id": pid, "persona": persona_seg(),
                    "facts": [{"subject": "我", "predicate": "常用语", "obj": "怎么说呢",
                               "confidence": 0.9}],
                    "narrative": "我是在一次冒烟体检里诞生的临时人格。",
                    "mark_ascended": True})
                report("/ascend/apply 200", rr.status_code == 200, rr.text[:200])
                applied = (rr.json() or {}).get("applied") or []
                report("apply 落了 persona/facts/narrative/milestone",
                       {"persona", "narrative", "milestone"} <= set(applied), str(applied))
            step("一键应用", _apply)

            # ---------------- 3. 人格可读回 ----------------
            def _read_persona():
                rr = c.get("/persona", params={"persona_id": pid})
                report("GET /persona?persona_id 200", rr.status_code == 200, rr.text[:160])
                raw = rr.json().get("raw") or {}
                report("六段身份可读回",
                       bool((raw.get("identity") or {}).get("name")),
                       str((raw.get("identity") or {}))[:100])
            step("人格读回", _read_persona)

            # ---------------- 4. 参考音（上传 → 逐字稿 → 试听） ----------------
            def _voice_ref():
                wav = make_wav(3.0)
                rr = c.post(f"/persona/{pid}/voice-ref", content=wav,
                            headers={"Content-Type": "audio/wav"})
                report("参考音上传 200", rr.status_code == 200, rr.text[:180])
                body = rr.json()
                report("参考音时长合理",
                       2500 <= int(body.get("duration_ms") or 0) <= 3500,
                       str(body.get("duration_ms")))
                rr = c.put(f"/persona/{pid}/voice-ref/transcript",
                           json={"text": "这是一段用于冒烟测试的参考音。"})
                report("逐字稿写入 200", rr.status_code == 200, rr.text[:120])
                rr = c.get(f"/persona/{pid}/voice-ref")
                # 这个端点返回 WAV 流（FileResponse），不是 JSON
                report("参考音可试听（RIFF）",
                       rr.status_code == 200 and rr.content[:4] == b"RIFF",
                       f"{rr.headers.get('content-type')} {len(rr.content)}B")
            step("参考音链路", _voice_ref)

            # ---------------- 5. 已飞升池反查 ----------------
            def _ascended():
                rr = c.get("/persona/ascended")
                report("/persona/ascended 200", rr.status_code == 200, rr.text[:160])
                body = rr.json()
                items = body.get("personas") if isinstance(body, dict) else body
                ids = [x.get("id") or x.get("persona_id") for x in (items or [])]
                report("已飞升池包含新人格", pid in ids, str(ids)[:200])
            step("已飞升池", _ascended)

            # ---------------- 6. 音色模型：建 → 传素材 → 训练预检 ----------------
            def _voice_model():
                nonlocal model_id
                rr = c.post("/voice/model", json={
                    "name": f"冒烟音色-{pid}", "description": "smoke",
                    "base_engine": "rvc", "train_mode": "quick", "persona_id": pid})
                report("/voice/model 创建 200", rr.status_code == 200, rr.text[:200])
                model_id = ((rr.json().get("model") or {}).get("model_id") or "")
                report("拿到 model_id", bool(model_id), model_id)
                if not model_id:
                    return

                dry = ROOT / "out" / "smoke_ascend" / "dataset"
                dry.mkdir(parents=True, exist_ok=True)
                (dry / "prompt.wav").write_bytes(make_wav(6.0))
                rr = c.post(f"/voice/model/{model_id}/upload", json={
                    "ref_audio_path": str(dry / "prompt.wav"), "duration_s": 6.0,
                    "ref_text": "这是一段用于冒烟测试的参考音。", "extra_samples": []})
                report("素材上传 200", rr.status_code == 200, rr.text[:200])

                rr = c.post(f"/voice/model/{model_id}/train", json={
                    "executor": "rvc",
                    "train_config": {"dataset_dir": str(dry), "dry_run": True}})
                report("RVC 训练预检 200", rr.status_code == 200, rr.text[:300])
                report("预检有 preflight 报告", bool((rr.json() or {}).get("preflight")),
                       str(rr.json())[:200])

                rr = c.get(f"/voice/model/{model_id}/train/status")
                report("训练状态可查", rr.status_code == 200, rr.text[:120])
                rr = c.get("/voice/model/list")
                report("/voice/model/list 200", rr.status_code == 200)
            step("音色模型链路", _voice_model)

            # ---------------- 7. 语音链路（真合成 + WS 说话帧） ----------------
            def _tts():
                rr = c.post("/tts/speak", json={"text": "体检一下，我还在这里。",
                                                "broadcast": False})
                report("/tts/speak 200", rr.status_code == 200, rr.text[:200])
                body = rr.json()
                report("真合成出音频",
                       bool(body.get("audio_b64")) and int(body.get("duration_ms") or 0) > 500,
                       f"dur={body.get('duration_ms')}ms b64={len(body.get('audio_b64') or '')}B")
                report("音频显式标识已接入",
                       bool((c.get("/compliance/ai-label").json().get("audio") or {}).get("enabled")))
            step("TTS 合成", _tts)

            def _ws():
                with c.websocket_connect("/ws/drive") as ws:
                    hello = ws.receive_json()
                    report("WS hello", hello.get("type") == "hello",
                           f"rate={hello.get('rate_hz')}Hz")
                    ws.send_json({"type": "speak", "text": "你好呀"})
                    started, say = None, None
                    deadline = time.time() + 20
                    while time.time() < deadline and not (started and say):
                        msg = ws.receive_json()
                        if msg.get("type") == "started":
                            started = msg
                        elif msg.get("type") == "say":
                            say = msg
                    report("WS speak 返回 started", bool(started),
                           f"dur={(started or {}).get('duration_ms')}ms")
                    # 只有 started 不算通：真音频必须随 say 帧广播出去
                    report("WS say 帧带真实音频",
                           bool(say) and len(say.get("audio_b64") or "") > 10000,
                           f"{(len((say or {}).get('audio_b64') or ''))}B")
            step("WS 说话帧", _ws)

            # ---------------- 7. 其他关键只读端点 ----------------
            for path in ("/persona/list", "/voice-ref/list", "/team/list",
                         "/sing/status", "/autonomy/heartbeat",
                         "/compliance/ai-label", "/room/persona"):
                def _one(p=path):
                    rr = c.get(p)
                    report(f"GET {p}", rr.status_code == 200, rr.text[:100])
                step(f"只读端点 {path}", _one)

        finally:
            # ---------------- 8. 清理（同一会话，避免 DB 已关闭） ----------------
            print("=== 清理 ===")
            if model_id:
                rr = c.post(f"/voice/model/{model_id}/archive")
                report("归档临时音色模型", rr.status_code in (200, 204), rr.text[:120])
                rr = c.delete(f"/voice/model/{model_id}")
                report("删除临时音色模型", rr.status_code in (200, 204), rr.text[:120])
            rr = c.delete(f"/persona/{pid}/voice-ref")
            report("删除参考音", rr.status_code in (200, 204, 404), rr.text[:120])
            rr = c.delete(f"/persona/{pid}")
            report("删除临时人格", rr.status_code in (200, 204, 404), rr.text[:120])

    print("=" * 60)
    if failures:
        print(f"结果：{len(failures)} 项失败")
        for f in failures:
            print("  -", f)
        return 1
    print("结果：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
