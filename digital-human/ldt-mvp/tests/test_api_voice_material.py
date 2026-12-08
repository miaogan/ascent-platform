# -*- coding: utf-8 -*-
"""人格素材（立绘 / 参考音 / 绑定）与 /tts/stop 契约测试。

钉住的安全与边界不变量：
- 立绘按 **magic bytes** 判定格式（文件名 / Content-Type 都不可信）：
  非图片 → 415，空 body → 400，超限 → 413
- 参考音只收合法 WAV：非 RIFF/WAVE → 415，<1s → 400，>30s → 400
  （30s 是 CosyVoice speech tokenizer 的硬上限，超了推理期 AssertionError，
  表现是「合成卡死」，所以必须在入库前拦住）
- 逐字稿留空 = 删除逐字稿 → 走跨语种克隆（has_transcript=false）
- /tts/stop 必须让「正在合成的那句」作废：后台 chat-tts 合成完不能把旧音频
  写回 _last_tts 再入队广播（否则用户点了停 1~3 秒后还是会听到）

所有落盘路径都 monkeypatch 到 tmp_path，不碰 data/ 里的真实素材。
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PERSONA_ID = "whale-test"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _wav(seconds: float, sample_rate: int = 16000) -> bytes:
    """造一段合法的单声道 16bit WAV（只求头部合法，内容是静音）。"""
    frames = b"\x00\x00" * int(sample_rate * seconds)
    fmt = (b"fmt " + struct.pack("<I", 16)
           + struct.pack("<HHIIHH", 1, 1, sample_rate,
                         sample_rate * 2, 2, 16))
    data = b"data" + struct.pack("<I", len(frames)) + frames
    body = b"WAVE" + fmt + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.fixture
def client(tmp_path, monkeypatch):
    """干净 _state + 素材路径全部隔离到 tmp_path。"""
    import services.api.main as api_main
    from libs import personas as ps

    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0

    persona_root = tmp_path / "personas"
    orig_yaml_path = ps.persona_yaml_path

    def _yaml_path(pid: str, root=None) -> Path:
        # 保留 id 校验/越界校验，只把档案根换到 tmp
        return orig_yaml_path(pid, root=persona_root)

    monkeypatch.setattr(ps, "persona_yaml_path", _yaml_path)
    monkeypatch.setattr(ps, "list_personas", lambda: {PERSONA_ID})
    monkeypatch.setattr(api_main, "_XB3_VOICES_DIR", tmp_path / "voices")
    # 立绘上传会读/写 persona.yaml 的 appearance 段：测试里不需要真写
    monkeypatch.setattr(api_main, "_update_persona_appearance",
                        lambda pid, updates, remove=(): {})

    with TestClient(api_main.app) as c:
        yield c


@pytest.fixture
def anyio_hub(client):
    """client 已把 _state 备好，这里只取驱动中枢。"""
    import services.api.main as api_main
    return api_main._drive_hub()


# ---------------------------------------------------------------- 立绘
def test_art_upload_get_delete_roundtrip(client):
    r = client.post(f"/persona/{PERSONA_ID}/art", content=PNG_BYTES)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["content_type"] == "image/png"
    assert body["art"] == f"/persona/{PERSONA_ID}/art"

    g = client.get(f"/persona/{PERSONA_ID}/art")
    assert g.status_code == 200
    assert g.headers["content-type"] == "image/png"
    assert g.content == PNG_BYTES

    d = client.delete(f"/persona/{PERSONA_ID}/art")
    assert d.status_code == 200
    assert d.json()["removed"] == ["art.png"]
    assert client.get(f"/persona/{PERSONA_ID}/art").status_code == 404


def test_art_rejects_non_image_and_empty(client):
    # 文件名/Content-Type 都不可信：内容是文本 → 415
    r = client.post(f"/persona/{PERSONA_ID}/art", content=b"not an image")
    assert r.status_code == 415, r.text
    # 空 body 单独一个码（400），别和「格式不认识」混在一起
    r = client.post(f"/persona/{PERSONA_ID}/art", content=b"")
    assert r.status_code == 400, r.text


def test_art_rejects_oversize(client, monkeypatch):
    import services.api.main as api_main
    monkeypatch.setattr(api_main, "_ART_MAX_BYTES", 64)
    r = client.post(f"/persona/{PERSONA_ID}/art", content=PNG_BYTES + b"\x00" * 64)
    assert r.status_code == 413, r.text


def test_art_upload_unknown_persona_404(client):
    r = client.post("/persona/nobody-here/art", content=PNG_BYTES)
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------- 参考音
def test_voice_ref_rejects_non_wav(client):
    r = client.post(f"/persona/{PERSONA_ID}/voice-ref", content=b"RIFFxxxxNOPE")
    assert r.status_code == 415, r.text


def test_voice_ref_rejects_too_short_and_too_long(client):
    r = client.post(f"/persona/{PERSONA_ID}/voice-ref", content=_wav(0.4))
    assert r.status_code == 400, r.text
    assert "太短" in r.json()["detail"]
    # 30s 是 CosyVoice tokenizer 硬上限：超了推理期卡死，必须在这里拦住
    r = client.post(f"/persona/{PERSONA_ID}/voice-ref", content=_wav(31))
    assert r.status_code == 400, r.text
    assert "太长" in r.json()["detail"]


def test_voice_ref_upload_transcript_delete_roundtrip(client):
    r = client.post(f"/persona/{PERSONA_ID}/voice-ref", content=_wav(3))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_transcript"] is False
    assert body["duration_ms"] == 3000

    # 有逐字稿 → 零样本
    t = client.put(f"/persona/{PERSONA_ID}/voice-ref/transcript",
                   json={"text": "这是测试用的逐字稿"})
    assert t.status_code == 200
    assert t.json()["has_transcript"] is True

    # 留空 = 删除逐字稿（走跨语种，别把空串当零样本喂给引擎）
    t = client.put(f"/persona/{PERSONA_ID}/voice-ref/transcript", json={"text": ""})
    assert t.status_code == 200
    assert t.json()["has_transcript"] is False

    assert client.get(f"/persona/{PERSONA_ID}/voice-ref").status_code == 200

    d = client.delete(f"/persona/{PERSONA_ID}/voice-ref")
    assert d.status_code == 200
    assert set(d.json()["removed"]) == {"prompt.wav"}
    assert client.get(f"/persona/{PERSONA_ID}/voice-ref").status_code == 404


def test_voice_ref_transcript_requires_uploaded_wav(client):
    r = client.put(f"/persona/{PERSONA_ID}/voice-ref/transcript",
                   json={"text": "先有 wav 才有逐字稿"})
    assert r.status_code == 404, r.text


def test_voice_ref_list_reports_uploaded(client):
    client.post(f"/persona/{PERSONA_ID}/voice-ref", content=_wav(3))
    r = client.get("/voice-ref/list")
    assert r.status_code == 200
    items = {it["persona_id"]: it for it in r.json()["items"]}
    assert items[PERSONA_ID]["has_wav"] is True
    assert items[PERSONA_ID]["has_transcript"] is False


# ---------------------------------------------------------------- 绑定人格
def test_bind_persona_unknown_persona_400(client):
    r = client.post("/voice/model/vm-nope/persona", json={"persona_id": "nobody"})
    assert r.status_code == 400, r.text


def test_bind_persona_not_owner_403(client, monkeypatch):
    import services.api.main as api_main
    monkeypatch.setattr(api_main, "require_role", lambda req, role: ("acc-x", "user"))
    monkeypatch.setattr(api_main.voice_model_pg, "is_owner", lambda mid, acc: False)
    r = client.post("/voice/model/vm-x/persona", json={"persona_id": None})
    assert r.status_code == 403, r.text


def test_bind_persona_unknown_model_404(client, monkeypatch):
    import services.api.main as api_main
    monkeypatch.setattr(api_main.voice_model_pg, "set_persona",
                        lambda mid, pid, actor: (_ for _ in ()).throw(
                            api_main.voice_model_pg.VoiceModelNotFound("nope")))
    r = client.post("/voice/model/vm-nope/persona", json={"persona_id": None})
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------- /tts/stop
def test_tts_stop_clears_outbox_and_bumps_generation(anyio_hub, client):
    before = anyio_hub._speak_gen
    r = client.post("/tts/stop")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["cleared"] >= 0
    assert anyio_hub._speak_gen == before + 1


def test_stop_during_synthesis_discards_the_line(anyio_hub):
    """合成中被 stop：这句必须作废——不回写 _last_tts，也不铺口型。"""
    hub = anyio_hub

    def fake_synth(text: str, persona_id: str | None = None) -> tuple[int, str, str]:
        hub.stop_speaking()          # 模拟用户在合成期间点了「停」
        return 900, "ZmFrZQ==", ""   # 合成仍然成功返回了音频

    hub._synth_tts = fake_synth  # type: ignore[method-assign]
    dur = hub.speak("这一句会被打断", expr="neutral")
    assert dur == 0
    assert hub._last_tts is None


# ---------------------------------------------------------------- 训练取消
def test_train_cancel_without_active_job(client, monkeypatch):
    import services.api.main as api_main
    monkeypatch.setattr(api_main.voice_model_pg, "get", lambda mid: object())
    monkeypatch.setattr(api_main.voice_model_pg, "get_active_job", lambda mid: None)
    r = client.post("/voice/model/vm-x/train/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled"] is False


def test_train_cancel_not_owner_403(client, monkeypatch):
    import services.api.main as api_main
    monkeypatch.setattr(api_main, "require_role", lambda req, role: ("acc-x", "user"))
    monkeypatch.setattr(api_main.voice_model_pg, "is_owner", lambda mid, acc: False)
    r = client.post("/voice/model/vm-x/train/cancel")
    assert r.status_code == 403, r.text


def test_train_cancel_signals_runner(client, monkeypatch):
    import services.api.main as api_main
    monkeypatch.setattr(api_main.voice_model_pg, "get", lambda mid: object())
    monkeypatch.setattr(api_main.voice_model_pg, "get_active_job",
                        lambda mid: {"job_id": "job-1", "status": "training"})
    calls: list[int] = []
    monkeypatch.setattr(api_main.voice_train_runner, "cancel",
                        lambda: calls.append(1))
    r = client.post("/voice/model/vm-x/train/cancel")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cancelled"] is True
    assert body["job_id"] == "job-1"
    assert calls == [1]
