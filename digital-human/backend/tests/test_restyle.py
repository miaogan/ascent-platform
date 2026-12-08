"""曲风预设 + ACE-Step 客户端的纯单测（不联网、不起模型）。

覆盖：
    1. 预设表完整/可查；
    2. multipart 里字段和文件都在；
    3. 任务结果解析（成功/失败两种）；
    4. submit/query 的请求形状（用假 _open 截获）。
"""
from __future__ import annotations

import json
import urllib.error

import pytest

from libs import style_presets
from services.singing import acestep_client


def test_presets_are_complete_and_unique():
    presets = style_presets.list_presets()
    keys = [p["key"] for p in presets]
    assert len(keys) == len(set(keys)) > 4
    for p in presets:
        assert p["label"] and p["caption"]
        assert 0.0 <= p["strength"] <= 1.0
        assert 0.0 < p["accomp_gain"] <= 1.2


def test_get_preset_unknown_lists_keys():
    with pytest.raises(KeyError) as exc:
        style_presets.get_preset("nope")
    assert "acoustic" in str(exc.value)


def test_multipart_contains_fields_and_file(tmp_path):
    src = tmp_path / "a.wav"
    src.write_bytes(b"RIFFxxxx")
    body, ctype = acestep_client._multipart(
        {"task_type": "cover", "prompt": "jazz"}, {"src_audio": src})
    assert ctype.startswith("multipart/form-data; boundary=")
    assert b'name="task_type"' in body and b"cover" in body
    assert b'name="prompt"' in body and b"jazz" in body
    assert b'name="src_audio"; filename="a.wav"' in body
    assert b"RIFFxxxx" in body


def test_parse_result_ok():
    item = {"result": json.dumps([{"file": "/v1/audio?path=x", "metas": {"bpm": 9}}])}
    first = acestep_client.parse_result(item)
    assert first["file"] == "/v1/audio?path=x"
    assert first["metas"]["bpm"] == 9


def test_parse_result_invalid_raises():
    with pytest.raises(acestep_client.AceStepError):
        acestep_client.parse_result({"result": "not-json"})
    with pytest.raises(acestep_client.AceStepError):
        acestep_client.parse_result({"result": "[]"})


class _FakeResp:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode()

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_submit_cover_request_shape(monkeypatch, tmp_path):
    src = tmp_path / "vocal.wav"
    src.write_bytes(b"RIFF")
    captured = {}

    def fake_open(req, timeout):
        captured["url"] = req.full_url
        captured["ctype"] = req.headers.get("Content-type")
        captured["body"] = req.data
        return _FakeResp({"code": 200, "data": {"task_id": "t-1"}})

    monkeypatch.setattr(acestep_client, "_open", fake_open)
    task_id = acestep_client.submit_cover(
        src, "rock", strength=0.4, duration=12.5, base_url="http://127.0.0.1:8001")
    assert task_id == "t-1"
    assert captured["url"].endswith("/release_task")
    assert "multipart/form-data" in captured["ctype"]
    body = captured["body"]
    assert b'name="task_type"' in body and b"cover" in body
    assert b'name="audio_cover_strength"' in body and b"0.400" in body
    assert b'name="audio_duration"' in body and b"12.500" in body
    assert b'name="instrumental"' in body and b"true" in body
    assert b'name="src_audio"' in body


def test_submit_cover_missing_file_raises(tmp_path):
    with pytest.raises(acestep_client.AceStepError):
        acestep_client.submit_cover(tmp_path / "nope.wav", "rock")


def test_query_task_returns_matching_item(monkeypatch):
    monkeypatch.setattr(acestep_client, "_open", lambda req, timeout: _FakeResp(
        {"code": 200, "data": [{"task_id": "t-1", "status": 1},
                               {"task_id": "t-2", "status": 0}]}))
    item = acestep_client.query_task("t-1")
    assert item["status"] == 1


def test_health_raises_friendly_error(monkeypatch):
    def boom(req, timeout):
        raise urllib.error.URLError("refused")
    # 打真实 _open 的底层 opener，才能验证它把 URLError 包成 AceStepError
    monkeypatch.setattr(acestep_client._LOCAL_OPENER, "open", boom)
    with pytest.raises(acestep_client.AceStepError) as exc:
        acestep_client.health()
    assert "连接失败" in str(exc.value)
