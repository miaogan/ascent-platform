"""AVATAR 模式的对话脑：ASR → LLM → TTS。

定位
----
这是"能自己说话"的那一半。MIRROR 模式下这个进程完全空转（不占显存），
切到 AVATAR 才加载模型——8GB 显存装不下两套，必须分时复用。

延迟结构（目标 P50 ≈ 1.2s，首句响应）
--------------------------------------
    ASR final   ~150ms（流式增量识别，说完最后一句到出 final）
    LLM 首 token ~200–400ms（本地 7B/8B 量化模型，云 API 更快）
    TTS 首包     ~150–250ms（流式合成，不等整句）
    ------------------------------------
    合计         0.5–0.8s，加网络/调度 ≈ 1.2s

注意：这条链路和 MIRROR 的 200ms 不是一个量级，**不要把两者的指标混在一起验收**。
MIRROR 的指标是"嘴型跟随延迟"，AVATAR 的指标是"首句响应延迟"。

管线
----
    mic ──► VAD ──► ASR(faster-whisper) ──► LLM(OpenAI 兼容) ──►
    TTS 流式 ──► converted_audio（带 silent 标记，便于口型驱动区分）

三个曾经让这条链路跑不起来的坑（v0.3 已修）
-------------------------------------------
1. **阻塞**：原实现直接在 step() 里 `for chunk in stream`，LLM 说多久、
   step() 就卡多久，期间麦克风输入全部堆积。现在全部搬到 worker 线程，
   step() 只做"投递 / 取结果"，永远不阻塞超过 50ms。

2. **自激**：AVATAR 模式下扬声器在放 TTS，麦克风会把声音收回来，
   识别成新的一句话，再生成回答、再播、再收……无限循环。
   现在用**半双工**：TTS 播放期间不收音（`_tts_buffered_s` 记账）。

3. **history 缺失**：`DialogueConfig` 只有 `history_turns`，没有 `history`，
   第一次说话就 AttributeError。现在把对话历史放在服务实例上，
   并按 `history_turns` 裁剪。

为什么 ASR 结果要"攒句"再送 LLM：
    边说边送 LLM 会导致回答频繁被打断重生成。用 VAD 判静音 ≥ 400ms 作为
    一句话结束点，比固定时长切分更稳。

线程模型
--------
    主线程（step）：收音频 → VAD → 攒句 → 投递 Turn → 轮询 worker 产出 → 写队列
    worker 线程：ASR → LLM 流式 → 按句切分 → TTS 流式 → 写 turn 队列

两个方向的数据流都经过有界队列，任一端卡死都不会拖垮另一端。
"""
from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from libs.backends import (
    BackendChain,
    backend_config_from_dialogue,
    build_asr_chain,
    build_chat_chain,
    build_tts_chain,
)
from libs.expression import SpeechPlan, apply_prosody, plan_speech
from libs.mode import Mode, Profile
from libs.packets import AudioPacket, now_ns
from libs.perception import build_perception
from libs.profile import ProfileGuard
from services.base import BaseService

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")


class TurnState:
    """一轮对话的生命周期。"""

    PENDING = "pending"      # 已投递，等 ASR
    THINKING = "thinking"    # 已识别，等 LLM 首包
    SPEAKING = "speaking"    # 正在吐字
    DONE = "done"
    CANCELLED = "cancelled"  # 用户插话或切模式
    FAILED = "failed"


@dataclass
class Turn:
    turn_id: int
    audio: np.ndarray
    text: str = ""
    reply: str = ""
    state: str = TurnState.PENDING
    guard_replaced: bool = False        # 输出校验是否替换过内容（避免重复替换）
    t_submit_ns: int = field(default_factory=now_ns)
    t_first_token_ns: int | None = None
    t_done_ns: int | None = None
    error: str = ""

    def latency_ms(self) -> float:
        end = self.t_done_ns or now_ns()
        return (end - self.t_submit_ns) / 1e6


