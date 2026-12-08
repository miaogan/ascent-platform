"""对话链路接入「后端降级链 + 表达层」的验收测试。

设计意图
--------
这两件事都是为了**没有模型也能把闭环跑通**：
  · 降级链：本地 faster-whisper / LLM / TTS 任一路不可用（缺包、缺权重、缺显存）时，
    自动退到 云 API → 零依赖占位（HeuristicChat / SilentTTS / StubASR），链路不空转。
  · 表达层：按用户情绪映射韵律、按语种路由音色，让"声音"不再是平的。

零回归约束
----------
手工构造的服务（单测）默认 `_expression_enabled=False`，且本地组件优先——
所以原有 test_dialogue.py 的行为完全不变；本文件专门验证新路径。
"""
from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from libs.backends import (  # noqa: E402
    BackendChain,
    BackendConfig,
    build_asr_chain,
    build_chat_chain,
    build_tts_chain,
)
from libs.mode import Mode  # noqa: E402
from libs.perception import build_perception  # noqa: E402
from libs.queues import LatestQueue  # noqa: E402
from services.dialogue.main import DialogueService, Turn  # noqa: E402

SR = 48000


class FakeState:
    def __init__(self, mode=Mode.AVATAR):
        self.mode = mode


def voice(n_ms=400, amp=0.5, sr=SR):
    return np.full(int(sr * n_ms / 1000), amp, dtype="float32")


class FixedTTS:
    """每句固定时长的非零音频，便于观察韵律是否改变了时长。"""

    def __init__(self, seconds=0.5):
        self.seconds = seconds
        self.spoken: list[str] = []

    def stream(self, text, sample_rate):
        self.spoken.append(text)
        n = int(sample_rate * self.seconds)
        step = int(sample_rate * 0.1)
        for i in range(0, n, step):
            yield np.full(min(step, n - i), 0.3, dtype="float32")


class FakeASRBackend:
    name = "fake-cloud-asr"

    def available(self):
        return True

    def transcribe(self, audio, sample_rate=16000, language="zh", **kw):
        return "云识别结果"


class RecordingTTSBackend:
    name = "rec-tts"

    def __init__(self):
        self.calls: list[tuple] = []

    def available(self):
        return True

    def synthesize(self, text, sample_rate, **kw):
        self.calls.append((text, sample_rate, kw))
        yield np.full(480, 0.2, dtype="float32")


def bare_service(monkeypatch):
    """不注入任何假模型的服务：用来验证"全空"时的降级行为。"""
    import libs.config as _cfg
    cfg = _cfg.AppConfig()
    cfg.dialogue.enabled = True
    cfg.dialogue.history_turns = 2
    cfg.audio.block_ms = 40

    qs = {"raw_audio": LatestQueue(64), "converted_audio": LatestQueue(64)}
    stop = threading.Event()
    svc = DialogueService(cfg, qs, stop, {"state": FakeState(Mode.AVATAR)})
    svc.enabled = True
    svc.in_q = qs["raw_audio"]
    svc.out_q = qs["converted_audio"]
    svc.out_q_mouth = None
    svc._asr = None
    svc._llm = None
    svc._tts = None
    svc._seq = 0
    svc._history = []
    svc._history_turns = 2
    svc._tts_buffered_s = 0.0
    svc._utterance = []
    svc._silence_ms = 0.0
    svc._turn_seq = 0
    svc._current = None
    svc._turn_in = queue.Queue(maxsize=2)
    svc._turn_out = queue.Queue(maxsize=32)
    svc._worker_stop = threading.Event()
    svc._cancel_flag = threading.Event()
    return svc


def drain_audio(q) -> int:
    n = 0
    while True:
        pkt = q.get(timeout=0.0)
        if pkt is None:
            return n
        n += pkt.samples.size


