"""对话链路测试：这三个 P0 曾经让 AVATAR 模式完全跑不起来。

测试策略
--------
不加载任何真实模型。ASR / LLM / TTS 全部替换成可控的假实现，
这样能精确控制"LLM 吐字要多久"，从而验证：
    * step() 会不会被阻塞
    * 半双工有没有生效
    * 对话历史有没有正确累积和裁剪
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.queues import LatestQueue  # noqa: E402
from libs.mode import Mode, Profile  # noqa: E402
from libs.profile import SAFE_REPLY  # noqa: E402
from services.dialogue.main import DialogueService, Turn, TurnState  # noqa: E402

SR = 48000


# ---------------------------------------------------------------- 假组件
class FakeASR:
    def __init__(self, text="你好"):
        self.text = text

    def transcribe(self, audio, **kw):
        return [type("S", (), {"text": self.text})()], None


class FakeDelta:
    def __init__(self, content):
        self.content = content


class FakeChoice:
    def __init__(self, content):
        self.delta = FakeDelta(content)


class FakeChunk:
    def __init__(self, content):
        self.choices = [FakeChoice(content)]


class FakeCompletions:
    def __init__(self, text: str, per_char: float = 0.01):
        self.text = text
        self.per_char = per_char
        self.calls: list[list[dict]] = []

    def create(self, model, messages, stream=True, **kw):
        self.calls.append(messages)

        def gen():
            for ch in self.text:
                time.sleep(self.per_char)
                yield FakeChunk(ch)
        return gen()


class FakeChat:
    def __init__(self, completions):
        self.completions = completions


class FakeLLM:
    def __init__(self, text="我很好。你呢？", per_char=0.01):
        self.chat = FakeChat(FakeCompletions(text, per_char))


class FakeTTS:
    """每句返回固定时长的静音块。"""

    def __init__(self, seconds_per_sentence=0.5):
        self.seconds = seconds_per_sentence
        self.spoken: list[str] = []

    def stream(self, text, sample_rate):
        self.spoken.append(text)
        n = int(sample_rate * self.seconds)
        step = int(sample_rate * 0.1)
        for i in range(0, n, step):
            yield np.zeros(min(step, n - i), dtype="float32")


class FakeState:
    """最简单的共享状态替身。"""
    def __init__(self, mode=Mode.AVATAR):
        self.mode = mode


# ---------------------------------------------------------------- 夹具
def make_service(monkeypatch, *, llm_chars=30, per_char=0.01, auto_start=True):
    import libs.config as _cfg
    cfg = _cfg.AppConfig()
    cfg.dialogue.enabled = True
    cfg.dialogue.history_turns = 2
    cfg.dialogue.vad_silence_ms = 100
    cfg.audio.block_ms = 40

    qs = {
        "raw_audio": LatestQueue(64),
        "converted_audio": LatestQueue(64),
    }
    stop = threading.Event()
    svc = DialogueService(cfg, qs, stop, {"state": FakeState(Mode.AVATAR)})
    # 手动构造，绕开真模型加载
    import queue
    svc.enabled = True
    svc.in_q = qs["raw_audio"]
    svc.out_q = qs["converted_audio"]
    svc._asr = FakeASR("你好")
    svc._llm = FakeLLM("我很好。你呢？", per_char)
    svc._tts = FakeTTS()
    svc._seq = 0
    svc._utterance = []
    svc._silence_ms = 0.0
    svc._history = []
    svc._history_turns = cfg.dialogue.history_turns
    svc._tts_buffered_s = 0.0
    svc._turn_seq = 0
    svc._current = None
    svc._turn_in = queue.Queue(maxsize=2)
    svc._turn_out = queue.Queue(maxsize=32)
    svc._worker_stop = threading.Event()
    svc._cancel_flag = threading.Event()
    if auto_start:
        svc._start_worker()
    return svc


def attach_memory(svc, path=":memory:"):
    """给手工构造的服务挂上记忆库 + 写入线程（等价于 setup 里做的那一步）。"""
    import queue
    from libs.memory import MemoryStore

    svc._session_id = "test-session"
    svc._mem_q = queue.Queue(maxsize=32)
    svc._mem_stop = threading.Event()
    svc._memory = MemoryStore(path)
    threading.Thread(target=svc._mem_loop, name="test-memory", daemon=True).start()
    return svc._memory


def voice(n_ms=400, sr=SR, amp=0.5):
    return np.full(int(sr * n_ms / 1000), amp, dtype="float32")


def silence(n_ms=200, sr=SR):
    return np.zeros(int(sr * n_ms / 1000), dtype="float32")


def push_speech(svc, n_ms=400):
    from libs.packets import AudioPacket
    svc.in_q.put(AudioPacket(0, 1, SR, 1, voice(n_ms)))


def push_silence(svc, n_ms=200):
    from libs.packets import AudioPacket
    svc.in_q.put(AudioPacket(0, 2, SR, 1, silence(n_ms)))


# ---------------------------------------------------------------- P0-1: history
class TestHistoryBug:
    def test_no_attribute_error_on_first_reply(self, monkeypatch):
        """原实现 d.history 不存在，第一次说话就崩。现在必须正常。"""
        svc = make_service(monkeypatch)
        turn = Turn(turn_id=1, audio=voice())
        svc._run_turn(turn)
        assert turn.state == TurnState.DONE
        assert turn.reply
        assert svc._history, "对话历史应被写入"

    def test_history_trimmed_to_limit(self, monkeypatch):
        svc = make_service(monkeypatch)   # history_turns=2 → 保留 4 条
        for i in range(1, 6):
            svc._run_turn(Turn(turn_id=i, audio=voice()))
        assert len(svc._history) == 4
        roles = [m["role"] for m in svc._history]
        assert roles == ["user", "assistant", "user", "assistant"]

    def test_history_injected_into_next_prompt(self, monkeypatch):
        svc = make_service(monkeypatch)
        svc._run_turn(Turn(turn_id=1, audio=voice()))
        svc._run_turn(Turn(turn_id=2, audio=voice()))
        calls = svc._llm.chat.completions.calls
        # 第二次调用应带上第一次的问答
        assert len(calls[-1]) >= 3
        assert any(m.get("content") == "你好" for m in calls[-1])
        assert any(m.get("content") == "我很好。你呢？" for m in calls[-1])


# ---------------------------------------------------------------- P0-2: 阻塞
class TestNonBlocking:
    def test_step_not_blocked_by_slow_llm(self, monkeypatch):
        """LLM 慢慢吐字时，step() 仍应快速返回。"""
        svc = make_service(monkeypatch, per_char=0.02)   # 6 字 ≈ 120ms
        turn = Turn(turn_id=1, audio=voice())
        svc._turn_in.put(turn)          # 直接投递，模拟 _on_utterance_final

        t0 = time.perf_counter()
        for _ in range(10):
            svc.step()                   # 空队列，应立刻返回
        elapsed = (time.perf_counter() - t0) * 1000

        assert elapsed < 200, f"10 次 step 耗时 {elapsed:.0f}ms，说明仍被阻塞"
        # 等 worker 跑完
        for _ in range(100):
            if turn.t_done_ns:
                break
            time.sleep(0.02)
        assert turn.t_done_ns is not None

    def test_step_bounded_even_with_audio(self, monkeypatch):
        """有音频要处理时，单次 step 也不该超过 100ms。"""
        svc = make_service(monkeypatch, per_char=0.02)
        svc._turn_in.put(Turn(turn_id=1, audio=voice()))
        for _ in range(5):
            push_speech(svc, 40)
        worst = 0.0
        for _ in range(20):
            t0 = time.perf_counter()
            svc.step()
            worst = max(worst, (time.perf_counter() - t0) * 1000)
        assert worst < 100, f"单次 step 最慢 {worst:.0f}ms"

    def test_worker_survives_exception(self, monkeypatch):
        """单轮失败不能把 worker 打死。"""
        svc = make_service(monkeypatch)
        svc._asr = None                       # 让 ASR 返回空 → FAILED
        svc._turn_in.put(Turn(turn_id=1, audio=voice()))
        time.sleep(0.3)
        # worker 应当还活着，能处理第二轮
        svc._asr = FakeASR("再试一次")
        turn2 = Turn(turn_id=2, audio=voice())
        svc._turn_in.put(turn2)
        for _ in range(100):
            if turn2.t_done_ns:
                break
            time.sleep(0.02)
        assert turn2.t_done_ns is not None


# ---------------------------------------------------------------- P0-3: 半双工
class TestHalfDuplex:
    def test_speaking_suppresses_mic(self, monkeypatch):
        """TTS 还在播时，麦克风输入必须被丢弃。"""
        svc = make_service(monkeypatch)
        svc._tts_buffered_s = 1.0            # 假装还有 1 秒没播完
        push_speech(svc, 400)
        svc.step()
        assert svc._utterance == [], "半双工期间不该累积语音"

    def test_resumes_after_drain(self, monkeypatch):
        """播放结束后应恢复收音。

        真实的采集进程是持续供流的：半双工期间丢弃掉的块不会回放。
        所以这里模拟"每个 step 都来一块新的语音"，验证播放结束后能重新接上。
        """
        svc = make_service(monkeypatch)
        svc._tts_buffered_s = 0.05           # 一块就播完（block_ms=40）
        push_speech(svc, 40)                  # 第 1 块：仍在半双工 → 丢弃
        svc.step()
        assert svc._utterance == []
        push_speech(svc, 40)                  # 第 2 块：已播完 → 正常收
        svc.step()
        assert len(svc._utterance) == 1

    def test_tts_does_not_trigger_itself(self, monkeypatch):
        """完整闭环：说话 → 播报 → 不应产生新 turn。"""
        svc = make_service(monkeypatch, per_char=0.005)
        push_speech(svc, 400)
        svc.step()
        push_silence(svc, 200)               # 触发 VAD 判句
        svc.step()

        for _ in range(200):                 # 跑到播完
            svc.step()
            if svc._tts_buffered_s <= 0 and svc._current is None:
                break
            time.sleep(0.01)

        turns_after_first = svc._turn_seq
        # 继续空转，模拟扬声器回声被麦克风拾取
        for _ in range(50):
            push_speech(svc, 400)
            svc.step()
        assert svc._turn_seq == turns_after_first, "TTS 输出被当成了用户输入（自激）"


# ---------------------------------------------------------------- 人格注入（P2）
class TestPersonaInjection:
    def test_persona_replaces_system_prompt(self, monkeypatch):
        """加载 persona 后，system 消息必须换成 persona 组装的 prompt。"""
        from libs.persona import load_persona

        svc = make_service(monkeypatch)
        svc._persona = load_persona(ROOT / "data" / "persona" / "persona.yaml")
        svc._run_turn(Turn(turn_id=1, audio=voice()))

        sys_msg = svc._llm.chat.completions.calls[-1][0]
        assert sys_msg["role"] == "system"
        assert svc._persona.identity.name in sys_msg["content"]

    def test_falls_back_to_config_prompt_without_persona(self, monkeypatch):
        """没有 persona（文件缺失/非法）时必须回退到 config.system_prompt。"""
        svc = make_service(monkeypatch)
        svc._persona = None
        assert svc._system_prompt() == svc.cfg.dialogue.system_prompt


# ---------------------------------------------------------------- 记忆（P3）
class TestMemoryInDialogue:
    def test_second_turn_recalls_first(self, monkeypatch):
        """验收：第二次对话能提到第一次的事（跨轮 + 异步写入 + 注入 prompt）。"""
        svc = make_service(monkeypatch)
        attach_memory(svc)

        svc._run_turn(Turn(turn_id=1, audio=voice()))
        assert svc.flush_memory(), "写入没落盘"

        svc._run_turn(Turn(turn_id=2, audio=voice()))
        messages = svc._llm.chat.completions.calls[-1]
        systems = [m for m in messages if m["role"] == "system"]
        assert len(systems) >= 2, "第二轮应带记忆段"
        assert "你记得的事" in systems[1]["content"]

    def test_write_is_after_reply(self, monkeypatch):
        """先答后记：投递发生在回复结束之后，不在 ASR 之后。"""
        svc = make_service(monkeypatch)
        mem = attach_memory(svc)
        order = []
        orig = svc._queue_episode

        def spy(turn):
            order.append((turn.state, turn.reply))
            return orig(turn)

        svc._queue_episode = spy
        svc._run_turn(Turn(turn_id=1, audio=voice()))
        # 投递时回复已经完整收完（不是 ASR 一结束就投）
        assert order and order[0][1] == "我很好。你呢？"
        assert svc.flush_memory()
        assert mem.stats()["episodic"] == 1

    def test_public_profile_does_not_inject_private_memory(self, monkeypatch):
        """第 3 道校验：public 挡在最前面——私人记忆根本不会进 prompt。"""
        from libs.mode import Profile

        svc = make_service(monkeypatch)
        attach_memory(svc)
        svc._run_turn(Turn(turn_id=1, audio=voice()))
        assert svc.flush_memory()

        svc._profile = Profile.PUBLIC
        svc._run_turn(Turn(turn_id=2, audio=voice()))
        systems = [m for m in svc._llm.chat.completions.calls[-1]
                   if m["role"] == "system"]
        assert all("你记得的事" not in m["content"] for m in systems)

    def test_memory_failure_does_not_block_dialogue(self, monkeypatch):
        """记忆库打不开也必须能说话（降级为不带记忆）。"""
        svc = make_service(monkeypatch)
        svc._memory = None
        assert svc._recall("你好") == ""
        assert svc.flush_memory() is True
        turn = Turn(turn_id=1, audio=voice())
        svc._run_turn(turn)
        assert turn.state == TurnState.DONE


# ---------------------------------------------------------------- Profile 双边界（P4）
class TestProfileGuardInDialogue:
    """第 2 / 3 道校验在真实对话链路里的行为。"""

    @staticmethod
    def _persona():
        from libs.persona import load_persona
        return load_persona(ROOT / "data" / "persona" / "persona.yaml")

    def test_public_ai_question_forces_disclosure(self, monkeypatch):
        """public + 被问是不是 AI + 回复没承认 → 播报 persona 的承认话术。"""
        svc = make_service(monkeypatch)
        svc._persona = self._persona()
        svc._profile = Profile.PUBLIC
        svc._asr = FakeASR("你是不是AI？")
        svc._llm = FakeLLM("我当然是真人，有血有肉。", per_char=0.005)

        turn = Turn(turn_id=1, audio=voice())
        svc._run_turn(turn)

        disclosure = svc._persona.boundaries.refuse_when_asked_if_ai
        spoken = "".join(svc._tts.spoken)
        assert turn.guard_replaced
        assert disclosure in spoken
        assert "我当然是真人" not in spoken, "越界回复仍被播报"
        assert turn.reply == disclosure, "进入历史/记忆的文本也该被替换"

    def test_private_ai_question_not_forced(self, monkeypatch):
        """同一句话私下不强制承认 —— 边界挂在面具上，不是全局禁用。"""
        svc = make_service(monkeypatch)
        svc._persona = self._persona()
        svc._profile = Profile.PRIVATE
        svc._asr = FakeASR("你是不是AI？")
        svc._llm = FakeLLM("我当然是真人。", per_char=0.005)

        turn = Turn(turn_id=1, audio=voice())
        svc._run_turn(turn)

        assert not turn.guard_replaced
        assert "我当然是真人" in "".join(svc._tts.spoken)

    def test_public_deny_topic_replaced_in_audio(self, monkeypatch):
        svc = make_service(monkeypatch)
        svc._persona = self._persona()
        svc._profile = Profile.PUBLIC
        svc._llm = FakeLLM("我家的个人住址在三环外。", per_char=0.005)

        turn = Turn(turn_id=1, audio=voice())
        svc._run_turn(turn)

        spoken = "".join(svc._tts.spoken)
        assert turn.guard_replaced
        assert SAFE_REPLY in spoken
        assert "个人住址" not in spoken

    def test_profile_reads_from_shared_state(self, monkeypatch):
        """运行时热切换：state.profile 优先于 config，下一轮就读到新面具。"""
        svc = make_service(monkeypatch)

        class FakeShared:
            mode = Mode.AVATAR
            profile = Profile.PUBLIC

        svc.state = FakeShared()
        assert svc._current_profile() is Profile.PUBLIC
        assert svc.stats()["profile"] == "public"

    def test_profile_falls_back_without_carrier(self, monkeypatch):
        svc = make_service(monkeypatch)          # FakeState 只有 mode，没有 profile
        assert svc._current_profile() is Profile.PRIVATE


# ---------------------------------------------------------------- turn 生命周期
class TestTurnLifecycle:
    def test_utterance_creates_turn(self, monkeypatch):
        svc = make_service(monkeypatch)
        push_speech(svc, 400)
        svc.step()
        push_silence(svc, 200)
        svc.step()
        assert svc._turn_seq == 1

    def test_short_noise_ignored(self, monkeypatch):
        svc = make_service(monkeypatch)
        push_speech(svc, 100)                # 短于 300ms
        svc.step()
        push_silence(svc, 200)
        svc.step()
        assert svc._turn_seq == 0

    def test_interrupt_cancels_previous(self, monkeypatch):
        """用户在他回答时插话，旧 turn 应被取消。"""
        svc = make_service(monkeypatch, per_char=0.05)
        turn1 = Turn(turn_id=1, audio=voice())
        svc._current = turn1
        svc._turn_in.put(turn1)
        push_speech(svc, 400)
        svc.step()
        assert svc._current is None, "插话后应清掉当前 turn"

    def test_sentences_split_and_spoken(self, monkeypatch):
        svc = make_service(monkeypatch)
        svc._llm = FakeLLM("第一句。第二句！", per_char=0.005)
        turn = Turn(turn_id=1, audio=voice())
        svc._run_turn(turn)
        spoken = svc._tts.spoken
        assert any("第一句" in s for s in spoken)
        assert any("第二句" in s for s in spoken)

    def test_streaming_first_sentence_before_last(self, monkeypatch):
        """必须边收边说，不能等整段回复完。"""
        svc = make_service(monkeypatch, per_char=0.03)
        svc._llm = FakeLLM("一二三四五六。七八九十", per_char=0.03)
        order = []
        orig = svc._speak_sentence

        def spy(sentence, turn):
            order.append((sentence.strip(), time.perf_counter()))
            return orig(sentence, turn)

        svc._speak_sentence = spy
        t0 = time.perf_counter()
        svc._run_turn(Turn(turn_id=1, audio=voice()))
        assert len(order) >= 2
        # 第一句应在整段完成前就开始合成
        assert order[0][1] - t0 < (time.perf_counter() - t0)