class DialogueService(BaseService):
    name = "dialogue"

    # 人格默认值：单测里手工构造（绕开 setup）时也要能取到，故放类属性。
    _persona = None                      # 加载成功则为 Persona，否则 None → 回退 config
    _profile = Profile.PRIVATE
    _memory = None                       # 加载成功则为 MemoryStore，否则 None → 不带记忆
    _session_id = ""

    # 降级链句柄：setup 里构造；手工构造（单测）时为 None → 退到原有本地组件路径。
    _asr_chain = None
    _chat_chain = None
    _nexusflow_chat = None
    _tts_chain = None
    # 表达层：默认关闭，保证手工构造的服务与旧行为完全一致；setup 里按 config 打开。
    _expression_enabled = False
    _prosody_enabled = False
    _perception = None

    # ---------------------------------------------------------------- setup
    def setup(self) -> None:
        d = self.cfg.dialogue
        self.enabled = d.enabled
        self.in_q = self.queues["raw_audio"]       # MIRROR 下由 audio 服务消费
        self.out_q = self.queues["converted_audio"]  # AVATAR 下由本服务产出
        # A-1 fan-out：同时送到 converted_audio_mouth（avatar 驱动口型）。
        self.out_q_mouth = self.queues.get("converted_audio_mouth")

        self._asr = None
        self._llm = None
        self._tts = None
        self._seq = 0

        # 攒句状态
        self._utterance: list[np.ndarray] = []
        self._silence_ms = 0.0

        # 对话历史（原实现误用 cfg.dialogue.history，导致 AttributeError）
        self._history: list[dict] = []
        self._history_turns = d.history_turns

        # 半双工：TTS 播放期间不收音
        self._tts_buffered_s = 0.0      # 已送进队列但还没播完的音频时长

        # turn 管理
        self._turn_seq = 0
        self._current: Turn | None = None
        self._turn_in: queue.Queue = queue.Queue(maxsize=2)      # 主线程 → worker
        self._turn_out: queue.Queue = queue.Queue(maxsize=32)    # worker → 主线程
        self._worker: threading.Thread | None = None
        self._worker_stop = threading.Event()
        self._cancel_flag = threading.Event()

        if not d.enabled:
            self.log.warning("dialogue disabled in config, AVATAR 模式将不可用")
            return

        self._load_asr(d)
        self._load_llm(d)
        self._load_tts(d)
        self._build_chains(d)
        self._profile = Profile(d.profile)
        self._persona = self._load_persona(d)

        # 记忆：写入必须"先答后记"，所以放独立后台线程，绝不阻塞实时链路
        self._session_id = f"dlg-{int(time.time() * 1000)}"
        self._mem_q: queue.Queue = queue.Queue(maxsize=32)
        self._mem_stop = threading.Event()
        self._memory = self._load_memory(d)

        self._start_worker()
        # tts= 后面跟的是"实际生效的引擎"。占位实现会说自己是静音，
        # 否则"数字人不说话"只能靠耳朵发现——日志里必须一眼看出。
        self.log.info("dialogue ready (asr=%s llm=%s tts=%s 出声=%s)",
                      d.asr_model, d.llm_model,
                      self._tts.describe() if self._tts is not None else "none",
                      bool(self._tts is not None and self._tts.produces_audio()))

    def _load_persona(self, d):
        """加载人格文件；缺失/非法时回退到 config 的 system_prompt（不阻断启动）。"""
        from libs.persona import PersonaError, load_persona
        try:
            persona = load_persona(d.persona_path)
        except FileNotFoundError:
            self.log.warning("persona 文件不存在（%s）→ 回退到 config.system_prompt",
                             d.persona_path)
            return None
        except PersonaError as e:
            self.log.error("persona 不合法 → 回退到 config.system_prompt:\n%s", e)
            return None
        self.log.info("persona 已加载: %s（profile=%s）", persona.identity.name, d.profile)
        return persona

    def _current_profile(self) -> Profile:
        """当前面具：运行时从共享状态读（可热切换），拿不到就回落到 config 值。

        共享状态里没有 profile（单测/独立运行的假对象）时，用实例上的 ``_profile``，
        这样测试里 ``svc._profile = Profile.PUBLIC`` 依然有效。
        """
        holder = getattr(self, "state", None)
        p = getattr(holder, "profile", None) if holder is not None else None
        return p if isinstance(p, Profile) else self._profile

    def _guard(self) -> ProfileGuard:
        """按当前人格 + 面具构造三道校验器（每次按需构造：人格/面具热切换时立刻生效）。"""
        return ProfileGuard(
            getattr(self, "_persona", None),
            self._current_profile(),
            self.cfg.dialogue.system_prompt,
        )

    def _system_prompt(self) -> str:
        """第 1 道校验（prompt 注入）：人格文件优先；没有就用 config 里的兜底 prompt。"""
        return self._guard().system_prompt()

    # -- 记忆（P3）-------------------------------------------------------
    def _load_memory(self, d):
        """打开记忆库并起写入线程；任何异常都降级为"不带记忆"，不阻断对话。"""
        if not d.memory_enabled:
            self.log.info("memory disabled in config")
            return None
        from libs.memory import MemoryStore
        try:
            local = MemoryStore(
                d.memory_path,
                persona=self._persona,
                embed_backend=getattr(d, "memory_embed_backend", None),
            )
            if self.cfg.nexusflow.enabled:
                from libs.nexusflow import NexusFlowClient
                from libs.nexusflow_memory import NexusFlowMemoryStore
                store = NexusFlowMemoryStore(
                    NexusFlowClient(self.cfg.nexusflow), local,
                    persona=self._persona,
                )
            else:
                store = local
        except Exception as e:      # noqa: BLE001 —— 记忆坏了也必须能说话
            if self.cfg.nexusflow.enabled:
                raise
            self.log.warning("记忆不可用（%s: %s）→ 本轮不带记忆", type(e).__name__, e)
            return None
        threading.Thread(target=self._mem_loop, name="dialogue-memory",
                         daemon=True).start()
        self.log.info("memory ready: %s", store.stats())
        return store

    def _mem_loop(self) -> None:
        """记忆写入线程：先答后记，只在这里碰数据库。"""
        while not self._mem_stop.is_set():
            try:
                job = self._mem_q.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._memory.write_episode(**job)
            except Exception:       # noqa: BLE001 —— 写失败不能拖垮对话
                self.log.exception("memory write failed")
            finally:
                self._mem_q.task_done()

    def _recall(self, text: str) -> str:
        """第 3 道校验（记忆隔离）：按当前面具取记忆；失败就返回空串（宁可没记忆，不要崩）。"""
        memory = getattr(self, "_memory", None)
        if memory is None or not text.strip():
            return ""
        d = self.cfg.dialogue
        try:
            res = self._guard().recall(text, memory,
                                       top_k=d.memory_top_k, token_budget=d.memory_token_budget)
        except Exception as e:      # noqa: BLE001
            from libs.nexusflow import CapabilityUnavailable
            if self.cfg.nexusflow.enabled or isinstance(e, CapabilityUnavailable):
                raise
            self.log.exception("记忆检索失败，本轮不带记忆")
            return ""
        if res and res.text:
            self.log.info("记忆命中 %d 事件 / %d 事实（%.1fms%s）",
                          len(res.episodes), len(res.facts), res.elapsed_ms,
                          "，已截断" if res.truncated else "")
            return res.text
        return ""

    def _queue_episode(self, turn: Turn) -> None:
        """把本轮写进事件记忆（异步）。必须在回复讲完之后调用。"""
        if self._memory is None or not turn.reply.strip():
            return
        # 全局急停（三备份批 3）：触发中拒绝自主写（人工对话照常，记忆不落档）。
        # 急停不持久化，重启即复位；写拒绝留服务端日志（审计链在 API 侧留痕）。
        try:
            from libs.redline import kill_switch
            if kill_switch().tripped:
                self.log.warning("急停触发中，拒绝自主写记忆（turn %d）", turn.turn_id)
                return
        except Exception:       # noqa: BLE001 —— 急停检查失败不能拖垮对话
            pass
        persona_id, team_id = "_default", "_default"
        try:
            from libs import personas as _ps
            persona_id = _ps.read_active()
            team_id = _ps.team_of(persona_id)
        except Exception:       # noqa: BLE001 —— 单机无档案时保留默认隔离范围
            pass
        try:
            self._mem_q.put_nowait({
                "session_id": self._session_id,
                "profile": self._current_profile().value,
                "user_text": turn.text,
                "reply_text": turn.reply,
                "account_id": self.cfg.nexusflow.account_id or "local",
                "persona_id": persona_id,
                "team_id": team_id,
            })
        except queue.Full:
            self.log.warning("记忆写入队列已满，丢弃本轮事件（不影响对话）")

    def flush_memory(self, timeout: float = 2.0) -> bool:
        """等异步写入落盘。teardown 与测试用。"""
        if self._memory is None:
            return True
        deadline = time.time() + timeout
        while self._mem_q.unfinished_tasks and time.time() < deadline:
            time.sleep(0.005)
        return self._mem_q.unfinished_tasks == 0

    def _load_asr(self, d) -> None:
        """本地 ASR。起来就用本地，起不来就带原因退到云端降级链。

        以前这里只 catch ImportError，于是"权重没下完"和"显存不够"这两种
        更常见的情况会直接把服务带崩；现在统一走 services/audio/asr.py 的
        体检 + 带原因降级。
        """
        from services.audio.asr import build_asr
        self._asr, why = build_asr(
            model_root="models/asr",
            model_name=d.asr_model,
            device=getattr(d, "asr_device", "auto"),
            compute_type=getattr(d, "asr_compute_type", "int8_float16"),
            num_workers=1,
            log=self.log,
        )
        self._asr_why = why

    def _load_llm(self, d) -> None:
        if self.cfg.nexusflow.enabled:
            from libs.nexusflow import NexusFlowClient
            self._nexusflow_chat = NexusFlowClient(
                self.cfg.nexusflow
            ).chat_backend()
            self._llm = None
            return
        # 走 OpenAI 兼容接口：本地 llama.cpp / vLLM / Ollama 都能用同一套代码，
        # 也方便在"本地小模型"和"云 API"之间切换，不影响上层
        try:
            import openai
            self._llm = openai.OpenAI(base_url=d.llm_base_url, api_key=d.llm_api_key or "local")
        except ImportError:
            self.log.warning("openai 客户端未安装 → LLM 不可用")

    def _load_tts(self, d) -> None:
        from services.audio.tts import build_tts
        self._tts = build_tts(d, self.log)

    def _build_chains(self, d) -> None:
        """构造三条降级链 + 表达层。本地引擎/模型可用时用不到它们；
        不可用（缺包、缺权重、云地址填了就用云）时由它们顶上，保证链路不空转。
        """
        self._backend_cfg = backend_config_from_dialogue(d)
        self._chat_chain = (
            BackendChain("chat", [self._nexusflow_chat], logger=self.log)
            if self.cfg.nexusflow.enabled
            else build_chat_chain(self._backend_cfg, self.log)
        )
        self._asr_chain = build_asr_chain(self._backend_cfg, self.log)
        self._tts_chain = build_tts_chain(
            self._backend_cfg, self.log,
            voice_map=dict(getattr(d, "tts_voice_map", {}) or {}),
        )
        self._expression_enabled = bool(getattr(d, "expression_enabled", True))
        self._prosody_enabled = bool(getattr(d, "prosody_enabled", True))
        self._perception = build_perception() if self._expression_enabled else None
        self.log.info("fallback chains ready: chat=%s asr=%s tts=%s expression=%s",
                      self._chat_chain.describe(), self._asr_chain.describe(),
                      self._tts_chain.describe(), self._expression_enabled)

    # ---------------------------------------------------------------- worker
    def _start_worker(self) -> None:
        self._worker = threading.Thread(target=self._worker_loop, name="dialogue-worker",
                                        daemon=True)
        self._worker.start()

    def _worker_loop(self) -> None:
        """ASR → LLM → TTS 全在这里跑，绝不阻塞主循环。"""
        while not self._worker_stop.is_set():
            try:
                turn: Turn = self._turn_in.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._run_turn(turn)
            except Exception as e:      # noqa: BLE001 —— worker 不能因单轮失败而退出
                turn.state = TurnState.FAILED
                turn.error = f"{type(e).__name__}: {e}"
                turn.t_done_ns = now_ns()
                self.log.exception("turn %d failed", turn.turn_id)
                self._safe_out(("turn_end", turn))

    def _safe_out(self, item) -> None:
        try:
            self._turn_out.put_nowait(item)
        except queue.Full:
            # 主线程来不及消费：丢最旧的进度事件，保留终态
            try:
                self._turn_out.get_nowait()
                self._turn_out.put_nowait(item)
            except (queue.Empty, queue.Full):
                pass

    def _run_turn(self, turn: Turn) -> None:
        from libs.nexusflow import request_scope
        nf = self.cfg.nexusflow
        with request_scope(
            account_id=nf.account_id,
            persona_id=nf.persona_id,
            team_id=nf.team_id,
            profile=self._current_profile().value,
            trace_id=f"dialogue-{self._session_id}-{turn.turn_id}",
        ):
            self._run_turn_scoped(turn)

    def _run_turn_scoped(self, turn: Turn) -> None:
        t0 = time.perf_counter()

        # 1) ASR
        text = self._transcribe(turn.audio)
        if self._cancelled(turn):
            return self._finish(turn, TurnState.CANCELLED)
        if not text.strip():
            return self._finish(turn, TurnState.FAILED, "ASR 空结果")
        turn.text = text
        self.log.info("ASR(%.0fms): %s", (time.perf_counter() - t0) * 1000, text)
        self._safe_out(("asr", turn))

        # 1.5) 三道校验准备：guard 固化本轮的人格 + 面具
        #      第 3 道（记忆隔离）在第 1.6 步的 _recall 里生效。
        guard = self._guard()

        # 1.6) 记忆检索：先取记忆再问 LLM
        #      public 模式下 shareable=0 的记忆根本取不出来，模型看不到就不会说
        memory_text = self._recall(text)

        # 2) LLM 流式
        turn.state = TurnState.THINKING
        self._safe_out(("thinking", turn))

        sentence_buf = ""
        any_sentence = False
        try:
            stream = self._llm_stream(text, memory_text)
        except Exception as e:      # noqa: BLE001
            return self._finish(turn, TurnState.FAILED, f"LLM 失败: {e}")

        for delta in stream:
            if self._cancelled(turn) or self._worker_stop.is_set():
                break
            if not delta:
                continue
            if turn.t_first_token_ns is None:
                turn.t_first_token_ns = now_ns()
                self.log.info("LLM 首包 %.0fms", (now_ns() - turn.t_submit_ns) / 1e6)
            turn.reply += delta
            sentence_buf += delta

            # 3) 按句切分流式合成：不等整段。出口先过第 2 道校验（输出后校验）。
            parts = _SENT_SPLIT.split(sentence_buf)
            if len(parts) > 1:
                for sent in parts[:-1]:
                    if self._cancelled(turn):
                        break
                    if self._speak_checked(guard, sent, turn):
                        any_sentence = True
                sentence_buf = parts[-1]

        if sentence_buf.strip() and not self._cancelled(turn):
            if self._speak_checked(guard, sentence_buf, turn):
                any_sentence = True

        if turn.reply.strip():
            # 整体回复再兜一次：命中就把进入历史/记忆的文本也换成安全回复
            verdict = guard.check_output(turn.reply, turn.text)
            if not verdict.ok:
                self.log.warning("回复整体命中 %s → 历史与记忆改用安全回复", verdict.reason)
                turn.reply = verdict.replacement
                turn.guard_replaced = True
            self._remember(turn)
            self._queue_episode(turn)      # 先答后记：写入走后台线程

        self._finish(turn, TurnState.DONE if (any_sentence or turn.reply) else TurnState.FAILED)

    def _finish(self, turn: Turn, state: str, error: str = "") -> None:
        turn.state = state
        turn.error = error
        turn.t_done_ns = now_ns()
        self.log.info("turn %d %s (%.0fms)", turn.turn_id, state, turn.latency_ms())
        self._safe_out(("turn_end", turn))

    def _cancelled(self, turn: Turn) -> bool:
        return self._cancel_flag.is_set() or self.stop_event.is_set()

    # -- ASR / LLM / TTS -------------------------------------------------
    def _transcribe(self, audio: np.ndarray) -> str:
        """本地 faster-whisper 优先；不可用时走 云 ASR → StubASR 降级链。

        本地那份可能是 StubASR（体检没过的占位，transcribe 返回空串而不是
        (segments, info) 二元组）。所以这里先看 produces_text()：
        假的就直接往下走云端链，别在占位上白跑一趟。
        """
        local = self._asr
        if local is not None and getattr(local, "produces_text", lambda: True)():
            # 走 transcribe_guarded 而不是裸 transcribe：静音会被 Whisper
            # 幻觉成一段自信的废话（实测见 services/audio/asr.py 注释），
            # 数字人会因此自己跟自己聊起来。
            from services.audio.asr import transcribe_guarded
            return transcribe_guarded(local, audio, language="zh", beam_size=1)
        chain = self._asr_chain
        if chain is None:
            return ""
        return chain.invoke("transcribe", audio,
                            sample_rate=self.cfg.audio.sample_rate, language="zh") or ""

    def _llm_stream(self, text: str, memory_text: str = ""):
        """本地 OpenAI 客户端优先；不可用时走 云 API → HeuristicChat 降级链。"""
        messages = self._build_messages(text, memory_text)
        d = self.cfg.dialogue
        if self.cfg.nexusflow.enabled:
            return self._nexusflow_chat.stream(
                messages, temperature=d.temperature, max_tokens=d.max_tokens
            )
        if self._llm is not None:
            stream = self._llm.chat.completions.create(
                model=d.llm_model, messages=messages, stream=True,
                temperature=d.temperature, max_tokens=d.max_tokens,
            )
            return _iter_deltas(stream)
        chain = self._chat_chain
        if chain is None:
            return iter(())
        return chain.invoke_stream("stream", messages,
                                   temperature=d.temperature, max_tokens=d.max_tokens)

    def _build_messages(self, text: str, memory_text: str = "") -> list[dict]:
        messages = [{"role": "system", "content": self._system_prompt()}]
        if memory_text:
            # 记忆单独成段：便于观察"它这轮到底看到了什么"，也便于按预算裁剪
            messages.append({"role": "system", "content": memory_text})
        messages.extend(self._history[-self._history_turns * 2:])
        messages.append({"role": "user", "content": text})
        return messages

    def _speak_checked(self, guard: ProfileGuard, sentence: str, turn: Turn) -> bool:
        """先过第 2 道校验（输出后校验）再合成。命中就换成安全回复，只换一次。"""
        verdict = guard.check_output(sentence, turn.text)
        if not verdict.ok:
            self.log.warning("输出校验拦截 %s → 替换为安全回复", verdict.reason)
            if turn.guard_replaced:
                return False                # 已经替换过一次，不再重复播报
            turn.guard_replaced = True
            sentence = verdict.replacement
        return self._speak_sentence(sentence, turn)

    def _speak_sentence(self, sentence: str, turn: Turn) -> bool:
        """合成一句并写入输出队列。返回是否真的产出了音频。

        表达层（expression_enabled）在这里生效：按句推断语种、路由音色、按用户情绪
        映射韵律——本地引擎不吃 speed/pitch 参数时，在 PCM 上落韵律作兜底。
        """
        sentence = sentence.strip()
        if not sentence:
            return False
        if self._cancelled(turn):
            return False

        turn.state = TurnState.SPEAKING
        sr = self.cfg.audio.sample_rate
        plan = self._plan_speech(sentence, turn)     # None = 表达层关闭 → 与旧行为一致
        produced = False
        for block in self._synthesize(sentence, sr, plan):
            if self._cancelled(turn):
                return produced
            arr = np.asarray(block, dtype="float32").reshape(-1)
            if arr.size == 0:
                continue
            if plan is not None and self._prosody_enabled:
                arr = apply_prosody(arr, sr, plan.prosody)
            produced = True
            self._seq += 1
            pkt = AudioPacket(
                pts_ns=now_ns(), seq=self._seq, sample_rate=sr, channels=1, samples=arr,
            )
            self.out_q.put(pkt)
            if getattr(self, "out_q_mouth", None) is not None:
                self.out_q_mouth.put(pkt)
            # 半双工：记账"还没播完的音频时长"
            self._tts_buffered_s += arr.size / sr
        return produced

    def _synthesize(self, sentence: str, sr: int, plan: SpeechPlan | None):
        """本地 TTS 引擎优先；不可用时走 云 TTS → SilentTTS 降级链。"""
        if self._tts is not None:
            return self._tts.stream(sentence, sr)
        chain = self._tts_chain
        if chain is None:
            return iter(())
        kw = plan.tts_kwargs() if plan is not None else {}
        return chain.invoke_stream("synthesize", sentence, sr, **kw)

    # -- 表达层（情感韵律 + 多语言音色路由）------------------------------
    def _plan_speech(self, sentence: str, turn: Turn) -> SpeechPlan | None:
        """组装发声计划；表达层关闭时返回 None（调用方走原始合成路径）。"""
        if not self._expression_enabled:
            return None
        emotion, intensity = self._turn_emotion(turn)
        d = self.cfg.dialogue
        return plan_speech(
            sentence, emotion=emotion, intensity=intensity,
            voice_map=dict(getattr(d, "tts_voice_map", {}) or {}),
            default_voice=getattr(d, "tts_cloud_voice", "") or "",
        )

    def _turn_emotion(self, turn: Turn) -> tuple[str, float]:
        """从用户这轮的话推情绪（共情镜像：它跟着用户的情绪说话）。拿不到就中性。"""
        perception = self._perception
        if perception is None or not turn.text:
            return "neutral", 1.0
        try:
            res = perception.analyze_text_emotion(turn.text)
            return res.label, float(res.confidence)
        except Exception:       # noqa: BLE001 —— 情绪识别失败不能拖垮发声
            return "neutral", 1.0

    def _remember(self, turn: Turn) -> None:
        self._history.extend([
            {"role": "user", "content": turn.text},
            {"role": "assistant", "content": turn.reply},
        ])
        keep = self._history_turns * 2
        if len(self._history) > keep:
            del self._history[:-keep]

    # ----------------------------------------------------------------- step
    def step(self) -> None:
        mode = self.state.mode
        if not self.enabled or mode is not Mode.AVATAR:
            if self._utterance:
                self._utterance.clear()      # 切模式丢掉半句，避免跨模式串话
            self._cancel_current()
            self._idle()
            return

        # 1) 收音频（半双工：正在播放就不收，避免自激）
        if self._half_duplex_active():
            self._drain_input()
        else:
            pkt = self.in_q.get(timeout=0.02)
            if pkt is not None and pkt.samples is not None:
                self._consume_audio(pkt)

        # 2) 取 worker 产出（非阻塞，永不卡住）
        self._poll_worker()

    def _half_duplex_active(self) -> bool:
        """TTS 还在播 → 不收音。"""
        if self._tts_buffered_s > 0.02:
            self._tts_buffered_s -= self.cfg.audio.block_ms / 1000.0
            return True
        self._tts_buffered_s = 0.0
        return False

    def _drain_input(self) -> None:
        """丢掉这期间进来的音频，防止播放结束后一次性涌进来。"""
        for _ in range(8):
            if self.in_q.get(timeout=0.0) is None:
                break

    def _consume_audio(self, pkt: AudioPacket) -> None:
        if self._is_speech(pkt.samples):
            if not self._utterance and self._current is not None:
                # 用户在他回答时插话：取消当前轮
                self._cancel_current()
            self._utterance.append(pkt.samples)
            self._silence_ms = 0.0
        else:
            self._silence_ms += pkt.duration_ms
            if self._utterance and self._silence_ms >= self.cfg.dialogue.vad_silence_ms:
                self._on_utterance_final()

        # 防止长时间不说话把内存吃满（30s 上限）
        if sum(x.size for x in self._utterance) / self.cfg.audio.sample_rate > 30:
            self._utterance.clear()

    def _poll_worker(self) -> None:
        while True:
            try:
                kind, turn = self._turn_out.get_nowait()
            except queue.Empty:
                return
            if kind == "turn_end":
                if self._current is not None and turn.turn_id == self._current.turn_id:
                    self._current = None
                self.metrics.observe(turn.latency_ms())
                if turn.state in (TurnState.FAILED, TurnState.CANCELLED) and not turn.reply:
                    self.log.warning("turn %d 未产出回复: %s", turn.turn_id, turn.error)

    def _cancel_current(self) -> None:
        if self._current is not None:
            self._cancel_flag.set()
            self.log.info("cancel turn %d（用户插话或切换模式）", self._current.turn_id)
            self._current = None
        # 清掉可能残留的取消标记（worker 下一轮开始前会重新读）
        self._cancel_flag.clear()

    @staticmethod
    def _idle(ms: int = 20) -> None:
        time.sleep(ms / 1000)

    # -- 语音端点检测（能量门限，够用且零依赖） ---------------------------
    def _is_speech(self, block: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(np.square(block, dtype="float32")) + 1e-12))
        return rms > self.cfg.dialogue.vad_rms_threshold

    # -- 一句话说完了 ---------------------------------------------------
    def _on_utterance_final(self) -> None:
        audio = np.concatenate(self._utterance).reshape(-1)
        self._utterance.clear()
        self._silence_ms = 0.0
        if len(audio) < self.cfg.audio.sample_rate * 0.3:   # 短于 300ms 当噪声
            return

        if self._current is not None:
            self._cancel_current()

        self._turn_seq += 1
        turn = Turn(turn_id=self._turn_seq, audio=audio)
        self._current = turn
        try:
            self._turn_in.put_nowait(turn)
        except queue.Full:
            self.log.warning("turn 队列已满，丢弃本轮")
            self._current = None
            return
        self.log.info("submit turn %d (%.1fs 音频)", turn.turn_id,
                      len(audio) / self.cfg.audio.sample_rate)

    # ------------------------------------------------------------------ 生命周期
    def teardown(self) -> None:
        self._worker_stop.set()
        self._cancel_flag.set()
        # 记忆：先把没落盘的写完（不丢最后一轮），再停写入线程、关库
        if getattr(self, "_mem_stop", None) is not None:
            self.flush_memory(timeout=2.0)
            self._mem_stop.set()
        if self._memory is not None:
            try:
                self._memory.close()
            except Exception:       # noqa: BLE001
                pass
            self._memory = None
        # 释放 CUDA 资源，把显存让给 MIRROR
        for attr in ("_asr", "_llm", "_tts"):
            setattr(self, attr, None)
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass

    # ------------------------------------------------------------------ 观测
    def stats(self) -> dict:
        return {
            "turns": self._turn_seq,
            "history": len(self._history) // 2,
            "half_duplex": self._tts_buffered_s > 0.02,
            "current": self._current.state if self._current else None,
            "latency_p95_ms": round(self.metrics.p95, 1),
            "profile": self._current_profile().value,
            "expression": self._expression_enabled,
            "memory": self._memory.stats() if self._memory is not None else None,
        }


def _iter_deltas(stream):
    """把 OpenAI 的流式响应摊平成文本增量序列。"""
    for chunk in stream:
        if not getattr(chunk, "choices", None):
            continue
        delta = chunk.choices[0].delta
        content = getattr(delta, "content", None)
        if content:
            yield content
