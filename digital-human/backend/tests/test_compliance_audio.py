# -*- coding: utf-8 -*-
"""音频显式标识（"AI 生成"语音提示）契约测试。

法律依据：《人工智能生成合成内容标识办法》要求生成内容**画面/音频**都要有
可感知的显式标识。画面角标对纯音频流无效，所以音频链路必须自己开口。

这组测试钉住三件事：
1. **频次策略**（``libs.compliance.AudioAnnouncer``）：首句必播、按间隔复述、
   ``interval<=0`` 只播一次、关掉就不播、并发的 ``claim`` 只有一个赢家。
   —— 策略错了会出现两种事故：逐句播报（体验灾难、用户会关掉功能）或
   一句都不播（合规缺口，且日志里看不出来）。
2. **配置校验**：开了提示却给空文案必须报错——"配了但什么也不播"是最坏形态。
3. **接线**：``_DriveHub._synth_tts`` 真的把提示拼在正文前、时长包含提示、
   第二次调用不再插（缓存 + 占位），提示合成失败时回复照常出声（不拦本句）。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs import compliance as C  # noqa: E402
from libs.config import ComplianceConfig  # noqa: E402


# ---------------------------------------------------------------- 频次策略
class TestAudioAnnouncer:
    def test_disabled_never_announces(self):
        a = C.AudioAnnouncer(enabled=False)
        assert a.due() is False
        assert a.claim() is False
        assert a.as_dict()["enabled"] is False

    def test_empty_text_behaves_as_disabled(self):
        # "开着但没文案" = 配了却什么也不播：与空角标同一种失败，按关闭处理
        a = C.AudioAnnouncer(enabled=True, text="   ")
        assert a.claim() is False
        assert a.as_dict()["enabled"] is False

    def test_first_call_claims_then_respects_interval(self):
        t = [0.0]
        a = C.AudioAnnouncer(interval_s=600, clock=lambda: t[0])
        assert a.claim() is True          # 会话首句必播
        assert a.claim() is False         # 立刻第二句不能播
        t[0] = 599.0
        assert a.due() is False
        t[0] = 600.0
        assert a.claim() is True          # 到点复述
        assert a.claim() is False

    def test_interval_zero_is_once_per_process(self):
        t = [0.0]
        a = C.AudioAnnouncer(interval_s=0, clock=lambda: t[0])
        assert a.claim() is True
        t[0] = 10 ** 6
        assert a.claim() is False         # 只播一次，再久也不播
        assert a.as_dict()["mode"] == "once"

    def test_reset_rearms(self):
        a = C.AudioAnnouncer(interval_s=0, clock=lambda: 0.0)
        assert a.claim() is True
        a.reset()
        assert a.due() is True

    def test_concurrent_claims_have_exactly_one_winner(self):
        """两个线程同时合成时，提示不能叠播——claim 必须原子。"""
        a = C.AudioAnnouncer(interval_s=600, clock=lambda: 0.0)
        wins = []
        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            if a.claim():
                wins.append(1)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert len(wins) == 1

    def test_key_tracks_config(self):
        a = C.AudioAnnouncer(enabled=True, text="甲", interval_s=60)
        assert a.key == (True, "甲", 60.0)


# ---------------------------------------------------------------- 配置校验
class TestConfigValidation:
    def test_defaults_are_compliant(self):
        c = ComplianceConfig()
        assert c.audio_announce is True
        assert c.audio_announce_text.strip()
        assert c.audio_announce_interval_s >= 0

    def test_empty_text_rejected_when_enabled(self):
        with pytest.raises(ValueError, match="audio_announce_text"):
            ComplianceConfig(audio_announce=True, audio_announce_text="  ")

    def test_negative_interval_rejected(self):
        with pytest.raises(ValueError, match="interval_s"):
            ComplianceConfig(audio_announce_interval_s=-1)

    def test_empty_text_ok_when_announce_off(self):
        # 关掉提示时允许空文案（明确选择），与 label 的"关掉可留空"同一语义
        ComplianceConfig(audio_announce=False, audio_announce_text="")


# ---------------------------------------------------------------- 接线
class _FakeTTS:
    """最小 TTS：每句话产出一段可辨识的 PCM（正文与提示时长不同）。"""

    def __init__(self, notice_seconds: float = 0.4, body_seconds: float = 0.6):
        self.notice_seconds = notice_seconds
        self.body_seconds = body_seconds
        self.calls: list[str] = []
        self.fail_notice = False

    def produces_audio(self) -> bool:
        return True

    def describe(self) -> str:
        return "FakeTTS"

    def prosody_parts(self):
        return set()

    def stream(self, text: str, sr: int, prosody=None):
        self.calls.append(text)
        if self.fail_notice and text == NOTICE:
            raise RuntimeError("合成炸了")
        seconds = self.notice_seconds if text == NOTICE else self.body_seconds
        n = int(sr * seconds)
        yield np.full(n, 0.25, dtype=np.float32)


NOTICE = "本内容由人工智能生成合成，声音为虚拟合成，非真人。"


def _hub_with(tmp_path, tts, interval_s: float = 600.0, announce: bool = True):
    """造一个只用 _synth_tts 的 hub（不碰网络/DB），_state 塞最小配置。"""
    import services.api.main as api_main

    api_main._state.clear()
    api_main._state["config"] = SimpleNamespace(
        dialogue=SimpleNamespace(expression_enabled=False),
        compliance=SimpleNamespace(
            enabled=True, audio_announce=announce,
            audio_announce_text=NOTICE,
            audio_announce_interval_s=interval_s),
    )
    hub = api_main._DriveHub()
    api_main._state["tts_engine_obj"] = tts
    return api_main, hub


def test_notice_is_prepended_once(monkeypatch):
    """首句带提示（时长 = 提示 + 正文 + 间隔），第二句不再插。"""
    tts = _FakeTTS()
    api_main, hub = _hub_with(None, tts)
    sr = api_main.DEFAULT_SAMPLE_RATE

    dur1, wav1, prefix1 = hub._synth_tts("你好呀")
    assert prefix1 == NOTICE
    assert wav1
    # 提示 0.4s + 0.25s 换气 + 正文 0.6s ≈ 1.25s
    assert dur1 >= int((0.4 + 0.25 + 0.6) * 1000) - 30

    dur2, wav2, prefix2 = hub._synth_tts("再说一句")
    assert prefix2 == ""                      # 间隔未到，不再插
    assert dur2 < dur1
    # 提示只合成过一次（缓存）：calls 里提示文案只出现一次
    assert tts.calls.count(NOTICE) == 1
    assert len(wav2) > 0


def test_notice_failure_does_not_block_reply(monkeypatch):
    """提示合成失败：本句照常出声（没有提示），且不占名额、下句重试。"""
    tts = _FakeTTS()
    tts.fail_notice = True
    api_main, hub = _hub_with(None, tts)

    dur1, wav1, prefix1 = hub._synth_tts("还能听见我吗")
    assert dur1 > 0 and wav1          # 回复没被拦
    assert prefix1 == ""

    tts.fail_notice = False           # 引擎恢复 → 下句补上提示
    dur2, _wav2, prefix2 = hub._synth_tts("第二句")
    assert prefix2 == NOTICE


def test_announce_disabled_by_config():
    tts = _FakeTTS()
    api_main, hub = _hub_with(None, tts, announce=False)
    _dur, _wav, prefix = hub._synth_tts("关掉提示时说话")
    assert prefix == ""
    assert NOTICE not in tts.calls


def test_interval_zero_announces_only_first(monkeypatch):
    tts = _FakeTTS()
    api_main, hub = _hub_with(None, tts, interval_s=0)
    assert hub._synth_tts("第一句")[2] == NOTICE
    assert hub._synth_tts("第二句")[2] == ""
    assert hub._synth_tts("第三句")[2] == ""


def test_ai_label_endpoint_exposes_audio_status():
    """GET /compliance/ai-label 必须把音频提示的真实状态一并下发（检查脚本用）。"""
    from fastapi.testclient import TestClient
    import services.api.main as api_main

    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    with TestClient(api_main.app) as c:
        body = c.get("/compliance/ai-label").json()
    assert body["enabled"] is True
    audio = body.get("audio")
    assert audio and audio["enabled"] is True
    assert audio["text"].strip()
    assert audio["mode"] in ("once", "first+interval")