# ---------------------------------------------------------------- 降级链
class TestFallbackChains:
    def test_transcribe_uses_cloud_chain_when_local_asr_missing(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._asr = None
        svc._asr_chain = BackendChain("asr", [FakeASRBackend()])
        assert svc._transcribe(voice()) == "云识别结果"

    def test_transcribe_stub_returns_empty(self, monkeypatch):
        """没配云 ASR → StubASR 返回空串，上层判 FAILED（不是崩）。"""
        svc = bare_service(monkeypatch)
        svc._asr = None
        svc._asr_chain = build_asr_chain(BackendConfig())
        assert svc._transcribe(voice()) == ""

    def test_llm_stream_uses_heuristic_chain(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._llm = None
        svc._chat_chain = build_chat_chain(BackendConfig())
        text = "".join(svc._llm_stream("你好"))
        assert "我听到你说：你好" in text, "缺 LLM 时应由启发式兜底，链路不空转"

    def test_speak_falls_back_to_silent_tts(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._tts = None
        svc._tts_chain = build_tts_chain(BackendConfig())
        turn = Turn(turn_id=1, audio=voice())
        assert svc._speak_sentence("你好呀", turn) is True
        assert drain_audio(svc.out_q) > 0, "占位静音也必须有产出，保证下游可调试"
        assert svc._tts_buffered_s > 0

    def test_run_turn_works_with_no_local_models(self, monkeypatch):
        """全空（无 ASR 云、无 LLM、无 TTS 引擎）→ 仍能走完一轮，产出占位回复。"""
        svc = bare_service(monkeypatch)
        svc._asr_chain = BackendChain("asr", [FakeASRBackend()])
        svc._chat_chain = build_chat_chain(BackendConfig())
        svc._tts_chain = build_tts_chain(BackendConfig())
        turn = Turn(turn_id=1, audio=voice())
        svc._run_turn(turn)
        assert turn.text == "云识别结果"
        assert turn.reply, "启发式兜底应产出回复"
        assert drain_audio(svc.out_q) > 0

    def test_local_component_wins_over_chain(self, monkeypatch):
        """本地引擎在场时不该走降级链（本地优先，零回归）。"""
        svc = bare_service(monkeypatch)
        local = FixedTTS()
        svc._tts = local

        class BoomTTS:
            name = "boom"

            def available(self):
                return True

            def synthesize(self, text, sample_rate, **kw):
                raise AssertionError("有本地 TTS 时不该碰降级链")

        svc._tts_chain = BackendChain("tts", [BoomTTS()])
        assert svc._speak_sentence("你好", Turn(turn_id=1, audio=voice())) is True
        assert local.spoken == ["你好"]


# ---------------------------------------------------------------- 表达层
class TestExpression:
    def test_plan_off_when_expression_disabled(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._expression_enabled = False
        assert svc._plan_speech("你好", Turn(turn_id=1, audio=voice())) is None

    def test_emotion_mirrors_user_text(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._perception = build_perception()
        turn = Turn(turn_id=1, audio=voice())
        turn.text = "你是不是AI？"
        label, _ = svc._turn_emotion(turn)
        assert label == "curious"

    def test_plan_routes_voice_by_language(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._expression_enabled = True
        svc._perception = build_perception()
        svc.cfg.dialogue.tts_voice_map = {"en": "echo", "zh": "alloy"}
        turn = Turn(turn_id=1, audio=voice())
        turn.text = "太好了！！"

        en = svc._plan_speech("hey there", turn)
        assert en.language == "en" and en.voice == "echo"
        zh = svc._plan_speech("你好", turn)
        assert zh.language == "zh" and zh.voice == "alloy"

    def test_plan_maps_emotion_to_prosody(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._expression_enabled = True
        svc._perception = build_perception()
        turn = Turn(turn_id=1, audio=voice())
        turn.text = "太好了！！"
        plan = svc._plan_speech("太棒了", turn)
        assert plan.emotion == "excited"
        assert plan.prosody.rate > 1.0, "兴奋应更快"

    def test_prosody_changes_pcm_length(self, monkeypatch):
        """本地引擎不吃 speed/pitch → 在 PCM 上落韵律，激动句应更短（语速更快）。

        用 _tts_buffered_s 计量而非队列（LatestQueue 双通道在"同进程立即读"时会
        读到自己投递的副本，计数不稳定）。
        """
        svc = bare_service(monkeypatch)
        svc._expression_enabled = True
        svc._prosody_enabled = True
        svc._perception = build_perception()
        svc._tts = FixedTTS(0.5)

        neutral = Turn(turn_id=1, audio=voice())
        neutral.text = "你好"
        svc._tts_buffered_s = 0.0
        svc._speak_sentence("你好", neutral)
        neutral_s = svc._tts_buffered_s

        excited = Turn(turn_id=2, audio=voice())
        excited.text = "太好了！！"
        svc._tts_buffered_s = 0.0
        svc._speak_sentence("太棒了", excited)
        excited_s = svc._tts_buffered_s

        assert neutral_s > 0 and excited_s > 0
        assert excited_s < neutral_s, "兴奋句应因语速加快而变短"

    def test_cloud_tts_receives_routed_voice(self, monkeypatch):
        """云 TTS 走链时，表达层算出的音色要真的传下去。"""
        svc = bare_service(monkeypatch)
        svc._tts = None
        rec = RecordingTTSBackend()
        svc._tts_chain = BackendChain("tts", [rec])
        svc._expression_enabled = True
        svc._prosody_enabled = False
        svc._perception = build_perception()
        svc.cfg.dialogue.tts_voice_map = {"zh": "alloy", "en": "echo"}

        turn = Turn(turn_id=1, audio=voice())
        turn.text = "你好"
        assert svc._speak_sentence("你好", turn) is True
        assert rec.calls, "云 TTS 应被调用"
        _, _, kw = rec.calls[0]
        assert kw.get("voice") == "alloy"

    def test_stats_reports_expression_flag(self, monkeypatch):
        svc = bare_service(monkeypatch)
        svc._expression_enabled = True
        assert svc.stats()["expression"] is True
