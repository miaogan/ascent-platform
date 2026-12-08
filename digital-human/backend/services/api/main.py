"""API Server：把 Cortex + Memory + Dialogue 暴露成 HTTP/WebSocket。

定位
----
这是"远程后端"的最小闭环层。**不改动现有 services/dialogue/main.py**——那套是本地
supervisor 编排的全链路服务（麦克风/摄像头/口型），这层只管"把对话能力喂给前端"：
文本对话（最稳，先跑通）+ 实时语音对话（WebSocket，mock ASR/TTS 占位）。

解耦设计：
  桌面端 ──HTTP/WS──▶ 本 API Server ──内部函数调用──▶ Cortex / Memory / Persona
                      │
                      └──不碰──▶ services/dialogue/main.py（保留给本地全链路）

端点
----
  GET  /health           健康检查（版本 / 状态 / 已加载模块）
  POST /chat             文本对话（先跑通闭环）
  WS   /ws/chat          实时对话（后续扩展）
  WS   /ws/drive         口型驱动帧流（VRM / Live2D 前端用）
  WS   /ws/room          直播式聊天室（弹幕汇聚 → 加权挑选 → 主播回复广播）
  GET  /room/fans        亲密榜（房管/主播查看）
  POST /room/admin       房管操作：设身份（关注/粉丝牌/大航海）、拉黑词
  POST /cortex/run       Cortex 单次执行（调试用）
  GET  /memory/recall    记忆检索（query + top_k）
  GET  /memory/stats     记忆库统计
  POST /auth/session     发轻量会话令牌（v1.5 身份地基，本地无密码）
  GET  /auth/whoami      回显当前来源账户（带不带令牌都合法）
  GET  /auth/users       列出全部账号（v2.0 RBAC，admin）
  POST /auth/set_role    分配角色 guest/user/admin（v2.0 RBAC，admin）
  GET  /persona/list     列出全部人格档案 + 当前激活 id（多人格地基）
  POST /persona/activate 切换当前激活人格（多人格地基，admin）
  GET  /team/list        列出全部团队 → 成员清单（团队地基）
  POST /team/create      建空团队（团队地基，admin，幂等）
  POST /team/assign      把人格加入团队（团队地基，admin，单团队归属）
  *    /system/sandbox/* 明天沙箱：审核器人格/提案/终审/沙箱对话（三备份容灾批 4）
  *    /autonomy/*        自主循环：内在状态/自主反思/主动消息（三备份容灾批 5）
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from queue import Queue
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# numba 默认把 JIT 缓存写进 site-packages（conda 环境只读时 tempfile 会重试
# 上万次，每次几秒）——首次 TTS 加载要 import librosa，一旦走到这里就永久卡住，
# 表现为 /chat 发出后十几分钟不返回、TTS 引擎永远"未就绪"。
# 与 tests/conftest.py 同一口径：把缓存目录指到仓库内可写路径。
# 必须在任何 librosa/numba 导入之前设置，所以放在这里而不是 lifespan。
_NUMBA_CACHE = ROOT / "outputs" / "_cache" / "numba"
_NUMBA_CACHE.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("NUMBA_CACHE_DIR", str(_NUMBA_CACHE))

from libs.cortex import Cortex, ToolGateway, RiskLevel  # noqa: E402
from libs.config import load_config  # noqa: E402
from libs.danmaku import Danmaku, DanmakuPicker, PickPolicy  # noqa: E402
from libs.expression import EMOTION_LABELS  # noqa: E402
from libs.fandom import GAIN_DANMAKU, GAIN_PICKED, FandomStore  # noqa: E402
from libs.lipsync import (  # noqa: E402
    DEFAULT_RATE_HZ,
    DEFAULT_SAMPLE_RATE,
    Blinker,
    DriveFrame,
    DriveTracker,
    SyntheticDrive,
)
from libs.memory import MemoryStore, make_memory_store, LOCAL_ACCOUNT  # noqa: E402
from libs.accounts import (AccountStore, ROLE_GUEST, ROLE_USER, ROLE_ADMIN,  # noqa: E402
                           DEFAULT_SESSION_TTL_MS, role_at_least)
from libs.accounts import DEFAULT_DB as _ACCOUNTS_DEFAULT_DB  # noqa: E402
from libs.perception import build_perception  # noqa: E402
from libs import voice_model_pg  # noqa: E402
from libs import voice_train_runner  # noqa: E402
from libs import ip_project_pg  # noqa: E402

log = logging.getLogger("api")

# ---------------------------------------------------------------- 全局单例
_state: dict[str, Any] = {}


def _load_state() -> None:
    """懒加载配置 / Cortex / Memory——只在第一次请求时真加载，--dry-run 也能跑。"""
    if _state:
        return
    default_cfg = ROOT / "configs" / "default.yaml"
    cfg_path = Path(
        _state.get("config_path")
        or os.environ.get("LDT_CONFIG_PATH")
        or default_cfg
    )
    cfg = load_config(cfg_path)
    # 记下**实际**用的配置路径与加载时刻。原来这里只用 _state.get() 读、
    # 从来没有写，于是 /health 说不出"当前生效的是哪份配置"，用户改了配置
    # 也没法判断是改错了还是没重启。summary.config.stale 靠这两个值算。
    _state["config_path"] = str(cfg_path)
    _state["config_loaded_at"] = time.time()
    nexusflow_client = None
    knowledge_search = None
    if cfg.nexusflow.enabled:
        from libs.nexusflow import NexusFlowClient
        nexusflow_client = NexusFlowClient(cfg.nexusflow)

        def knowledge_search(query: str, top_k: int = 3, *, _ctx=None) -> str:
            rows = nexusflow_client.knowledge_search(query, top_k=top_k)
            if not rows:
                return "知识库无命中"
            lines = []
            for row in rows:
                text = str(row.get("text") or row.get("content") or "").strip()
                source = str(row.get("title") or row.get("source") or row.get("doc_id") or "")
                if text:
                    lines.append(f"[{source or '知识库'}] {text}")
            return "\n".join(lines) or "知识库无命中"

        knowledge_search.wants_ctx = True

    gateway = ToolGateway(
        memory_path=cfg.dialogue.memory_path,
        store_getter=_mem,
        knowledge_search=knowledge_search,
    )

    # ---- Reasoner：有 LLM 降级链就用链，一条都不剩才退回 Heuristic ----
    # 注意这里判断的是「降级链上有没有可用档位」，不再是单点 llm_base_url——
    # 迁移到 dialogue.llm_chain 之后，只判 llm_base_url 会让 API 层静默退回
    # 启发式（症状：/chat 能返回，但内容是"我听到了…"这种兜底话，看不出走了 LLM）。
    from libs.backends import BackendChain, backend_config_from_dialogue, build_chat_chain
    from libs.cortex import LLMReasoner, HeuristicReasoner
    if cfg.nexusflow.enabled:
        reasoner = LLMReasoner(
            llm_base_url="",
            llm_model=cfg.nexusflow.chat_model,
            llm_api_key="",
            persona_path=None,
            memory_path=cfg.dialogue.memory_path,
            timeout_s=cfg.nexusflow.timeout_s,
            chat_chain=BackendChain("chat", [nexusflow_client.chat_backend()]),
            fail_closed=True,
        )
        reasoner.available_tools = {"knowledge.search"}
        _state["reasoner"] = "nexusflow"
        _state["llm_chain"] = [f"nexusflow:{cfg.nexusflow.chat_model}"]
    else:
        endpoints = backend_config_from_dialogue(cfg.dialogue).llm_endpoints()
        if endpoints:
        # 多人格地基：不传 persona_path，让 LLMReasoner 每轮现读当前激活人格
        # （data/personas/_active.txt 指针，缺省回退 cfg/旧单份）。切换激活人格即时生效。
            reasoner = LLMReasoner(
                llm_base_url=endpoints[0].base_url,
                llm_model=endpoints[0].model,
                llm_api_key=endpoints[0].api_key,
                persona_path=None,
                memory_path=cfg.dialogue.memory_path,
                timeout_s=endpoints[0].timeout,
                chat_chain=build_chat_chain(backend_config_from_dialogue(cfg.dialogue)),
            )
            _state["reasoner"] = "llm"
            _state["llm_chain"] = [e.label or e.model for e in endpoints]
        else:
            reasoner = HeuristicReasoner()
            _state["reasoner"] = "heuristic"

    _state["cortex"] = Cortex(reasoner=reasoner, gateway=gateway)
    _state["memory_path"] = cfg.dialogue.memory_path
    _state["memory_store"] = None   # 延迟到真正需要时再开连接
    _state["nexusflow_client"] = nexusflow_client
    _state["startup_ts"] = int(time.time())
    _state["config"] = cfg


def _tts_health() -> dict:
    """/health 里的 TTS 段。每次现算，永不缓存。

    引擎是懒加载的，CosyVoice 加载失败会静默退成 EdgeTTS（云音色、不认
    人格参考音）。缓存启动时那份的话，/health 会一直报配置里的 cosyvoice，
    让人以为音色正常——"所有角色声音都不对"就是这么被藏起来的。
    """
    try:
        return _tts_status(_state["config"])
    except Exception as e:                                     # noqa: BLE001
        d = getattr(_state.get("config"), "dialogue", None)
        return {"engine": getattr(d, "tts_engine", "?"), "will_speak": False,
                "loaded": False, "reason": "体检异常: %s" % e}


def _mem() -> MemoryStore:
    if _state.get("memory_store") is None:
        cfg = _state.get("config")
        backend = getattr(cfg.dialogue, "memory_embed_backend", None) if cfg else None
        local = make_memory_store(
            _state["memory_path"], embed_backend=backend)
        if cfg is not None and cfg.nexusflow.enabled:
            from libs.nexusflow_memory import NexusFlowMemoryStore
            _state["memory_store"] = NexusFlowMemoryStore(
                _state["nexusflow_client"], local)
        else:
            _state["memory_store"] = local
    return _state["memory_store"]


def _archive_due_check() -> None:
    """每日归档兜底检查（三备份容灾批 2）：距上次归档 ≥24h 自动补一次。

    归档语义见 archive_today_to_yesterday（幂等，水位增量），失败只打日志
    不阻断服务——归档是安全网，不该把聊天拖死。:_memory: 测试库跳过（避免
    测试间串扰产生跨用例的 yesterday 行）。
    """
    if str(_state.get("memory_path")) == ":memory:":
        return
    try:
        ms = _mem()
        last = _last_archive_ts(ms)
        now_ms = _now_ms()
        if last is None or now_ms - last >= 24 * 3_600_000:
            out = ms.archive_today_to_yesterday()
            log.info("每日归档（自动兜底）: +%s epi / +%s sem",
                     out["episodic"], out["semantic"])
    except Exception as e:                                     # noqa: BLE001
        log.warning("每日归档兜底检查失败（不阻断服务）: %s", e)


def _last_archive_ts(ms) -> int | None:
    """上次归档水位（ms）。读不到返回 None = 当作没归档过，让幂等归档兜一次。

    SQLite 后端是 ``ms._db.execute``（dict 行），PG 后端没有 ``_db``——改造前这里
    直接怼 ``_db``，导致 memory_embed_backend=PG 时每次启动都抛
    ``'MemoryStorePG' object has no attribute '_db'``，归档功能静默失效。
    """
    sql = ("SELECT ts FROM memory_audit WHERE action='archive'"
           " AND reason='today_to_yesterday' ORDER BY id DESC LIMIT 1")
    if hasattr(ms, "_db"):                                   # SQLite
        with ms._lock:
            row = ms._db.execute(sql).fetchone()
        return int(row["ts"]) if row else None
    with ms._lock, ms._cur() as cur:                          # PG
        cur.execute(sql)
        row = cur.fetchone()
    if not row:
        return None
    return int(row["ts"] if isinstance(row, dict) else row[0])


# ---------------------------------------------------------------- 口型驱动中枢
def _now_ms() -> int:
    return int(time.time() * 1000)


# 直播间上台人格的**初始值**：大肥鱼（鲸鱼娘）。素材是 Live2D whale-girl，
# 人格是 da_feiyu。这个值只在房间首次创建时兜底；之后 /room/persona 可随时切换，
# 传空串 = 跟随全局激活人格。切换只影响这个房间，不改全局指针。
ROOM_HOST_PERSONA = "da_feiyu"


class _RoomState:
    """直播式聊天室的全局状态（单例，见 _room()）。

    为什么收在一个类里：观众集合 / 挑选器 / 粉丝库 / 后台任务是一组
    同生共死的东西——任何一个换成全局变量，测试里就得 monkeypatch 四处。
    """

    def __init__(self) -> None:
        self.viewers: dict[WebSocket, dict] = {}        # ws → {user_id, nickname}
        self.picker = DanmakuPicker(PickPolicy())
        self.fandom: FandomStore | None = None
        self.loop_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()                     # 串行化"挑一条→生成→播报"
        self.announce: str = ""                         # 直播公告（空=无公告）
        # 自动欢迎 + 关键词自动回复规则（F 功能，可运行时改）
        self.welcome_enabled: bool = True
        # 关键词 → 回复模板。{nick} 会被替换成观众昵称。命中即秒回，不占 LLM。
        self.auto_rules: list[tuple[str, str]] = list(_DEFAULT_AUTO_RULES)
        # 直播投票（B 功能）：单活跃、纯内存、一人一票可改票、零商业化
        from libs.vote import VoteManager
        self.votes = VoteManager()
        # 慢速模式（C 功能）：每用户最小发言间隔（毫秒），0=关闭。防刷屏。
        # 只限发言频率，不影响弹幕内容/翻牌资格。
        self.slow_mode_interval_ms: int = 0
        self._last_danmaku_ms: dict[str, int] = {}      # user_id → 上次发言时刻
        # 直播间**上台人格**（谁在播）：初值是大肥鱼，可由 /room/persona 改写。
        # 空串 = 跟随全局激活人格（措辞与音色都按它走）。
        # 与 /persona/activate 的区别：那只改全局指针、影响所有页面；这里只管本房间。
        self.persona_id: str = ROOM_HOST_PERSONA

    def ensure_fandom(self) -> FandomStore:
        if self.fandom is None:
            self.fandom = FandomStore()
        return self.fandom


# 自动欢迎 + 关键词自动回复（F 功能）的默认规则。
# 关键词命中即秒回，不走 LLM、不占翻牌节拍——让房间"活"起来不靠真人盯。
# {nick} 占位观众昵称。规则可运行时通过 /room/autorule 增删。
_DEFAULT_AUTO_RULES: tuple[tuple[str, str], ...] = (
    ("早上好", "早呀 {nick}～欢迎来到直播间！"),
    ("晚上好", "晚上好 {nick}～今天也来陪我啦"),
    ("点个关注", "谢谢 {nick} 的关注！常来玩呀"),
    ("主播好", "你好呀 {nick}，我是溟月鲸鱼娘~"),
)

_ROOM: _RoomState | None = None


def _room() -> _RoomState:
    global _ROOM
    if _ROOM is None:
        _ROOM = _RoomState()
    return _ROOM


async def _room_send(ws: WebSocket, obj: dict) -> bool:
    """发给单个观众；连接死了就顺手摘掉。返回是否还活着。"""
    try:
        await ws.send_text(json.dumps(obj, ensure_ascii=False))
        return True
    except Exception:                                     # noqa: BLE001
        _room().viewers.pop(ws, None)
        return False


async def _room_broadcast(obj: dict) -> None:
    """广播给所有在线观众（弹幕回显 + 主播回复都走这里）。"""
    dead = [ws for ws in list(_room().viewers)
            if not await _room_send(ws, obj)]
    for ws in dead:
        _room().viewers.pop(ws, None)


def _room_user_payload(user_id: str, nickname: str) -> dict:
    """拼一条弹幕/回复里"谁在说"的段（含头衔，前端按它上色）。"""
    room = _room()
    try:
        prof = room.ensure_fandom().get(user_id)
        title, weight = prof.title, prof.weight
    except KeyError:
        title, weight = "路人", 1.0
    return {"user_id": user_id, "nickname": nickname,
            "title": title, "weight": round(weight, 2)}


def _match_auto_rule(room: _RoomState, text: str) -> str | None:
    """关键词命中检测：返回回复模板（含 {nick} 占位），没命中返回 None。

    子串包含即命中（弹幕本来就短），大小写不敏感。多条命中取第一条——
    规则列表有序，主播可把高优先的排前面。
    """
    low = text.lower()
    for kw, reply in room.auto_rules:
        if kw.lower() in low:
            return reply
    return None


class _DriveHub:
    """口型驱动中枢：把"当前在说什么"翻译成驱动量（见 libs/lipsync.py 的分工）。

    数据源优先级：**真实音频 > 合成兜底 > 静默**。
      · 真实音频：客户端通过 /ws/drive 把 PCM（48kHz 单声道 float32）推上来。
        当前 TTS 在 dialogue / avatar 进程里，跨进程接过来要动 supervisor，
        所以先用"客户端推"这条等价路径把协议和前端跑通——接法变了，
        **驱动帧协议和前端都不用改**。
      · 合成兜底：没有音频时按文本节奏造一条包络，让前端能看到"在说话"。
        帧里 source="synthetic"，前端必须如实显示，别当真口型。

    两路附加输出（都不影响上面这条主链路）
    ------------------------------------
    · **viseme**：``DriveTracker.viseme_fn`` 钩子接 ``VisemeAnimator``，
      于是驱动帧带上五元组口型。合成兜底那条路不走 viseme——
      它连音素边界都没有，硬造一套反而是假数据。
    · **a2d**：2D 虚拟主播参数层（libs/vtuber2d.py）。挂成 DriveFrame 的
      附加字段，3D 前端（vrm.html）不读，2D 前端（vtuber2d.html）读。
      两条路共用同一条 WS、同一帧率，**切换渲染器不用重连**。
    """

    def __init__(self, *, rate_hz: int = DEFAULT_RATE_HZ) -> None:
        from libs.viseme import VisemeAnimator
        from libs.vtuber2d import Avatar2DController

        self.rate_hz = int(rate_hz)
        self.viseme = VisemeAnimator()
        self.tracker = DriveTracker(
            rate_hz=self.rate_hz,
            viseme_fn=lambda text, ts: self.viseme.weights(ts),
        )
        self.synth = SyntheticDrive(rate_hz=self.rate_hz)
        self.blinker = Blinker()
        self.avatar2d = Avatar2DController()
        self.perception = build_perception()
        self._expr = "neutral"
        self._zh_ratio = 1.0
        self.last_source = "idle"
        # TTS 人声播放窗口 [起, 起+dur]。有人声时口型由 viseme 轨驱动，
        # 不再需要合成包络撑场面——两者时间轴必须一致，否则嘴会抢拍/拖拍。
        self._tts_until_ms = 0
        self._tts_dur_ms = 0
        self._last_tts: tuple[str, int] | None = None
        self._tts_started_ms = 0
        self._tts_request_id = ""
        self._last_source_asset_ids: list[str] = []
        self._last_spoken_text = ""
        # 打断计数：stop_speaking 每次 +1。后台合成线程（chat-tts）在合成前记下
        # 当时的代次，合成完发现已过期就作废本句，不再入队广播。
        self._speak_gen = 0
        # 本句的语气来源：True=调用方显式指定（前端选的表情），False=逐句分析得来
        self._expr_forced = False
        self._expr_intensity = 0.85
        # 非强制情绪（自动逐句分析出来的）的保质期：每帧都会把 expr 下发给前端，
        # 后端不主动收回，鲸鱼娘就会一直挂着上一句的脸（例如一句气话之后整场都在生气）。
        self._expr_hold_ms = 8000
        self._expr_until_ms = 0

    def _speech_segments(self, text: str) -> list[tuple[str, "object"]]:
        """把整段话切成「一句一段」，每段带自己的韵律。

        为什么切：整段话只套一套 rate/pitch，念出来就是旁白——"太好了！
        不过我有点累。"前半句该雀跃、后半句该泄气，一套参数念不出这个起伏。
        按句切、每句单独分析情绪，段落里才有语气变化。

        情绪来源的优先级：**调用方显式指定 > 逐句分析**。
        前端的"选个表情再说话"是用户在指定语气，不能被逐句分析盖掉。
        """
        from libs.expression import (intensity_from_confidence, prosody_for,
                                     shape_text, split_sentences)

        sents = split_sentences(text) or ([text.strip()] if text.strip() else [])
        segs: list[tuple[str, object]] = []
        for s in sents:
            if not s:
                continue
            if self._expr_forced:
                emo, k = self._expr, self._expr_intensity
            else:
                r = self.perception.analyze_text_emotion(s)
                emo, k = r.label, intensity_from_confidence(r.confidence)
            p = prosody_for(emo, intensity=k)
            segs.append((shape_text(s, p), p))
        return segs

    def _synth_tts(
        self,
        text: str,
        persona_id: str | None = None,
        *,
        tts_override: Any | None = None,
    ) -> tuple[int, str, str]:
        """调用 TTS 引擎合成这句，返回 (真实时长 ms, wav 的 base64, 前置提示文案)。

        第三个返回值是**音频显式标识**（"本内容由 AI 生成合成"）的文案——
        提示已混进音频开头，调用方拿它去对齐 viseme 轨（否则嘴会比声音慢拍）。
        没插提示时是空串。

        现场选人：persona_id 显式给了就用它的音色；None 回退当前激活人格（缺省兜底）。

        按句合成再拼回去，每句用各自的韵律：**只认 rate/pitch/volume 的引擎
        靠这三个旋钮出语气；不认的（CosyVoice / GPT-SoVITS / 占位）则由
        ``expression.apply_prosody`` 在 PCM 上落**。两条路都要真的改变声音，
        不许悄悄丢参数——所以下面按 ``takes_prosody()`` 显式分叉。

        任何一步失败都返回 (0, "", "")——上层会退回文本估算时长，
        口型照旧动，只是没有声音。失败原因进日志，别静默。
        """
        from services.audio.tts import trim_silence

        tts = tts_override or _tts()
        if tts is None or not tts.produces_audio():
            return 0, "", ""
        self._active_source_asset_ids = []
        self._last_source_asset_ids = []
        d = _state.get("config").dialogue if _state.get("config") else None
        expressive = bool(d and getattr(d, "expression_enabled", True))
        sr = DEFAULT_SAMPLE_RATE
        # 多人格：合成前把参考音切到指定人格（热切换，不换模型权重）。
        # 加锁——切换 + 合成须原子，否则并发两句可能用错音色。
        try:
            with _TTS_PROMPT_LOCK:
                _sync_tts_prompt(tts, persona_id)
                prefix_pcm, prefix_text = self._announce_clip(tts, sr)
                dur_ms, wav_b64 = self._synth_segments(
                    tts, text, sr, expressive, prefix_pcm=prefix_pcm)
                return dur_ms, wav_b64, (prefix_text if dur_ms else "")
        except Exception as e:                              # noqa: BLE001
            log.warning("TTS 合成失败（退回文本估算，无人声）: %s", e)
            return 0, "", ""

    def _announce_clip(self, tts, sr: int):
        """到点则返回"AI 生成"提示语音 PCM（已合成、已缓存）+ 文案，否则 (None, "")。

        缓存键 = (引擎, 文案, 采样率)：文案改了就重合成一次，之后每句只读缓存，
        不重复花合成时间。提示长度约 4~5 秒，只在首句/周期点付出一次。

        合成失败只记日志、不拦本句——提示是合规要求，但不能因为一句提示合成失败
        就让用户听不到回复（整场没声音是更大的问题）。失败了不占名额，下句重试。
        """
        ann = _audio_announcer()
        if not ann.due():                     # 便宜的前置判断，避免无谓找缓存
            return None, ""
        text = ann.text.strip()
        from services.audio.tts import trim_silence

        cache = _state.get("announce_cache") or {}
        key = (tts.describe(), text, int(sr))
        pcm = cache.get("pcm") if cache.get("key") == key else None
        if pcm is None:
            try:
                got = [c for c in tts.stream(text, sr) if c.size]
                self._active_source_asset_ids.extend(
                    getattr(tts, "last_asset_ids", []) or []
                )
                pcm = trim_silence(np.concatenate(got), sr) if got else None
            except Exception as e:                          # noqa: BLE001
                log.warning("AI 语音提示合成失败（本句照常播报，下句重试）: %s", e)
                return None, ""
            if pcm is None or not pcm.size:
                log.warning("AI 语音提示合成结果为空，跳过本次提示")
                return None, ""
            _state["announce_cache"] = {"key": key, "pcm": pcm}
        if not ann.claim():                   # 原子占位：并发时只有一句带提示
            return None, ""
        log.info("已插入 AI 生成语音提示：%s", text)
        return pcm, text

    def _synth_segments(self, tts, text: str, sr: int,
                        expressive: bool, prefix_pcm=None) -> tuple[int, str]:
        """按句合成再拼回（_synth_tts 的主体，抽出来以便参考音切换包裹原子性）。

        ``prefix_pcm`` 是音频显式标识（"AI 生成"语音提示），拼在正文之前，
        中间留 0.25 秒换气——直接首尾相接听感像吞字。
        """
        from services.audio.tts import trim_silence
        d = _state.get("config").dialogue if _state.get("config") else None
        try:
            segs = self._speech_segments(text) if expressive else [(text.strip(), None)]
            pieces: list[np.ndarray] = []
            n_segs = len(segs)
            # 语气是听出来的东西，出了偏差得能查：把每段的情绪/强度打出来
            if expressive and n_segs:
                log.info("发声 %d 段：%s", n_segs, " | ".join(
                    "%s《%s》%s" % (i, t, "中性" if p.is_neutral()
                                    else "%s×%.2f" % (p.emotion, p.intensity))
                    for i, (t, p) in enumerate(segs)))
            for i, (seg_text, pros) in enumerate(segs):
                if not seg_text:
                    continue
                got = [c for c in tts.stream(seg_text, sr, prosody=pros) if c.size]
                self._active_source_asset_ids.extend(
                    getattr(tts, "last_asset_ids", []) or []
                )
                if not got:
                    continue
                pcm = np.concatenate(got)
                # 引擎**没接管**的那几个维度才在 PCM 上补。
                # 不能只问 takes_prosody()：CosyVoice 只认 rate（speed），
                # 但 pitch/energy 它不认——用它的 prosody_parts() 算差集，
                # 补的正好是缺口，两边都不会算重。
                missing = _ALL_PROSODY_PARTS - tts.prosody_parts()
                if pros is not None and not pros.is_neutral() and missing:
                    # 引擎不吃的部分 → 在 PCM 上落（配置里可关）
                    if d is None or getattr(d, "prosody_enabled", True):
                        from libs.expression import apply_prosody
                        pcm = apply_prosody(pcm, sr, pros, parts=missing)
                # 切掉引擎送的前后空白：留着它，嘴会在说完之后继续动，
                # 而且按句合成时每句 1 秒的空白会叠起来。
                pcm = trim_silence(pcm, sr)
                if pcm.size:
                    pieces.append(pcm)
                    # 句间停顿按情绪给：兴奋是短促换气，犹豫/疲惫才停得久。
                    # 最后一句之后不加——那会让整段结尾拖一坨空白。
                    if pros is not None and i < n_segs - 1:
                        gap = max(60.0, min(260.0, float(pros.pause_ms)))
                        pieces.append(np.zeros(int(sr * gap / 1000.0),
                                               dtype=np.float32))
            if not pieces:
                return 0, ""
            pcm = np.concatenate(pieces)
            if pcm.size < 1024:
                return 0, ""
            if prefix_pcm is not None and getattr(prefix_pcm, "size", 0):
                gap = np.zeros(int(sr * 0.25), dtype=np.float32)
                pcm = np.concatenate([prefix_pcm, gap, pcm])
            self._last_source_asset_ids = list(dict.fromkeys(
                self._active_source_asset_ids
            ))
        except Exception as e:                                # noqa: BLE001
            log.warning("TTS 合成失败（%s），本句改用文本估算时长 %s", e, tts.describe())
            return 0, ""
        dur_ms = int(round(len(pcm) / sr * 1000))
        return dur_ms, _pcm_to_wav_b64(pcm, sr)

    def speak(self, text: str, *, expr: str | None = None,
              intensity: float | None = None,
              persona_id: str | None = None,
              request_id: str | None = None,
              tts_override: Any | None = None) -> int:
        """让数字人"说"这段文本，返回预计时长（毫秒）。空文本 → 0。

        现场选人：persona_id 显式给了就用它的音色；None 回退当前激活人格（缺省兜底）。
        """
        if not text or not text.strip():
            return 0
        self._tts_request_id = str(request_id or "")
        self._tts_started_ms = 0
        self._last_source_asset_ids = []
        gen = self._speak_gen          # 记下开说时的代次，用于识别"合成期间被打断"
        # 表情强度和韵律强度用同一个数：话说得含蓄，脸就不能夸张。
        # 显式指定（前端选了表情）时给 0.85——用户选了就该看得出来。
        if expr:
            self._expr_forced = True
            self._expr = expr
            self._expr_intensity = (0.85 if intensity is None
                                    else max(0.0, min(1.0, float(intensity))))
        else:
            from libs.expression import intensity_from_confidence
            r = self.perception.analyze_text_emotion(text)
            self._expr_forced = False
            self._expr = r.label
            self._expr_intensity = intensity_from_confidence(r.confidence)
        # 从这句开始重新计时：非强制情绪（自动分析）静默到点会回中性，
        # 强制情绪（前端选的）不看这个时间，保持到下一次显式变更。
        self._expr_until_ms = _now_ms() + self._expr_hold_ms
        # 情绪先落到 2D 控制器（带滞留），表情才不会瞬间变脸
        self.avatar2d.set_emotion(self._expr, _now_ms(),
                                  intensity=self._expr_intensity)
        self.tracker.reset()                 # 换一句就重开，别把上一句的包络带进来
        self.synth.stop()                    # 有人声时别让合成包络抢戏

        # ---- 先问 TTS：有人声就用它的真实时长，口型才对得上 ----
        if tts_override is None:
            tts_dur, tts_wav, tts_prefix = self._synth_tts(text, persona_id)
        else:
            tts_dur, tts_wav, tts_prefix = self._synth_tts(
                text, persona_id, tts_override=tts_override
            )
        if gen != self._speak_gen:
            # 合成期间用户点了「停」：这句作废——不回写 _last_tts（否则后台线程
            # 会把旧话入队、WS 照旧广播），也不铺口型窗口，避免声画不同步。
            self._last_tts = None
            return 0
        if tts_dur > 0:
            # 关键：口型轨和音频是同一个时长，viseme 按真人声节奏铺开。
            # 以前靠"4.5 字/秒"估算，说的快慢一变，嘴就抢拍/拖拍。
            dur = tts_dur
            self._tts_started_ms = _now_ms()
            self._tts_until_ms = self._tts_started_ms + dur
            self._tts_dur_ms = dur
            self.synth.stop()
        else:
            dur = self.synth.start(text, _now_ms(), expr=self._expr)
            self._tts_until_ms = 0
            self._tts_dur_ms = 0

        from libs.expression import detect_language
        # 语音提示已混在音频开头：viseme 轨必须连提示一起铺，否则嘴比声音慢几秒。
        spoken = (tts_prefix + text) if tts_prefix else text
        self._last_spoken_text = spoken
        self._zh_ratio = 1.0 if detect_language(spoken) in ("zh", "ja") else 0.0
        self.viseme.start(spoken, _now_ms(), dur, zh_ratio=self._zh_ratio)

        # 音频留给调用方下发（WS 广播 / 单连接下发）
        self._last_tts = (tts_wav, dur) if tts_wav else None
        return dur

    def stop_speaking(self) -> None:
        """立刻收声：停掉合成包络与口型轨，清空"正在播"的时间窗。

        客户端侧还得把已排队的音频停掉——那是前端的活（收到 stop / 新 say
        就停掉当前音源）。后端能做的是：不再产生新音频、下一帧起嘴不动。
        """
        self._speak_gen += 1        # 让正在合成的那句作废（见 speak() 里的代次比对）
        self.synth.stop()
        self.viseme.stop()
        self.tracker.reset()
        self._tts_until_ms = 0
        self._tts_dur_ms = 0
        self._tts_started_ms = 0
        self._tts_request_id = ""
        self._last_spoken_text = ""
        self._last_tts = None

    def push_audio(self, pcm: np.ndarray, ts_ms: int | None = None, *,
                   expr: str | None = None) -> float:
        """喂真实音频。真音频一到就停掉合成兜底，避免两路叠加。"""
        if expr:
            self._expr = expr
            self._expr_until_ms = _now_ms() + self._expr_hold_ms
            self.avatar2d.set_emotion(expr, ts_ms or _now_ms())
        self.synth.stop()
        # 注意**不停** viseme：真音频路径下口型由音频时间轴上的 viseme 驱动，
        # tracker 的 viseme_fn 会来问它。停了嘴就不动了。
        return self.tracker.push(pcm, ts_ms)

    def frame(self, ts_ms: int) -> DriveFrame:
        # 非强制表情到点回中性：不然一句自动识别的「生气」会一直挂在脸上，
        # 后面整场直播都收不回来。强制表情是用户在控制台点的，不看保质期。
        if (not self._expr_forced and self._expr != "neutral"
                and self._expr_until_ms and ts_ms >= self._expr_until_ms):
            self._expr = "neutral"
        blink = self.blinker.value(ts_ms)
        f = self.tracker.frame(ts_ms, expr=self._expr, blink=blink)
        if f.source == "audio":              # 麦克风真音频最优先（source=audio）
            self.last_source = "audio"
            return self._with_a2d(f, ts_ms, speaking=True)

        # TTS 人声窗口内：口型由 viseme 轨驱动，真人声节奏。
        # 与合成兜底的区别是——这里嘴的快慢跟的是**真实音频时长**，
        # 不是"4.5 字/秒"的估算，所以不会抢拍/拖拍。
        if ts_ms < self._tts_until_ms:
            v = self.viseme.weights(ts_ms)
            mv = round(max(v.values()), 4) if v else 0.0
            tf = DriveFrame(mouth=mv, blink=round(blink, 4), energy=mv,
                            expr=self._expr, source="tts", ts_ms=int(ts_ms),
                            visemes=v, request_id=self._tts_request_id)
            self.last_source = "tts"
            return self._with_a2d(tf, ts_ms, speaking=True)
        if self._tts_until_ms:               # 刚播完 → 收尾，别留尾巴
            self._tts_until_ms = 0
            self.viseme.stop()

        s = self.synth.frame(ts_ms, blink=blink)
        if s.source == "synthetic":
            self.last_source = "synthetic"
            # 合成兜底也挂 viseme：viseme 轨道与合成包络是**同一时间轴**
            # （都是这句的总时长），所以这条路上照样有音素级口型——
            # 没装 TTS 引擎时，前端看到的不是"只会同步张合的嘴"。
            v = self.viseme.weights(ts_ms)
            if v and max(v.values()) > 0.0:
                s = replace(s, visemes=v)
            return self._with_a2d(s, ts_ms, speaking=True)
        # 合成也结束了 → 真静默。这时把 viseme 轨道停掉，
        # 否则下次 speak 之前它还会残留上一句的尾巴。
        if not self.synth.active:
            self.viseme.stop()
        self.last_source = "idle"
        base = DriveFrame(blink=round(blink, 4), expr=self._expr,
                          source="idle", ts_ms=int(ts_ms))
        return self._with_a2d(base, ts_ms, speaking=False)

    def _with_a2d(self, f: DriveFrame, ts_ms: int, *, speaking: bool) -> DriveFrame:
        """给驱动帧挂上 2D 虚拟主播参数。"""
        try:
            a = self.avatar2d.frame(
                ts_ms, mouth=f.mouth, blink=f.blink,
                visemes=f.visemes if f.visemes else None,
                speaking=speaking, source=f.source,
            )
            object.__setattr__(f, "a2d", a.to_dict())
        except Exception as e:                                # noqa: BLE001
            # 2D 参数层出错不能拖垮 3D 那条路——那才是原来的主链路
            log.debug("a2d 参数计算失败: %s", e)
        return f


def _drive_hub() -> _DriveHub:
    if _state.get("drive") is None:
        _state["drive"] = _DriveHub()
    return _state["drive"]


# ---------------------------------------------------------------- TTS 引擎
def _tts_status(cfg) -> dict:
    """/health 里的 TTS 段：报**实际会出声的那个引擎**，别报配置意图。

    还没构造过引擎时不真加载（CosyVoice 加载要几十秒），只按配置推演——
    这样 /health 依然是毫秒级，同时能说清"为什么现在没声音、该补什么"。
    """
    obj = _state.get("tts_engine_obj")
    if obj is not None:
        # 原来 reason 只写"会出声"——退到 Edge 后 UI 看不出为什么，得翻日志。
        # 引擎自己记着 fallback_reason（"CosyVoice 加载失败: No module named torch"
        # 之类），直接带出来。
        why = str(getattr(obj, "fallback_reason", "") or "")
        base = ("会出声" if obj.produces_audio()
                else obj.describe() + " 是静音占位")
        return {
            "engine": obj.describe(),
            "will_speak": obj.produces_audio(),
            "loaded": True,
            "fallback": bool(why),
            "reason": base + (f"；降级原因：{why}" if why else ""),
        }
    d = cfg.dialogue
    if d.tts_engine == "cosyvoice":
        from services.audio.tts import cosyvoice_readiness, edge_tts_readiness
        ok, why = cosyvoice_readiness(d.tts_model_dir, d.tts_prompt_wav,
                                      d.tts_prompt_text,
                                      getattr(d, "tts_cosyvoice_root", ""))
        if ok:
            return {"engine": "cosyvoice", "will_speak": True, "loaded": False,
                    "reason": why}
        e_ok, e_why = edge_tts_readiness()
        if e_ok:
            return {"engine": "edge（CosyVoice 起不来时的替补）", "will_speak": True,
                    "loaded": False,
                    "reason": "CosyVoice 不可用：%s → 将用 EdgeTTS 出声" % why}
        return {"engine": "none", "will_speak": False, "loaded": False,
                "reason": "CosyVoice 不可用（%s），且 EdgeTTS 也不可用（%s）" % (why, e_why)}
    if d.tts_engine == "edge":
        from services.audio.tts import edge_tts_readiness
        ok, why = edge_tts_readiness()
        return {"engine": "edge", "will_speak": ok, "loaded": False, "reason": why}
    if d.tts_engine == "nexusflow":
        from libs import nexusflow_auth
        from services.audio.tts import nexusflow_readiness

        try:
            provider = nexusflow_auth.provider_from_dialogue(d)
        except nexusflow_auth.NexusFlowAuthError as exc:
            provider = str(exc)
        ok, why = nexusflow_readiness(
            getattr(d, "tts_nexusflow_url", ""),
            provider,
            getattr(d, "tts_nexusflow_voice_profile", ""),
            getattr(d, "tts_nexusflow_voice_model", ""),
        )
        return {"engine": "nexusflow", "will_speak": ok, "loaded": False, "reason": why}
    if d.tts_engine == "gptsovits":
        import os
        ok = os.path.isfile(d.tts_prompt_wav or "")
        return {"engine": "gptsovits", "will_speak": ok, "loaded": False,
                "reason": "参考音存在" if ok else "缺本人参考音 %s" % (d.tts_prompt_wav or "")}
    return {"engine": d.tts_engine, "will_speak": False, "loaded": False,
            "reason": "tts_engine=%s（none 或未识别）" % d.tts_engine}


# 韵律的三个维度。引擎报自己接管了哪几个（TTS.prosody_parts()），
# 剩下的才在 PCM 上补——差集为空时一步都不走。
_ALL_PROSODY_PARTS = {"rate", "pitch", "energy"}

# 多人格 TTS 参考音切换锁：切换参考音 + 合成须原子（合成并发，别让两句用错音色）。
_TTS_PROMPT_LOCK = threading.Lock()

# 多人格参考音根目录（每人格 data/voices/xb3/<pid>/prompt.wav+prompt.txt）。
# 抽成常量是为了测试可注入临时目录，别在测试里污染真实素材。
_XB3_VOICES_DIR = Path("data") / "voices" / "xb3"


# TTS 构造锁 + 降级重试冷却。
# 为什么需要冷却重试，而不是「构造一次就永久缓存」：build_tts 在 CosyVoice
# 起不来时**不抛错，而是降级返回 EdgeTTS**。旧实现把这份降级结果永久缓存，
# 于是「模型还在下载 / 显存临时不够」这种瞬时原因，一次失败就要重启服务才能
# 恢复，症状是所有角色都变成云音色、且除了 /health 之外没有任何提示。
_TTS_BUILD_LOCK = threading.Lock()
_TTS_RETRY_COOLDOWN_S = 180.0


def _tts_expected_engine() -> str:
    """配置里期望的引擎名（cosyvoice / edge / gptsovits）。"""
    try:
        return str(getattr(_state["config"].dialogue, "tts_engine", "") or "")
    except Exception:                                       # noqa: BLE001
        return ""


def _tts_degraded(obj: Any) -> bool:
    """构造结果是不是「替补引擎」（例如配置 cosyvoice 却拿到 EdgeTTS）。

    判据用引擎自报的 ``fallback_reason``（services/audio/tts.py 的 _mark_fallback
    打上的），不猜类名：测试会注入假引擎，类名猜法会把假引擎也当降级，
    进而真的去加载 2GB 模型，把 TTS 用例整批拖垮。
    """
    if obj is None:
        return True
    return bool(getattr(obj, "fallback_reason", ""))


def _tts() -> Any:
    """拿到 TTS 引擎（延迟构造：CosyVoice 加载一次要几十秒 + 2GB 显存）。

    与旧实现的两处差异：
      * 构造加锁——预热线程与首个请求撞车时也只加载一次；
      * 降级（期望 cosyvoice 却拿到 Edge）不永久缓存：冷却
        ``_TTS_RETRY_COOLDOWN_S`` 后重试。冷却期间继续用手上这份能出声的引擎，
        不为了让音色更真就把正在播的链路打断。
    """
    obj = _state.get("tts_engine_obj")
    now = time.time()
    retry_after = float(_state.get("tts_retry_after") or 0.0)
    if obj is not None and (not _tts_degraded(obj) or now < retry_after):
        return obj
    if obj is None and now < retry_after:
        return None
    with _TTS_BUILD_LOCK:
        # 双检：等锁期间别的线程可能已经建好了
        obj = _state.get("tts_engine_obj")
        now = time.time()
        retry_after = float(_state.get("tts_retry_after") or 0.0)
        if obj is not None and (not _tts_degraded(obj) or now < retry_after):
            return obj
        if obj is None and now < retry_after:
            return None
        from services.audio.tts import build_tts

        fresh = None
        try:
            fresh = build_tts(_state["config"].dialogue, log)
        except Exception as e:                                # noqa: BLE001
            log.warning("TTS 引擎构造失败（整条链路将无人声）: %s", e)
        _state["tts_built"] = True
        if fresh is None:
            # 重建失败时保留上一份（哪怕降级但能出声），别把声音整个弄丢
            _state["tts_engine_obj"] = obj
            _state["tts_retry_after"] = time.time() + _TTS_RETRY_COOLDOWN_S
            return obj
        _state["tts_engine_obj"] = fresh
        if _tts_degraded(fresh):
            _state["tts_retry_after"] = time.time() + _TTS_RETRY_COOLDOWN_S
            log.warning("TTS 已降级：期望 %s，实际 %s → %d 秒后重试",
                        _tts_expected_engine() or "?", fresh.describe(),
                        int(_TTS_RETRY_COOLDOWN_S))
        else:
            _state["tts_retry_after"] = 0.0
            log.info("TTS 引擎就绪：%s（会出声=%s）", fresh.describe(),
                     fresh.produces_audio())
        return fresh


def _tts_warmup_async() -> None:
    """后台预热 TTS，不阻塞启动。

    加载 CosyVoice 要几十秒 + 2GB 显存，放进 lifespan 会让 /health 都连不上。
    启动后先把它拉起来，用户第一句话就不用等这几十秒——正是"第一句特别慢"
    的来源。测试与 --dry-run 不预热：跑一条断言不该去加载 2GB 模型。
    """
    if "pytest" in sys.modules or "--dry-run" in sys.argv:
        return

    def run() -> None:
        try:
            obj = _tts()
            if obj is None:
                log.warning("TTS 预热失败：没有可用引擎（见上一条日志）")
        except Exception as e:                                # noqa: BLE001
            log.warning("TTS 预热异常（不阻断服务）: %s", e)

    threading.Thread(target=run, name="tts-warmup", daemon=True).start()


def _tts_would_speak() -> bool:
    """这句说出去会不会真的有声音。用来决定值不值得为它开线程等合成。"""
    tts = _tts()
    return bool(tts is not None and tts.produces_audio())


def _audio_announcer(cfg=None):
    """音频"AI 生成"语音提示的频次策略（单例，配置变了自动重建）。

    法律依据：《人工智能生成合成内容标识办法》要求音频也以声音提示；画面角标
    对纯音频流无效。这里只做**频次决策**，合成与拼接在 ``_DriveHub._announce_clip``。

    为什么按 ``key`` 重建而不是每个请求 new 一个：提示的"上次播报时间"是状态，
    每次重建会让每句都重新播一次（等于逐句播报，体验灾难）。

    ``cfg`` 可显式传入：``/compliance/ai-label`` 这类公开端点走的是"现读一份
    配置"（不写回 ``_state``），不能依赖 ``_state["config"]`` 已就绪。
    """
    from libs.compliance import AudioAnnouncer

    src = cfg if cfg is not None else _state.get("config")
    c = getattr(src, "compliance", None)
    enabled = bool(getattr(c, "enabled", False)) and bool(
        getattr(c, "audio_announce", False))
    text = str(getattr(c, "audio_announce_text", "") or "")
    interval = float(getattr(c, "audio_announce_interval_s", 600.0) or 0.0)
    cur = _state.get("audio_announcer")
    want = (enabled, text, interval)
    if cur is None or getattr(cur, "key", None) != want:
        cur = AudioAnnouncer(enabled=enabled, text=text, interval_s=interval)
        _state["audio_announcer"] = cur
        _state.pop("announce_cache", None)      # 文案/开关变了，缓存音频失效
    return cur


def _prompt_for(persona_id: str | None = None) -> tuple[str, str]:
    """按指定人格解析参考音 (prompt_wav, prompt_text)。

    现场选人：persona_id 显式给了就用谁的音色；None 回退当前激活人格（缺省兜底）。
    约定每人在 ``data/voices/xb3/<persona_id>/prompt.wav`` 放参考音，可选地在
    ``prompt.txt`` 放配套逐字转录。

    转录非空 → CosyVoice 走零样本（最好）；只有 wav → 走跨语种克隆
    （只借音色、不需要逐字稿）。后者是为**外语原声且无逐字稿**的人格准备的
    ——例如剑魔的英文台词素材，硬塞空转录走零样本会整体幻觉（见 tts.py）。

    回退链（保证单人格/缺素材时行为不变）：
      该人格 prompt.wav 在 → 用该人格音色（有 prompt.txt 就带转录）；
      否则 → 全局 ``config.dialogue.tts_prompt_wav`` / ``tts_prompt_text``（旧行为）。
    """
    d = _state["config"].dialogue
    fallback = (d.tts_prompt_wav, getattr(d, "tts_prompt_text", ""))
    try:
        pid, _ = _scope_for(persona_id)
    except Exception:                                   # noqa: BLE001
        return fallback
    from libs import personas as _ps
    if pid == _ps.DEFAULT_ACTIVE:
        return fallback
    vdir = _XB3_VOICES_DIR / pid
    wav = vdir / "prompt.wav"
    txt = vdir / "prompt.txt"
    if wav.is_file():
        transcript = ""
        if txt.is_file():
            transcript = txt.read_text(encoding="utf-8").strip()
        return str(wav), transcript
    return fallback


def _prompt_for_active() -> tuple[str, str]:
    """当前激活人格的参考音（_prompt_for 的缺省形式，向后兼容）。"""
    return _prompt_for(None)


def _sync_tts_prompt(tts, persona_id: str | None = None) -> None:
    """合成前把引擎参考音切到指定人格（热切换，不重载模型权重）。

    现场选人：persona_id 显式给了就切它的音色；None 回退当前激活人格（缺省兜底）。
    只在引擎支持 set_prompt（CosyVoiceTTS）且参考音变了时才切——避免每句重设。
    """
    # 共享语音适配器按人格选择稳定模型版本；这发生在 legacy set_voice 之前。
    set_persona = getattr(tts, "set_persona", None)
    if callable(set_persona):
        set_persona(persona_id or _active_persona_id())

    # Edge 这类单音色引擎没有 set_prompt，但必须按人格换「源音色」：
    # 源音色性别与人格不一致 = 跨性别变声（禁止），所以未登记也回落到默认音色。
    set_voice = getattr(tts, "set_voice", None)
    if callable(set_voice):
        d = _state.get("config").dialogue if _state.get("config") else None
        pid = persona_id or _active_persona_id()
        # 兜底顺序：人格登记的音色 → 引擎自己的默认音色 → dialogue.tts_voice。
        # 中间那档是给零素材引擎（Kokoro）留的：它的音色 id 与 Edge 完全两套，
        # 拿 zh-CN-XiaoyiNeural 去喂它只会被拒（KokoroTTS.set_voice 有兜底+警告，
        # 但能在这一层就选对，就不该让它走到"警告"）。
        voice = (dict(getattr(d, "tts_persona_voice", {}) or {}).get(pid)
                 or getattr(tts, "configured_voice", None)
                 or getattr(d, "tts_voice", ""))
        if voice and voice != getattr(tts, "voice", None):
            log.info("TTS 源音色切换 → %s（%s）", voice, pid)
            set_voice(voice)

    set_prompt = getattr(tts, "set_prompt", None)
    if not callable(set_prompt):
        return
    wav, text = _prompt_for(persona_id)
    if (getattr(tts, "prompt_wav", None) != wav
            or (getattr(tts, "prompt_text", "") or "") != text):
        log.info("TTS 参考音切换 → %s（%s）", wav,
                 "零样本" if text else "跨语种·无转录")
        set_prompt(wav, text)


def _pcm_to_wav_b64(pcm: np.ndarray, sample_rate: int) -> str:
    """float32 PCM → 16bit WAV → base64。浏览器 decodeAudioData 认 wav。"""
    import io
    import wave

    x = np.clip(np.asarray(pcm, dtype=np.float32), -1.0, 1.0)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes((x * 32767.0).astype("<i2").tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------- 音频下发
# 驱动 WS 的客户端集合。/chat 是 HTTP，它说出来的话得自己找路送到前端——
# 没有这个集合，声音合成出来了也没人听得到。
_DRIVE_CLIENTS: set = set()


async def _broadcast(obj: dict) -> None:
    msg = json.dumps(obj)
    dead = []
    for ws in list(_DRIVE_CLIENTS):
        try:
            await ws.send_text(msg)
        except Exception:                                     # noqa: BLE001
            dead.append(ws)
    for ws in dead:
        _DRIVE_CLIENTS.discard(ws)


# /chat 是同步端点（在线程池里跑，LLM 那几秒不能卡住 50Hz 的 WS 推帧），
# 它没法直接 await 广播——所以把待下发的音频丢进这个队列，
# 由 WS 循环顺手取走。多个 WS 客户端时谁先取到谁负责广播，
# 其余的作为收件人，条数不会翻倍。
_TTS_OUTBOX: "Queue[dict]" = Queue(maxsize=8)


def _queue_tts_audio(wav_b64: str, duration_ms: int, expr: str,
                     utterance_id: str | None = None,
                     *, media_id: str = "",
                     source_asset_ids: list[str] | None = None) -> None:
    # utterance_id 把「一次对话回复」的文字 / 音频 / 情绪 / 口型绑成同一句：
    # /room/say 生成它并同步返回给前端，say 帧再带回来，前端据此对齐字幕与打断。
    payload = {"type": "say", "audio_b64": wav_b64, "mime": "audio/wav",
               "duration_ms": int(duration_ms), "expr": expr,
               "utterance_id": utterance_id,
               "sample_rate": DEFAULT_SAMPLE_RATE}
    if media_id:
        payload["media_id"] = media_id
        payload["request_id"] = media_id
    if source_asset_ids:
        payload["source_asset_ids"] = list(source_asset_ids)
    if _TTS_OUTBOX.full():                   # 没人接就丢最旧的，别无限堆
        try:
            _TTS_OUTBOX.get_nowait()
        except Exception:                    # noqa: BLE001, S110
            pass
    _TTS_OUTBOX.put(payload)


def _clear_tts_outbox() -> int:
    """清空待播队列（打断用）。返回丢掉了几条。

    队列里的音频是"还没播"的，打断时必须一起丢——否则用户点了停，
    下一帧 WS 循环还是会把那句旧话播出来。
    """
    n = 0
    while True:
        try:
            _TTS_OUTBOX.get_nowait()
            n += 1
        except Exception:                    # noqa: BLE001
            return n


def _speak_async(text: str, persona_id: str | None,
                 utterance_id: str | None = None) -> None:
    """后台合成并排队广播：/chat 先回文本，声音随后到。

    以前在 _chat_impl 里同步调 hub.speak()，回复延迟 = LLM 时间 + TTS 时间
    （CosyVoice 每句 1~3 秒）：文字已经出现在界面上了，调用方却还在等声音。
    现在把"说"挪到后台线程——文字先回，音频稍后由 /ws/drive 循环取走广播。
    """
    if not text or not text.strip():
        return

    def run() -> None:
        try:
            hub = _drive_hub()
            hub.speak(text, persona_id=persona_id)
            audio = hub._last_tts                             # noqa: SLF001
            if audio:
                _queue_tts_audio(audio[0], audio[1], hub._expr,  # noqa: SLF001
                                 utterance_id=utterance_id)
        except Exception as e:                                # noqa: BLE001
            log.warning("后台合成失败（本条回复没有声音）: %s", e)

    threading.Thread(target=run, name="chat-tts", daemon=True).start()


def _decode_pcm(b64: str, sample_rate: int) -> np.ndarray:
    """把 base64 的 float32 小端裸字节还原成 PCM。"""
    if int(sample_rate) != DEFAULT_SAMPLE_RATE:
        raise ValueError(f"只支持 {DEFAULT_SAMPLE_RATE} Hz（收到 {sample_rate}）")
    raw = base64.b64decode(b64, validate=True)
    if len(raw) % 4 != 0:
        raise ValueError("字节数不是 4 的倍数，不是 float32 裸数据")
    return np.frombuffer(raw, dtype="<f4").astype(np.float32)


# ---------------------------------------------------------------- Pydantic models
class ChatRequest(BaseModel):
    user_input: str
    session_id: str | None = None
    goal: str | None = None
    persona_id: str | None = None   # 现场选人：指定用哪份人格对话；None=全局激活（缺省兜底）


class ChatResponse(BaseModel):
    reply: str
    status: str
    tool_outputs: list[dict[str, Any]] = field(default_factory=list)
    elapsed_ms: float
    trace_id: str
    memory_snippet: str = ""     # 记忆检索片段（如果触发了）


class CortexRunRequest(BaseModel):
    goal: str
    trace_id: str | None = None


class RoomAdminRequest(BaseModel):
    """房管操作：设身份（关注/粉丝牌/大航海）/ 拉黑词 / 慢速模式。"""
    action: str                                  # set_status / ban_word / set_slow
    user_id: str | None = None
    nickname: str | None = None                  # set_status 时按昵称找人（可选）
    followed: bool | None = None
    medal_level: int | None = None
    guard: int | None = None
    word: str | None = None                      # ban_word 用
    slow_s: int | None = None                    # set_slow 用：每用户最小发言间隔（秒），0=关闭


class TtsSpeakRequest(BaseModel):
    """语音试听台：合成一句文本，返回 wav（base64）。可选同时让数字人开口。"""
    text: str
    expr: str | None = None                      # 显式情绪（8 标签之一），None=自动
    intensity: float | None = None               # 情绪强度 0~1，None=按置信度
    broadcast: bool = False                      # True=顺手广播到 /ws/drive（数字人开口）
    persona_id: str | None = None                # 现场选人：用哪份人格音色；None=全局激活兜底


class DriveEmotionRequest(BaseModel):
    """情绪驾驶舱：让数字人带指定情绪说一句话，广播到 /ws/drive。"""
    text: str
    expr: str                                    # 必填：8 情绪标签之一
    intensity: float = 0.85


class RoomAnnounceRequest(BaseModel):
    """直播公告栏：设置/清空公告。"""
    text: str                                    # 空串 = 清空公告


class RoomVoteStartRequest(BaseModel):
    """发起投票（房管/主播）：问题 + 2~6 选项 + 时长。"""
    question: str
    options: list[str]
    duration_s: int = 60


class RoomSayRequest(BaseModel):
    """观众直接和主播说话：文本进，主播语音回。"""
    text: str
    session_id: str | None = None                # 同一段会话共享上下文；None = 按账号默认


class AscendUnmarkRequest(BaseModel):
    """取消飞升（下台）。

    只给 persona_id：语义上"把一个角色从可上台池里撤下"不需要别的参数。
    要删角色本身是 DELETE /persona/{id}，那是另一件事。

    ``cascade``：是否连带撤掉它的「对外身份」——解绑音色模型、移出所属团队。
    默认开：飞升是"够格上台"，下台就该跟着撤掉这些对外挂靠，否则会出现
    "不在池里却还挂着音色/团队成员"的矛盾状态。传 false 只摘标记。
    """
    persona_id: str
    cascade: bool = True


class ProposalCreateBody(BaseModel):
    """发起一笔代码提案（异步生成）。

    定义在 main.py 而不是 routers/proposal.py：router 里写 ``class X(api.BaseModel)``
    会在**模块导入时**求值 api.BaseModel，此时 main 还没加载完，
    _app_ctx 直接抛 RuntimeError（实测 test 收集阶段就炸）。约定：模型归 main。
    """
    persona_id: str
    task: str
    files: list[str]
    tests: list[str] | None = None
    patch: bool = True                           # 默认定点替换，大文件全文重写会被截断


class RoomAutoRuleRequest(BaseModel):
    """自动欢迎 + 关键词规则管理。"""
    action: str | None = None                    # add / del / None(只改开关)
    keyword: str | None = None
    reply: str | None = None
    welcome_enabled: bool | None = None


class PersonaUpdateRequest(BaseModel):
    """人格补全向导：整体写回 persona.yaml。

    只接受可编辑的六段；安全不变量（never_claim_human / public.must_disclose_ai）
    由校验器强制——前端改不掉，改了会被 400 拦下并一次列全问题。
    """
    identity: dict[str, Any]                     # name / self_description / origin
    voice: dict[str, Any]                        # base_tone / sentence_length / verbal_tics / forbidden_phrases
    values: list[str]                            # 价值观排序
    boundaries: dict[str, Any]                   # refuse_when_asked_if_ai / sensitive_topics
    profile_private: dict[str, Any] | None = None   # 可选：openness 等
    profile_public: dict[str, Any] | None = None
    persona_id: str | None = None                # 多人格地基：写入哪份档案（缺省=当前激活）
    appearance: dict[str, str] | None = None     # 可选：2D 形象基色 {skin,hair,eye,cloth}


class MemoryFactRequest(BaseModel):
    """喂一条核心事实（人格补全向导「核心记忆」块）。"""
    subject: str                                 # 主体（我 / 名字 / 某人）
    predicate: str                               # 谓语（喜欢 / 怕 / 是 / 生日是）
    obj: str                                     # 宾语
    confidence: float = 0.9                      # 本人亲述给高置信
    shareable: bool = False                      # 默认私密（public 不读）
    persona_id: str | None = None                # 多人格地基：归属人格（缺省=_default）
    team_id: str | None = None                   # 团队地基：团队共享圈（缺省=_default）


class SelfNarrativeRequest(BaseModel):
    """一段连贯的「我是谁」自我叙事（L3）。persona_id 分档：缺省=_default。"""
    text: str
    persona_id: str | None = None


class AscendQuizRequest(BaseModel):
    """飞升问卷：几段自由回答，分析出人格倾向与交流习惯。"""
    answers: list[str]                            # 每题一段自由文本（可空，跳过）


class AscendApplyRequest(BaseModel):
    """飞升「一键应用」：把向导收集的素材统一落盘。

    全部可选——给哪段应用哪段。安全不变量（never_claim_human /
    public.must_disclose_ai）依旧由 persona 校验强制，这里碰不到。
    """
    persona: dict[str, Any] | None = None         # 同 PersonaUpdateRequest 的六段（可选）
    facts: list[dict[str, Any]] = []              # [{subject,predicate,obj,shareable?}]
    narrative: str | None = None                  # 自我叙事
    mark_ascended: bool = True                    # 完成后写一条「已飞升」里程碑记忆
    persona_id: str | None = None                 # 多人格地基：塑造哪份档案（缺省=当前激活）
    team_id: str | None = None                    # 团队地基：里程碑/事实挂团队（缺省=_default）


class EvolutionMaterialRequest(BaseModel):
    """Ingest one persona source document through the tenant NexusFlow KB."""
    title: str
    text: str
    persona_id: str
    team_id: str | None = None
    categories: list[str] = []
    kb_id: str | None = None
    profile: str = "private"
    shareable: bool = False
    wait_seconds: float = 0.0


class EvolutionExtractRequest(BaseModel):
    persona_id: str
    team_id: str | None = None
    profile: str = "private"
    shareable: bool = False
    top_k: int = 8
    wait_seconds: float = 0.0


class EvolutionDraftRequest(BaseModel):
    persona_id: str
    evidence_id: str
    team_id: str | None = None
    profile: str = "private"
    shareable: bool = False
    instruction: str = ""


class EvolutionPublishRequest(BaseModel):
    persona_id: str
    team_id: str | None = None
    profile: str = "private"
    shareable: bool = False
    note: str = ""


class EvolutionReflectionRequest(BaseModel):
    persona_id: str
    signal: str
    instruction: str = ""
    version_id: str | None = None
    team_id: str | None = None
    profile: str = "private"
    shareable: bool = False
    top_k: int = 6


class EvolutionRollbackRequest(EvolutionPublishRequest):
    pass


# ---------------------------------------------------------------- 生命周期
@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-5s %(name)s | %(message)s")
    _load_state()
    # 预热 PG 可用性探测：PG 离线时首次探测要等连接超时，放在启动阶段完成，
    # 避免第一个列表请求承担秒级等待。探测结果同时决定后面要不要做 PG 迁移。
    pg_ok = False
    try:
        from libs import personas as _ps_warm
        pg_ok = _ps_warm._pg_available()      # noqa: SLF001
    except Exception as _e:                                # noqa: BLE001
        log.warning("PG 探测预热跳过: %s", _e)
    # 启动即初始化账号库：_bootstrap_admin 只在建库那一刻生成管理员初始口令，
    # 若等到首个账号库请求才触发，本机 whoami 走 local 早返回就永远拿不到口令。
    _accounts()
    # 老库补 voice_model.persona_id（幂等）。PG 离线时连这条连接也要等超时，
    # 所以直接用上一步的探测结果跳过——迁移留到 PG 恢复后下次启动再跑。
    if pg_ok:
        try:
            voice_model_pg.ensure_schema()
        except Exception as _e:                            # noqa: BLE001
            log.warning("voice_model schema 迁移跳过: %s", _e)
    _state["loop"] = asyncio.get_running_loop()   # 心跳线程→WS 广播的桥要用
    heartbeat_start_if_enabled()          # 自主心跳：enabled=true 才启动
    background_heartbeats_start()         # 后台心跳人格（缺省空列表=无操作）
    _tts_warmup_async()                   # TTS 后台预热：首句不用再等模型加载
    log.info("api server ready, memory_path=%s", _state["memory_path"])
    yield
    heartbeat_stop()                      # 心跳线程收尾（未启动也安全）
    # 关闭 memory 连接
    if _state.get("memory_store") is not None:
        _state["memory_store"].close()


# ---------------------------------------------------------------- 应用
app = FastAPI(title="Digital Human API", version="0.1.0", lifespan=lifespan)

from libs.nexusflow import NexusFlowError  # noqa: E402

@app.exception_handler(NexusFlowError)
async def _structured_capability_error(request: Request, exc: NexusFlowError):
    return JSONResponse(status_code=exc.status, content=exc.envelope())


# ================================================================ 身份地基（v1.5）
# 单机回环 + 零鉴权 的现状不改；这里只铺「来源归属」这一层地基：
#   ① 本地发轻量 X-Session-Token（无密码、不设防——只听回环，令牌不是防线）
#   ② 所有记忆写入挂 account_id 维度（缺省 'local'，单机无感）
# 这是多用户（v2.0 账号角色 / v2.5 算力调度）的最小前置：先让数据能按来源
# 分桶，将来要隔离、要配额时不必回头改历史数据。读路径 v1.5 不动（不做隔离）。
#
# 会话令牌已落库（libs/accounts.session 表）：库里只存 sha256，明文只回给客户端。
# 这里定义的是「谁算本机」——只有本机来源才享受 local=admin 的兜底。
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
_GUEST_TTL_MS = 12 * 3600 * 1000


def _client_host(request: Request) -> str:
    """真实来源 IP。

    Go 网关转发时，Python 看到的 peer 恒为回环，真实来源只能靠 X-Forwarded-For。
    只取最后一跳（网关追加的那段），客户端自带的前缀不作数——否则可伪造回环。
    """
    peer = request.client.host if request.client else ""
    xff = (request.headers.get("X-Forwarded-For") or "").strip()
    if xff and peer in _LOCAL_HOSTS:
        return xff.split(",")[-1].strip()
    return peer


def _is_local(request: Request) -> bool:
    return _client_host(request) in _LOCAL_HOSTS


def _accounts() -> AccountStore:
    """懒加载账号注册表（仿 _mem）。独立 accounts.db，与记忆库分离。

    ``_state["accounts_path"]`` 缺省 None → 用默认库；测试注入 ":memory:" 隔离。
    首次创建默认库时顺带引导管理员口令（见 _bootstrap_admin）。
    """
    if _state.get("account_store") is None:
        path = _state.get("accounts_path")
        store = AccountStore(path if path else _ACCOUNTS_DEFAULT_DB)
        _bootstrap_admin(store)
        _state["account_store"] = store
    return _state["account_store"]


def _bootstrap_admin(store: AccountStore) -> None:
    """首次启动引导管理员，保证「有口令的管理员」至少存在一个。

    - ``LDT_ADMIN_PASSWORD`` 非空 → 用它建 admin（测试/CI 可复现）
    - 否则只对默认库生成随机口令并打日志；内存库/临时库不动，免得污染测试
    """
    pwd = os.environ.get("LDT_ADMIN_PASSWORD", "").strip()
    if not pwd:
        if store.path != str(_ACCOUNTS_DEFAULT_DB):
            return
        if store.has_admin_with_password():
            return
        pwd = secrets.token_urlsafe(9)
        log.warning("首次启动：已创建管理员 admin，初始口令 %s"
                    "（仅本次日志可见，请用 /auth/password 修改）", pwd)
    store.ensure_admin(pwd)


def _current_account(request: Request) -> str:
    """从 X-Session-Token 解析来源账户。

    四种情况都返回稳定 account_id，绝不抛错：
      - 没令牌 + 回环来源   → 'local'（本机 owner，零适配成本）
      - 没令牌 + 非回环     → 'unknown'（局域网匿名访客，只读）
      - 有效令牌            → 令牌对应的 account_id
      - 失效/伪造令牌       → 'unknown'（不归入 local，避免脏数据污染本机账户）
    """
    token = request.headers.get("X-Session-Token", "").strip()
    if not token:
        return LOCAL_ACCOUNT if _is_local(request) else "unknown"
    return _accounts().resolve_session(token) or "unknown"


def _current_identity(request: Request) -> tuple[str, str]:
    """解析当前请求的 (account_id, role)。v2.0 核心：身份 = 账户 + 角色。

    绝不抛错，四种情况各有稳定落点（单机无感的延续）：
      - 没令牌 + 回环来源   → ('local', 'admin')：本机就是 owner
      - 没令牌 + 非回环     → ('unknown', 'guest')：局域网匿名访客，只读
      - 有效令牌            → (account_id, 该账号在库里的 role)
      - 失效/伪造令牌       → ('unknown', 'guest')：最低权限，只读体验
    """
    account = _current_account(request)
    if account == LOCAL_ACCOUNT:
        return (LOCAL_ACCOUNT, ROLE_ADMIN)
    if account == "unknown":
        return ("unknown", ROLE_GUEST)
    return (account, _accounts().get_role(account))


def require_role(request: Request, min_role: str) -> tuple[str, str]:
    """角色门槛依赖：当前身份达不到 min_role 就 403（如实说哪个角色才行）。

    返回 (account_id, role) 供端点使用。按权限矩阵（architecture-and-roadmap-v2 §4.1）：
    算力类端点要 user+、系统类要 admin；guest 只读体验。
    """
    account, role = _current_identity(request)
    if not role_at_least(role, min_role):
        raise HTTPException(
            status_code=403,
            detail=f"需要 {min_role} 权限（当前 {account} 是 {role}）。"
                   f"让管理员用 /auth/set_role 提权，或换有权限的令牌")
    return (account, role)




# ---- CORS ----
# 桌面端 Electron 壳的 file:// 协议 + 本地 http://localhost:5173 都允许
# 注意 allow_origins=["*"] 与 allow_credentials=True 同时开是浏览器规范明令
# 禁止的组合（ credentialed 请求不接受通配来源 ），这里按"本地开发"显式列白名单，
# 不靠通配符。接口本身也只听回环（见 CLI 的 host 校验）。
#
# 为什么要列这么多口：三个 demo 页面（vrm.html / vtuber2d.html / index.html）
# 都可能被任意一个本地静态服务器托管（python -m http.server 起在哪个端口是不定的），
# 而它们都要跨域 fetch /health 和 /chat。少列一个端口，症状就是
# "页面明明开着，却显示后端未连接"——极难定位。
# 这里只列回环地址，不对公网开放。
_LOCAL_ORIGINS = [
    "http://127.0.0.1", "http://localhost",
    "http://[::1]",
    "file://",
]
_LOCAL_PORTS = (5173, 5174, 8000, 8080, 8081, 8766, 8888, 8899, 9000, 3000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_LOCAL_ORIGINS + [
        "%s:%d" % (o, p) for o in ("http://127.0.0.1", "http://localhost")
        for p in _LOCAL_PORTS
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)






# ---------------------------------------------------------------- 会话短期历史
# 为什么要它：LLMReasoner 会把 ctx.messages 拼在 system prompt 之后，但 /chat
# 之前从不填（history_turns 只在独立的 services/dialogue 里被消费）。症状是
# 「刚说完名字，下一句就问'你叫什么'」——2026-11-21 实测。
#
# 存内存不落库：这是**短期**上下文，重启即忘可以接受；长期的事实归记忆库
# （memory.write_episode 异步抽取），两者职责不同，别混。
# 键 = (账户, 人格, 会话)：换人格不能串味，多账号也不能互相看到对方的话。
_CHAT_HISTORY: "dict[tuple[str, str, str], deque]" = {}
_CHAT_HISTORY_LOCK = threading.Lock()
_CHAT_HISTORY_MAX_SESSIONS = 200      # 防长跑进程无限长；超了淘汰最久未用的


def _chat_history_key(account: str, persona_id: str | None,
                      session_id: str | None) -> tuple[str, str, str]:
    """会话键。缺 session_id 时用 ``chat:default``——直播聊天室本来就没有会话概念，
    连续对话才是期望行为（按账户+人格隔离已足够防串味）。"""
    return (account or "local", persona_id or "_active", session_id or "chat:default")


def _chat_history_get(key: tuple[str, str, str], turns: int) -> list[dict[str, str]]:
    with _CHAT_HISTORY_LOCK:
        buf = _CHAT_HISTORY.get(key)
        if not buf:
            return []
        return [dict(m) for m in list(buf)[-max(1, turns) * 2:]]


def _chat_history_append(key: tuple[str, str, str], user_text: str, reply: str,
                         turns: int) -> None:
    with _CHAT_HISTORY_LOCK:
        buf = _CHAT_HISTORY.get(key)
        if buf is None:
            buf = deque(maxlen=max(1, turns) * 2)
            _CHAT_HISTORY[key] = buf
            while len(_CHAT_HISTORY) > _CHAT_HISTORY_MAX_SESSIONS:
                _CHAT_HISTORY.pop(next(iter(_CHAT_HISTORY)))
        buf.append({"role": "user", "content": str(user_text)})
        buf.append({"role": "assistant", "content": str(reply)})


def _chat_history_clear(key: tuple[str, str, str] | None = None) -> None:
    """清某个会话（None = 全清）。/chat/reset 与测试用。"""
    with _CHAT_HISTORY_LOCK:
        if key is None:
            _CHAT_HISTORY.clear()
        else:
            _CHAT_HISTORY.pop(key, None)


def _chat_impl(req: ChatRequest, account: str, role: str,
               utterance_id: str | None = None) -> ChatResponse:
    """chat 的身份无关内核：HTTP 端点经 require_role 后进；WS 端点以 local/admin 进。

    拆这层是因为 RBAC 改造后 chat() 需要 Request 对象做角色校验，
    而 WS 通道没有 HTTP Request——WS 按本机可信身份（local/admin）处理，
    与「控制面绑 127.0.0.1、本地无密码」的安全模型一致。
    """
    _load_state()
    if not req.user_input.strip():
        raise HTTPException(status_code=400, detail="user_input 不能为空")
    # 每日归档兜底：每进程只查一次（首次聊天时），due 才真执行（幂等廉价）
    if not _state.get("_archive_checked"):
        _state["_archive_checked"] = True
        _archive_due_check()

    trace_id = req.session_id or hashlib.sha256(
        f"{time.time_ns()}:{req.user_input}".encode()).hexdigest()[:16]

    # 本轮「谁在说话」= Cortex 的人格检索范围，口径与 /memory/recall 一致：
    # 显式 persona 用它所属团队；缺省走激活人格。不传就会全库检索——实测会把
    # Judy 的自我叙事、Noah 的武器事实塞进 Alpha 的上下文，答话直接换了口吻。
    _pid_for_state = req.persona_id
    _tid_for_state = None
    if _pid_for_state:
        try:
            from libs import personas as _ps
            _tid_for_state = _ps.team_of(_pid_for_state)
        except Exception:                              # noqa: BLE001
            _tid_for_state = None
    else:
        try:
            _pid_for_state, _tid_for_state = _active_scope()
        except Exception:                              # noqa: BLE001
            _pid_for_state, _tid_for_state = None, None
    if _pid_for_state:
        try:
            from libs import autonomy as _au
            _au.record_interaction(_pid_for_state, req.user_input)
        except Exception as e:                         # noqa: BLE001
            log.debug("内在状态记账失败（不阻塞对话）: %s", e)

    # 短期历史：按 (账户, 人格, 会话) 取最近 N 轮，拼进 Cortex 的 ctx.messages。
    # 取不到 config 时按 6 轮兜底（与 DialogueConfig.history_turns 默认一致）。
    _d = _state.get("config").dialogue if _state.get("config") else None
    _turns = int(getattr(_d, "history_turns", 6) or 6)
    _hkey = _chat_history_key(account, _pid_for_state, req.session_id)
    _history = _chat_history_get(_hkey, _turns)

    t0 = time.perf_counter()
    from libs.nexusflow import request_scope
    with request_scope(
        account_id=account,
        persona_id=_pid_for_state,
        team_id=_tid_for_state,
        profile=_d.profile if _d is not None else "private",
        trace_id=trace_id,
    ):
        result = _state["cortex"].run(
            req.user_input,
            goal=req.goal or req.user_input,
            trace_id=trace_id,
            persona_id=_pid_for_state,
            team_id=_tid_for_state,
            history=_history,
        )
    elapsed = (time.perf_counter() - t0) * 1000.0

    # 把 memory.recall 的输出单独拎出来给前端（UI 可以选不显示）
    mem_snippet = ""
    for o in result.tool_outputs:
        if o["tool"] == "memory.recall" and o["status"] == "ok":
            mem_snippet = str(o["output"])
            break

    # 红线过闸（批 3）：回复对外可见前过政治/色情/暴力三类检测，命中即拦+留痕
    with request_scope(
        account_id=account,
        persona_id=_pid_for_state,
        team_id=_tid_for_state,
        profile=_d.profile if _d is not None else "private",
        trace_id=trace_id,
    ):
        reply_text, hit = _gate_output(result.response_text)
    hit_reason = None if hit.ok else hit.category

    # 回写短期历史。两条**不写**：
    #   · 兜底回复（「（无 LLM）我听到你说…」）——写进去下一轮模型会把自己的
    #     占位话术当上一句话读，越聊越歪；
    #   · 被红线替换的话术——那不是它「说的」。
    if hit.ok and not reply_text.startswith(("（无 LLM）", "（Heuristic）")):
        _chat_history_append(_hkey, req.user_input, reply_text, _turns)

    # 顺手让数字人"说"这句回复——但**不在这里等合成**：文字先回，
    # 音频由后台线程合成后排队，/ws/drive 循环取走广播。
    # 同步等的话，回复延迟 = LLM 时间 + TTS 时间，界面看着像卡住了。
    _speak_async(reply_text, req.persona_id, utterance_id=utterance_id)

    return ChatResponse(
        reply=reply_text,
        status=result.status.value,
        tool_outputs=result.tool_outputs,
        elapsed_ms=round(elapsed, 1),
        trace_id=trace_id,
        memory_snippet=mem_snippet,
    )


def _audit_memory(
    mem: Any,
    action: str,
    reason: str,
    actor: str,
    ts: int | None = None,
) -> None:
    """Write a local audit row for either local or NexusFlow memory adapters."""
    event = getattr(mem, "audit_event", None)
    if callable(event):
        event(action, reason, actor, ts=ts)
        return
    ts = int(ts or time.time() * 1000)
    with mem._lock:                                      # noqa: SLF001
        mem._db.execute(                                 # noqa: SLF001
            "INSERT INTO memory_audit(ts, action, table_name, row_id, reason, actor)"
            " VALUES (?,?,?,?,?,?)",
            (ts, action, None, None, reason, actor),
        )
        mem._db.commit()                                 # noqa: SLF001


def _gate_output(text: str, actor: str = "unknown") -> tuple[str, Any]:
    """红线过闸包装：留痕走记忆审计链（redline.category+命中词进 audit）。

    批 4 接线：云端分类路（llm_classify 的 classify_fn）在此装上——
    关键词路（同步零依赖）先跑，放行但语义可疑的走云端 LLM 二次裁决；
    无云端配置时分类路 no-op 恒放行（fail-open 只对 LLM 路，关键词路 fail-close）。
    """
    from libs import redline as _rl
    mem = _mem()

    def _audit(category: str, word: str) -> None:
        _audit_memory(mem, "redline", f"{category}:{word}", actor)

    text, hit = _rl.gate_output(text, actor=actor, audit_fn=_audit)
    if hit.ok:
        # 关键词路放行 → 云端 LLM 语义分类二次裁决（批 4 装路；异常内部 fail-open）
        from libs import sandbox as _sb
        cfg = _state.get("config")
        chat = (
            _state["nexusflow_client"].chat_backend()
            if cfg is not None and cfg.nexusflow.enabled
            else _sb.build_cloud_chat(cfg)
        )
        if chat is not None:
            # llm_classify 返回 RedlineHit（放行=ALLOW）；被拦时输出替换为话术
            # （与 gate_output 关键词路同语义）。修复：此前按二元组解包会
            # TypeError——classify_fn=None 时走不到这行才一直没炸。
            lhit = _rl.llm_classify(
                text,
                _sb.make_cloud_classify_fn(chat),
                fail_closed=bool(cfg and cfg.nexusflow.enabled),
            )
            if lhit.blocked:
                text = lhit.message
                hit = lhit
                # LLM 路命中同样留痕（word 记来源，与关键词路可区分）
                try:
                    _audit_memory(
                        mem, "redline", f"{hit.category}:llm", actor
                    )
                except Exception:                          # noqa: BLE001
                    pass
                _rl.kill_switch().record_hit(hit.category)
    return text, hit


def _autonomous_write_allowed(actor: str) -> bool:
    """急停闸（批 3）：自主写记忆前查急停状态；触发中拒绝并留痕。

    「人工对话」（/chat 用户主动说话）不受急停限制——急停停的是
    **人格自主行动**（后台写入/主动消息/自我反思），用户找她聊天照常。
    """
    from libs import redline as _rl
    ks = _rl.kill_switch()
    if not ks.tripped:
        return True
    try:
        mem = _mem()
        _audit_memory(mem, "write_denied", "kill_switch_tripped", actor)
    except Exception:                                      # noqa: BLE001
        pass
    return False




# ---------------------------------------------------------------- /memory/recall




def _room_ensure_loop() -> None:
    """第一个观众进房时把后台回复循环拉起来；没人了也不杀（留着低耗轮询）。"""
    room = _room()
    if room.loop_task is None or room.loop_task.done():
        room.loop_task = asyncio.create_task(_room_reply_loop())
        log.info("room reply loop started")


async def _room_reply_loop() -> None:
    """后台循环：节流挑选一条弹幕 → 喂 Cortex → 主播开口 → 全场广播。

    节拍是挑选器自己说了算（reply_interval_ms），循环只是每 0.5s 问一次
    "到点了吗"。锁串行化是为了：一次只回一条，别让两条回复的 TTS 叠着出声。
    """
    room = _room()
    while True:
        await asyncio.sleep(0.5)
        # 投票到点结算（B）：有观众时播报结果，没观众也清空（下轮重开干净）。
        due = room.votes.close_if_due()
        if due is not None:
            await _room_broadcast({"type": "vote_end", **due, "ts_ms": _now_ms()})
        if not room.viewers:                    # 没观众就静默待命
            continue
        # 收集在线观众的权重表（挑中的基础分）
        weights = {}
        fandom = room.ensure_fandom()
        for info in room.viewers.values():
            try:
                weights[info["user_id"]] = fandom.get(info["user_id"]).weight
            except KeyError:
                weights[info["user_id"]] = 1.0
        d = room.picker.pick(weights, _now_ms())
        if d is None:
            continue
        async with room._lock:                            # noqa: SLF001
            try:
                await _room_answer(d)
            except Exception as e:                        # noqa: BLE001
                log.exception("room answer failed: %s", e)


async def _room_answer(d: Danmaku) -> None:
    """翻一条弹幕的牌：预告 → Cortex 生成 → hub.speak 开口 → 广播回复。"""
    room = _room()
    user = _room_user_payload(d.user_id, d.nickname)
    await _room_broadcast({"type": "picked", "user": user, "text": d.text})

    _load_state()
    trace_id = f"room-{d.user_id}-{_now_ms():x}"
    # 上台人格：聊天室里选了谁在播，翻牌的**措辞**和**音色**就都是他的。
    # 空串 = 跟随全局激活人格（cortex/hub 内部的回退口径，不用在这里兜底）。
    on_stage = _room().persona_id or None
    # Cortex.run 走 LLM，耗时秒级——不能卡 event loop（50Hz 驱动帧会停）
    result = await asyncio.to_thread(
        _state["cortex"].run, d.text, goal=d.text, trace_id=trace_id,
        persona_id=on_stage)
    # 红线过闸（批 3）：直播公开输出，命中即拦+替换话术
    reply, hit = await asyncio.to_thread(_gate_output, result.response_text,
                                         "room_answer")
    reply = (reply or "").strip()
    if not reply:
        return

    hub = _drive_hub()
    # 同 /chat 与 /ws/drive 的规矩：TTS 合成耗时，进线程。
    # 带 persona_id 才会切到上台人格的参考音——此前没传，聊天室永远用全局音色。
    if _tts_would_speak():
        dur = await asyncio.to_thread(hub.speak, reply, persona_id=on_stage)
    else:
        dur = hub.speak(reply, persona_id=on_stage)
    audio = hub._last_tts                                     # noqa: SLF001
    if audio:
        wav_b64, dur_ms = audio
        _queue_tts_audio(wav_b64, dur_ms, hub._expr)          # noqa: SLF001

    # 被翻牌的观众亲密度大涨（B站"被主播念了"的反馈感）
    room.ensure_fandom().add_intimacy(d.user_id, GAIN_PICKED, kind="picked")
    await _room_broadcast({
        "type": "reply", "to": user, "text": reply,
        "duration_ms": int(dur), "expr": hub._expr,           # noqa: SLF001
        "trace_id": trace_id,
        # 换上台人格后气泡要显示"谁在说"，前端按飞升池把 id 翻成名字。
        "persona_id": on_stage or "",
    })


# ---------------------------------------------------------------- 克隆声音流水线
# 把"跑通声音克隆还缺什么、能自动补哪些"暴露给前端。
# 数据源是 scripts/check_assets.py 的 build_items()（资源盘点的唯一事实来源），
# 可自动化的步骤收在 _PIPELINE_STEPS 白名单里——**绝不接受前端传来的任意命令**，
# 这是本地服务，白名单是唯一的执行边界。
_SCRIPTS_DIR = ROOT / "scripts"


def _pipeline_items() -> list[dict]:
    """调 check_assets.build_items() 拿资源盘点，每项带就绪状态与缺失补救指引。"""
    sys.path.insert(0, str(_SCRIPTS_DIR))
    try:
        import check_assets  # noqa: PLC0415
        rows = []
        for it in check_assets.build_items():
            ok, detail = it.state()
            rows.append({"key": it.key, "kind": it.kind, "title": it.title,
                         "ready": ok, "detail": detail, "need_for": it.need_for,
                         "how": it.how if not ok else "", "target": it.target})
        return rows
    finally:
        if str(_SCRIPTS_DIR) in sys.path:
            sys.path.remove(str(_SCRIPTS_DIR))


# 可自动执行的步骤（key → 命令模板 + 说明）。前端只能按 key 触发，
# 命令在这里写死，{py} 占位当前解释器。cwd 统一在 ROOT（脚本的相对路径都按它算）。
def _py() -> str:
    return sys.executable


_PIPELINE_STEPS: dict[str, dict] = {
    "make_reference": {
        "title": "生成临时 TTS 参考音（EdgeTTS 晓晓占位）",
        "cmd": [_py(), "scripts/make_tts_reference.py"],
        "note": "产出 EdgeTTS 音色、非本人声音，仅供链路验证；正式用需本人录 5~10s 覆盖",
    },
    "fetch_resources": {
        "title": "下载开源权重（CosyVoice2 / whisper / hubert / rmvpe / buffalo_l）",
        "cmd": [_py(), "scripts/fetch_resources.py"],
        "note": "约 4~5GB，联网下载；已存在的会跳过",
    },
}

# 正在跑的步骤：step_key → asyncio.subprocess.Process 的日志缓冲
_PIPELINE_RUNNING: dict[str, dict] = {}


class PipelineRunRequest(BaseModel):
    step: str




# ---------------------------------------------------------------- 唱歌点歌台
# 架构约束（如实告知前端，不假装能跨进程）：
#   唱歌是多进程的——svc_cmds["singing"] 队列活在 supervisor 进程里，
#   API 是独立进程，摸不到它。所以这里做"点歌接收 + 校验 + 排队"，
#   状态如实标注 queued（已入队待接管）而非"正在唱"。
#   真要让鲸鱼娘唱出歌，需本机全链路（supervisor 起 singing 进程）接管
#   这条队列——payload 形状与 test_singing_commands 钉住的契约一致，
#   接管时不需改。
from libs.singbox import SingRequestError, make_box  # noqa: E402

_SING_BOX = make_box()




# ---------------------------------------------------------------- 语音试听台（A）
# 唯一能"听到声音"的页面：输入文本 → 合成 wav → 前端播放。
# 是调试 TTS / 参考音 / 情绪韵律的第一入口。


class RoomPersonaRequest(BaseModel):
    """直播间上台人格：谁在播。"""
    persona_id: str                              # 空串 = 清空（跟随全局激活人格）


# ---------------------------------------------------------------- 人格补全向导（persona）
# 目标：把「内在信息」补全成完整人格（对标赛博朋克的Beta·数字人——不是模仿，
# 是「我知道自己是什么」的存在自觉 + 完整记忆延续）。
#
# 写回策略（安全底座）：
#   1. 只更新六段可编辑内容，安全不变量字段（never_claim_human /
#      public.must_disclose_ai / memory_policy.never_remember）**从原文件原样保留**，
#      前端根本碰不到——改坏了 git revert 即可（persona.yaml 被 git 跟踪）。
#   2. 写回后立刻过 libs/persona 校验器，不合法则**不写盘**、400 一次列全问题。
#   3. persona 只在这里写，别处一律只读——与「人格外置成文件、可 diff 可回滚」对齐。
def _persona_path(persona_id: str | None = None) -> Path:
    """解析人格文件路径。

    多人格地基（丙）：传 ``persona_id`` 则指向该档案；None 则用当前激活人格
    （``data/personas/_active.txt``）；激活指针缺失/档案不存在时回退旧单份
    ``DEFAULT_PATH``——单机无感。id 非法抛 PersonaIdError（服务层转 400）。
    """
    from libs import personas as _ps
    if persona_id is not None:
        return _ps.persona_yaml_path(persona_id)
    return _ps.active_persona_path()


def _active_persona_id() -> str:
    """当前激活人格 id（供缺省参数用）。"""
    from libs import personas as _ps
    try:
        return _ps.read_active()
    except Exception:      # noqa: BLE001
        return "_default"


def _persona_to_raw(p: Any) -> dict[str, Any]:
    """Persona 对象 → 六段原文 dict（与 persona.yaml 结构一致）。

    PG 是人格事实源，但不少档案只有 PG 一份、没有 YAML 文件；读原文时
    直接由对象还原，前端拿到的结构和读 YAML 完全一致。
    """
    prof = {}
    for name, spec in (p.profiles or {}).items():
        prof[name] = {
            "openness": spec.openness,
            "self_disclosure": spec.self_disclosure,
            "may_ask_personal": spec.may_ask_personal,
            "allow_topics": list(spec.allow_topics),
            "deny_topics": list(spec.deny_topics),
            "must_disclose_ai": spec.must_disclose_ai,
        }
    return {
        "identity": {
            "name": p.identity.name,
            "self_description": p.identity.self_description,
            "origin": p.identity.origin,
        },
        "voice": {
            "base_tone": p.voice.base_tone,
            "sentence_length": p.voice.sentence_length,
            "verbal_tics": list(p.voice.verbal_tics),
            "forbidden_phrases": list(p.voice.forbidden_phrases),
            "examples": list(p.voice.examples),
        },
        "values": list(p.values),
        "boundaries": {
            "never_claim_human": p.boundaries.never_claim_human,
            "refuse_when_asked_if_ai": p.boundaries.refuse_when_asked_if_ai,
            "sensitive_topics": list(p.boundaries.sensitive_topics),
        },
        "memory_policy": {
            "remember": list(p.memory_policy.remember),
            "never_remember": list(p.memory_policy.never_remember),
            "retention_days": dict(p.memory_policy.retention_days),
        },
        "profiles": prof,
        "appearance": p.appearance.as_dict(),
    }


def _read_persona_raw(persona_id: str | None = None) -> dict:
    """读人格六段原文：PG 优先，没有再读 YAML 文件（都没有 → 404）。"""
    try:
        from libs.persona import load_persona_by_id
        return _persona_to_raw(load_persona_by_id(persona_id or _active_persona_id()))
    except Exception:      # noqa: BLE001
        # PG 不可用 / 该人格只在 YAML 里 —— 走原来的文件路径
        return _read_persona_yaml(persona_id)


def _read_persona_yaml(persona_id: str | None = None) -> dict:
    import yaml as _yaml
    from libs.personas import PersonaIdError
    try:
        p = _persona_path(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"persona.yaml 不存在: {p}")
    try:
        return _yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as e:                                    # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"persona.yaml 读取失败: {e}")


def _active_scope() -> tuple[str, str]:
    """当前激活人格的三路检索范围 (persona_id, team_id)。

    返回激活人格 id + 它所属团队 id。无激活人格（单机回退旧单份）时两者皆为
    ``_default``——recall 接到 ``_default`` 会匹配归属 ``_default`` 的记忆，
    单机无感。这是「主导意识该看到什么」的默认口径：私密(本人) ∪ 团队共享 ∪ 全局。
    """
    from libs import personas as _ps
    active = _ps.read_active()
    team = _ps.team_of(active) if active != _ps.DEFAULT_ACTIVE else _ps.DEFAULT_TEAM
    return active, team


def _scope_for(persona_id: str | None = None) -> tuple[str, str]:
    """指定人格的三路检索范围 (persona_id, team_id)。

    现场选人：persona_id 显式给了就按它算；None 回退当前激活人格（_active_scope，
    缺省兜底，保留单一可 mock 入口）。
    """
    if not persona_id:
        return _active_scope()
    from libs import personas as _ps
    if persona_id == _ps.DEFAULT_ACTIVE:
        return _ps.DEFAULT_ACTIVE, _ps.DEFAULT_TEAM
    return persona_id, _ps.team_of(persona_id)




def _apply_persona(identity: dict, voice: dict, values: list,
                   boundaries: dict, profile_private: dict | None = None,
                   profile_public: dict | None = None,
                   persona_id: str | None = None,
                   appearance: dict | None = None) -> dict[str, Any]:
    """把六段合并进 persona.yaml 并写回（/persona 与 /ascend/apply 共用）。

    安全底座（不可协商，强制）：
      · never_claim_human / public.must_disclose_ai 永远 true；
      · memory_policy.never_remember 不在此编辑，从原文件原样保留；
      · 写后过 libs/persona 校验器，**不合法不写盘**、抛 PersonaError；
      · persona.yaml 被 git 跟踪，写回天然可 revert。

    ``persona_id``：多人格地基。传了写到该人格档案（目录自动建）；None 写
    当前激活人格（缺省回退旧单份）。档案不存在时以合法空骨架起步（含强制
    安全不变量与 never_remember），保证「首次塑造某角色」也能过校验。
    """
    import yaml as _yaml
    from libs.personas import PersonaIdError
    try:
        target = _persona_path(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if target.exists():
        raw = _read_persona_yaml(persona_id)
    else:
        raw = _blank_persona_skeleton()
    raw["identity"] = dict(identity)
    raw["voice"] = dict(voice)
    raw["values"] = list(values)
    b = dict(boundaries)
    b["never_claim_human"] = True                            # 不可协商，强制
    raw["boundaries"] = b
    profiles = dict(raw.get("profiles") or {})
    if profile_private is not None:
        priv = dict(profiles.get("private") or {})
        priv.update(profile_private)
        profiles["private"] = priv
    if profile_public is not None:
        pub = dict(profiles.get("public") or {})
        pub.update(profile_public)
        pub["must_disclose_ai"] = True                       # 不可协商，强制
        profiles["public"] = pub
    if profiles:
        raw["profiles"] = profiles
    # 外观基色不在六段里，编辑六段时不能把它冲掉：显式传了就用传的，
    # 没传则沿用档案里原来那份（都没 → 空，2D 页按 id 派生）。
    if appearance:
        raw["appearance"] = {str(k): str(v) for k, v in appearance.items() if v}
    elif not raw.get("appearance"):
        try:
            from libs.persona import load_persona_by_id as _lp
            _prev = _lp(persona_id).appearance.as_dict() if persona_id else {}
            if not _prev:
                _prev = _lp().appearance.as_dict()
            if _prev:
                raw["appearance"] = _prev
        except Exception:      # noqa: BLE001
            pass
    text = _yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    from libs.persona import load_persona, PersonaError
    import tempfile, os
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False,
                                         encoding="utf-8") as tf:
            tf.write(text)
            tmp = tf.name
        load_persona(Path(tmp))                              # 不合法→PersonaError
    except PersonaError as e:
        raise HTTPException(status_code=400,
                            detail="persona 校验失败（未写盘）：\n" + str(e))
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    log.info("persona.yaml 已写回（六段，persona_id=%s），通过校验", persona_id or "active")
    # PG 镜像：人格事实源是 PG（读取 PG 优先），只写 YAML 会让界面上的编辑
    # 「保存成功却看不到变化」。YAML 继续写，作为可 git revert 的兜底副本。
    from libs import personas as _ps2
    pg_mirror = False
    if _ps2._pg_available():        # noqa: SLF001
        try:
            from libs.persona_pg import save_persona_pg
            save_persona_pg(persona_id or _ps2.read_active(), raw)
            pg_mirror = True
        except Exception as e:      # noqa: BLE001
            log.warning("persona 镜像写 PG 失败（YAML 已落盘）: %s", e)
    else:
        # 别静默：此时 /persona/list 与 DELETE 都看不到这份档案（它们以 PG 为准），
        # 用户会以为「保存成功了但人格凭空消失」。2026-11-21 前端体检实测踩到。
        log.warning("PG 暂不可用：人格 %s 只写了 YAML 副本，"
                    "列表/删除会看不到它（恢复后重存一次即可镜像）",
                    persona_id or "(active)")
    p = load_persona(target)
    return {"ok": True, "valid": True, "pg_mirror": pg_mirror,
            "prompt_private": p.build_system_prompt("private"),
            "prompt_public": p.build_system_prompt("public")}


def _blank_persona_skeleton() -> dict[str, Any]:
    """新档案的合法空骨架：安全不变量与 never_remember 预置，保证首次塑造即过校验。"""
    return {
        "memory_policy": {
            "remember": [],
            "never_remember": ["第三方隐私", "他人身份信息"],
            "retention_days": {},
        },
        "profiles": {
            "private": {"openness": 0.8, "self_disclosure": "high",
                        "may_ask_personal": True, "allow_topics": [], "deny_topics": []},
            "public": {"openness": 0.4, "self_disclosure": "low",
                       "may_ask_personal": False, "allow_topics": [], "deny_topics": [],
                       "must_disclose_ai": True},
        },
    }




# ---------------------------------------------------------------- 多人格地基（丙）
# 六人各一份同构档案（data/personas/<id>/persona.yaml）+ 激活指针（_active.txt）。
# 同时只有一个主导意识：聊天用激活那份编译 prompt；切换 = 写指针，LLMReasoner
# 下一轮自动按新路径重载（见 libs/cortex.py 的 _persona_key 机制）。

class PersonaActivateRequest(BaseModel):
    """切换当前激活人格。"""
    persona_id: str                              # 要激活的人格 id（须已建档案）


class TeamCreateRequest(BaseModel):
    """建空团队（幂等）。"""
    team_id: str                                 # 团队 id（[A-Za-z0-9_-]，1~64）


class TeamAssignRequest(BaseModel):
    """把人格加入团队（单团队归属：已属别团队自动移出）。"""
    team_id: str                                 # 目标团队 id
    persona_id: str                              # 待加入的人格 id（须已建档案）


class GroupCreateRequest(BaseModel):
    """建讨论组（幂等）。讨论组 = 跨 IP 多人格临时会话圈，成员可同时在多组。"""
    group_id: str                                # 组 id（[A-Za-z0-9_-]，1~64）
    name: str | None = None                      # 展示名（缺省=group_id）
    members: list[str] = []                      # 初始成员 persona_id（可空）


class GroupMemberRequest(BaseModel):
    """讨论组加人/移人。"""
    group_id: str
    persona_id: str


class GroupDeleteRequest(BaseModel):
    """删除讨论组（只删登记表，不删已写入的组记忆）。"""
    group_id: str




# 飞升里程碑事实。写入侧（/ascend/apply）与读取侧（/persona/ascended）共用，
# 改文案不会造成「飞升过却查不到」。
ASCENDED_TRIPLE = ("我", "状态", "已飞升")
ASCENDED_MARKER = " ".join(ASCENDED_TRIPLE)


def _is_ascended(persona_id: str | None) -> bool:
    """该人格是否已写过「我/状态/已飞升」里程碑。

    与 ``GET /persona/ascended`` 同一判据（同一条事实 + persona 归属），
    供 ``/ascend/apply`` 做幂等：向导完成页可以反复点「完成飞升」，
    但不能每次都往语义库塞一条重复里程碑。
    """
    from libs.memory import DEFAULT_PERSONA
    pid = str(persona_id or DEFAULT_PERSONA)
    try:
        rows = _mem().list_memories(kind="semantic", limit=1000, account_id=None)
    except Exception as e:                                  # noqa: BLE001
        log.warning("查询飞升状态失败（按未飞升处理）: %s", e)
        return False
    for r in rows:
        if str(r.get("kind")) != "semantic":
            continue
        if str(r.get("text", "")).strip() != ASCENDED_MARKER:
            continue
        if str(r.get("persona_id") or DEFAULT_PERSONA) == pid:
            return True
    return False








# ------------------------------------------------ 人格立绘（2D 页专用）
# 只影响 Vtuber2DPage 的静态立绘；直播间固定 Live2D（RoomPage）不读这里。
# 文件存 data/personas/<id>/art.<ext>，appearance.art 指回 /persona/<id>/art，
# 前端再按自己的 API 前缀拼成可访问 URL。
_ART_MAX_BYTES = 8 * 1024 * 1024
# 扩展名 → MIME。格式按 magic bytes 判定，不信文件名 / Content-Type（都可伪造）。
_ART_FILE_TYPES: dict[str, str] = {
    "png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
}
_ART_FIT_KEYS = ("art_scale", "art_x", "art_y", "art_flip", "art_bg")


def _sniff_image(data: bytes) -> str | None:
    """按 magic bytes 认图片格式，返回扩展名；不认识的返回 None。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def _persona_dir(persona_id: str) -> Path:
    """人格档案目录（id 合法性/越界由 persona_yaml_path 校验）。"""
    from libs import personas as _ps
    return _ps.persona_yaml_path(persona_id).parent


def _update_persona_appearance(persona_id: str, updates: dict[str, Any],
                               remove: tuple[str, ...] = ()) -> dict[str, Any]:
    """只合并 appearance 段并双写 YAML + PG（立绘上传/删除用）。

    与 ``_apply_persona`` 的差异：不需要六段原文，避免「上传一张图」把前端
    没加载的字段冲成空。读原文（PG 优先）→ 合并 → 过校验 → 写回。
    """
    import os
    import tempfile

    import yaml as _yaml

    raw = _read_persona_raw(persona_id)
    app = dict(raw.get("appearance") or {})
    for key in remove:
        app.pop(key, None)
    for key, value in updates.items():
        if value in (None, ""):
            app.pop(str(key), None)
        else:
            app[str(key)] = str(value)
    if app:
        raw["appearance"] = app
    else:
        raw.pop("appearance", None)

    text = _yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    from libs.persona import PersonaError, load_persona
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False,
                                         encoding="utf-8") as tf:
            tf.write(text)
            tmp = tf.name
        load_persona(Path(tmp))
    except PersonaError as e:
        raise HTTPException(status_code=400,
                            detail="persona 校验失败（未写盘）：\n" + str(e))
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)

    target = _persona_path(persona_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")

    from libs import personas as _ps
    if _ps._pg_available():        # noqa: SLF001
        try:
            from libs.persona_pg import save_persona_pg
            save_persona_pg(persona_id, raw)     # 内部会失效 lru_cache
        except Exception as e:      # noqa: BLE001
            log.warning("立绘外观镜像写 PG 失败（YAML 已落盘）: %s", e)
    return app








# ------------------------------------------------ N1 人格创建向导
# 一条向导把「人设 → 形象 → 声音」串起来：
#   ① 人设：POST /persona 落盘（本段只补 LLM 起草与模板）；
#   ② 形象：网络检索 / AI 生图 / 本地上传三选一，候选选定后才落 art；
#   ③ 声音：复用已有的 /persona/{id}/voice-ref 与 /voice/model/*。
# GET /persona/{id}/progress 随时回答「还缺什么」，所以流程可以中断后续填。

class PersonaWizardDraftRequest(BaseModel):
    """让 LLM 按名称 + 一句话定位起草六段（只返回草稿，不落盘）。"""
    name: str
    tagline: str = ""
    style: str = ""


class ArtSearchRequest(BaseModel):
    query: str
    limit: int = 6


class ArtGenerateRequest(BaseModel):
    prompt: str
    size: str = "portrait_4_3"
    n: int = 2


class ArtSelectRequest(BaseModel):
    candidate_id: str


def _wizard_template(name: str, tagline: str = "", style: str = "") -> dict[str, Any]:
    """无 LLM 时的六段模板：保证首次保存就能过校验。"""
    pos = (tagline or "").strip() or f"我是{name}，一个还在被慢慢塑造的数字人格。"
    return {
        "identity": {
            "name": name,
            "self_description": pos,
            "origin": f"由用户在人格创建向导里塑造：{pos}",
        },
        "voice": {
            "base_tone": (style or "").strip() or "温和、克制，语速偏慢",
            "sentence_length": "短句为主，偶尔停顿",
            "verbal_tics": ["嗯……让我想想"],
            "forbidden_phrases": [
                "作为AI语言模型", "亲，给个好评吧", "很高兴为您服务", "我是一个人工智能助手",
            ],
            "examples": [],
        },
        "values": ["真诚，不装懂", "对人有好奇，但不打探隐私", "不替别人下结论"],
        "boundaries": {
            "refuse_when_asked_if_ai": f"我是{name}，一个 AI 数字人格，不是真人。",
            "sensitive_topics": ["他人隐私", "真实身份信息"],
        },
        "profile_private": {
            "openness": 0.8, "self_disclosure": "high", "may_ask_personal": True,
            "allow_topics": [], "deny_topics": [],
        },
        "profile_public": {
            "openness": 0.4, "self_disclosure": "low", "may_ask_personal": False,
            "allow_topics": [], "deny_topics": [],
        },
    }


def _wizard_prompt(name: str, tagline: str, style: str) -> str:
    return (
        "你在帮用户起草一份数字人格档案。\n"
        f"称呼：{name}\n一句话定位：{tagline or '未提供'}\n风格提示：{style or '未提供'}\n\n"
        "只输出一个 JSON 对象（不要 markdown 代码块、不要解释），字段严格如下：\n"
        '{"identity": {"name": "...", "self_description": "...", "origin": "..."}, '
        '"voice": {"base_tone": "...", "sentence_length": "...", '
        '"verbal_tics": ["..."], "forbidden_phrases": ["..."], "examples": ["..."]}, '
        '"values": ["..."], '
        '"boundaries": {"refuse_when_asked_if_ai": "...", "sensitive_topics": ["..."]}, '
        '"profile_private": {"openness": 0.8, "self_disclosure": "high", '
        '"may_ask_personal": true, "allow_topics": [], "deny_topics": []}, '
        '"profile_public": {"openness": 0.4, "self_disclosure": "low", '
        '"may_ask_personal": false, "allow_topics": [], "deny_topics": []}}\n\n'
        "要求：中文；self_description 80 字以内、第一人称、有具体的人味，不要客服腔；"
        "forbidden_phrases 至少 4 条，用来防 OOC；不要编造真实人物的隐私。"
    )


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """从 LLM 回复里抠出第一个完整 JSON 对象（容忍 ```json 包裹/前后废话）。"""
    s = (text or "").strip()
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        obj = json.loads(s[i:j + 1])
    except Exception:                                       # noqa: BLE001
        return None
    return obj if isinstance(obj, dict) else None


_WIZARD_PLACEHOLDER_CHARS = set(".…·。 　\t")


def _is_wizard_placeholder(value: Any) -> bool:
    """LLM 草稿里的「占位符」判定：空串、或只有点/省略号。

    为什么必须有这一条：``_wizard_prompt`` 里为了告诉模型字段结构，故意带了一个
    ``{"self_description": "..."}`` 的**示例 JSON**。LLM 不可用时启发式兜底会把整段
    prompt 原样回显，``_extract_json_object`` 从回显里抠出的正是这份示例——于是六段
    全被填成 ``"..."``，还标成 ``source="llm"``。用户保存后得到一份没有任何信息量的
    人格档案（2026-11-21 前端体检实测踩到）。
    """
    s = str(value or "").strip()
    return not s or all(ch in _WIZARD_PLACEHOLDER_CHARS for ch in s)


def _merge_wizard_draft(base: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    """把 LLM 草稿并进模板：只认白名单字段，缺的/类型不对的/占位符保留模板值。"""
    out = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
           for k, v in base.items()}                          # 深拷贝一层足够（无嵌套 list[dict]）

    idn = parsed.get("identity")
    if isinstance(idn, dict):
        for k in ("self_description", "origin"):
            v = idn.get(k)
            if isinstance(v, str) and not _is_wizard_placeholder(v):
                out["identity"][k] = v.strip()

    voice = parsed.get("voice")
    if isinstance(voice, dict):
        for k in ("base_tone", "sentence_length"):
            v = voice.get(k)
            if isinstance(v, str) and not _is_wizard_placeholder(v):
                out["voice"][k] = v.strip()
        for k in ("verbal_tics", "forbidden_phrases", "examples"):
            v = voice.get(k)
            if isinstance(v, list):
                vals = [str(x).strip() for x in v if not _is_wizard_placeholder(x)]
                if vals or k == "examples":
                    out["voice"][k] = vals
        if not out["voice"].get("forbidden_phrases"):
            out["voice"]["forbidden_phrases"] = base["voice"]["forbidden_phrases"]

    vals = parsed.get("values")
    if isinstance(vals, list):
        cleaned = [str(x).strip() for x in vals if not _is_wizard_placeholder(x)]
        if cleaned:
            out["values"] = cleaned[:8]

    b = parsed.get("boundaries")
    if isinstance(b, dict):
        v = b.get("refuse_when_asked_if_ai")
        if isinstance(v, str) and not _is_wizard_placeholder(v):
            out["boundaries"]["refuse_when_asked_if_ai"] = v.strip()
        st = b.get("sensitive_topics")
        if isinstance(st, list):
            cleaned = [str(x).strip() for x in st if not _is_wizard_placeholder(x)]
            if cleaned:
                out["boundaries"]["sensitive_topics"] = cleaned

    for pk in ("profile_private", "profile_public"):
        p = parsed.get(pk)
        if not isinstance(p, dict):
            continue
        merged = dict(out[pk])
        if isinstance(p.get("openness"), (int, float)):
            merged["openness"] = max(0.0, min(1.0, float(p["openness"])))
        v = p.get("self_disclosure")
        if isinstance(v, str) and v.strip():
            merged["self_disclosure"] = v.strip()
        if isinstance(p.get("may_ask_personal"), bool):
            merged["may_ask_personal"] = p["may_ask_personal"]
        for k in ("allow_topics", "deny_topics"):
            if isinstance(p.get(k), list):
                merged[k] = [str(x).strip() for x in p[k] if str(x).strip()]
        out[pk] = merged

    out["identity"]["name"] = base["identity"]["name"]       # 名称以用户输入为准
    return out




def _wizard_folder(persona_id: str) -> Path:
    """取已存在人格的档案目录；不存在时给可读 404（而不是写进空目录）。"""
    from libs import personas as _ps
    from libs.personas import PersonaIdError
    try:
        folder = _persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if persona_id not in _ps.list_personas():
        raise HTTPException(status_code=404,
                            detail=f"人格档案不存在: {persona_id}（先保存人设再选形象）")
    return folder
















# ------------------------------------------------ 人格参考音（TTS 音色素材）
# 约定 data/voices/xb3/<pid>/prompt.wav（必选）+ prompt.txt（可选逐字稿）。
# _prompt_for 读它，CosyVoice 用它做零样本/跨语种克隆。没有这组接口时，
# 换音色只能手动往目录里拷文件——「参考音闭环」就是补上上传/试听/删除这一圈。
_VOICE_REF_MAX_BYTES = 12 * 1024 * 1024


def _voice_ref_dir(persona_id: str) -> Path:
    """参考音目录（id 合法性/越界复用 personas 的校验）。"""
    from libs import personas as _ps
    _ps.persona_yaml_path(persona_id)        # 只为校验 id（非法/越界会抛）
    return _XB3_VOICES_DIR / persona_id


def _wav_duration_s(data: bytes) -> float:
    """按 RIFF 头算时长（秒）；不合法返回 0。

    不 import librosa/soundfile：校验一张参考音不该把整条音频栈拉起来
    （librosa 首次 import 在只读缓存目录下能卡几分钟）。WAV 头足够回答
    「是不是 WAV / 多长 / 是不是空壳」。
    """
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return 0.0
    pos, byte_rate, data_size = 12, 0, 0
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        body = pos + 8
        if cid == b"fmt " and size >= 16 and body + 16 <= len(data):
            byte_rate = int.from_bytes(data[body + 8:body + 12], "little")
        elif cid == b"data":
            data_size = size
            break
        pos = body + size + (size & 1)          # 块按偶数字节对齐
    if byte_rate <= 0 or data_size <= 0:
        return 0.0
    return data_size / float(byte_rate)




class VoiceRefTranscriptRequest(BaseModel):
    text: str = ""          # 空 = 删除逐字稿，走跨语种克隆










# ------------------------------------------------ 快照/回退（三备份容灾 · 批 2）
# 昨天=锚点（只读快照），今天=活动副本。暴走 = 完整回退（人格+记忆整份退回
# 昨天锚点，用户拍板不做细粒度）。快照落 data/backups/snapshots/（gitignored），
# 双后端同一格式；实现见 libs/backup.py。流转律见 ../docs/research/persona-tri-backup-design.md §3。

class SnapshotCreateRequest(BaseModel):
    """手动打锚点（把当前人格+记忆固化成新快照）。"""
    persona_id: str = "_default"                 # 给谁打快照
    note: str = ""                               # 备注（如"上线新 prompt 前打锚"）


class RollbackRequest(BaseModel):
    """完整回退到指定快照（人格+记忆整份）。"""
    snapshot_id: str                             # 快照 id（YYYYMMDD-HHMMSS，GET /persona/snapshots 可查）





# ------------------------------------------------ 急停（三备份容灾 · 批 3）
class KillSwitchRequest(BaseModel):
    """急停动作。action: trip=拉闸 | reset=复位 | status=查状态（缺省）。"""
    action: str = "status"
    reason: str = ""                             # trip 时的原因（留状态里供排查）




def _kill_switch_tripped() -> bool:
    """急停状态速查（写路径闸口用；无状态装载时视为未触发）。"""
    from libs import redline as _rl
    return _rl.kill_switch().tripped


# ------------------------------------------------ 明天沙箱（三备份容灾 · 批 4）
class SandboxProposeRequest(BaseModel):
    """明天档修改提案：新的六段 YAML 全文（不是补丁——diff 由服务端生成）。"""
    persona_id: str
    new_yaml: str                                # 修改后人格六段全文
    reason: str = ""                             # 修改理由（给审核器的上下文）
    auto_review: bool = True                     # 提交后立刻跑审核器自动预审


class SandboxDecideRequest(BaseModel):
    """人工终审动作。action: promote=晋级进今天 | reject=拒绝 | discard=丢弃。"""
    proposal_id: str
    persona_id: str
    action: str
    note: str = ""


class SandboxChatRequest(BaseModel):
    """沙箱对话：与明天档人格隔离对谈（云端推理，记忆锁 tomorrow 档）。"""
    persona_id: str
    text: str


def _sandbox_cloud_chat() -> Any:
    """明天档云端推理后端（§7-⑤：不占本地 8GB）。无云端配置返回 None。"""
    from libs import sandbox as _sb
    return _sb.build_cloud_chat(_state.get("config"))




# ---------------------------------------------------------------- 自主循环（三备份容灾 · 批 5）
# 路线 B 阶段 2~4 落地：内在状态 / 自主反思 / 主动消息。所有自主动作默认落
# today 档、受批 3 红线监控（_gate_output）、受急停闸约束（_autonomous_write_allowed）。
# 频控三重（libs/autonomy.py）：30min 冷却 + 每小时 3 条配额 + 社交欲 0.70 阈值。

class AutonomyReflectRequest(BaseModel):
    """手动触发自主反思（admin）。persona_id 空=当前激活人格。"""
    persona_id: str | None = None
    window_hours: int = 6


class AutonomyTickRequest(BaseModel):
    """自主节拍：漂移 → 到点反思 → 该开口生成主动消息（admin；前端轮询或手动按）。
    persona_id 空=当前激活人格。speak=true 时主动消息经 drive hub 播报（口型+TTS）。"""
    persona_id: str | None = None
    speak: bool = True


def _autonomy_pid(req_persona_id: str | None) -> str:
    """端点的人格解析：显式优先，空则当前激活（缺省兜底）。"""
    if req_persona_id:
        return str(req_persona_id)
    from libs import personas as _ps
    return _ps.read_active()


def _autonomy_complete_fn():
    """主动消息的 LLM 出口：复用全局降级链（百炼→DeepSeek→本地）。无 LLM 返回 None。"""
    reasoner = _state.get("cortex") is not None and getattr(
        _state["cortex"], "reasoner", None)
    chain = getattr(reasoner, "chat_chain", None) if reasoner else None
    if chain is None:
        return None

    def _complete(messages):
        return "".join(chain.invoke_stream("stream", messages))
    return _complete


def _autonomy_tick_once(pid: str, *, speak: bool = True):
    """跑一拍自主循环（/autonomy/tick 与心跳共用的组装链）。

    组装：LLM 出口（_autonomy_complete_fn）+ 红线过闸（_gate_output，actor
    带 proactive: 前缀留痕）+ 急停闸（_autonomous_write_allowed）+ drive hub
    播报（口型+TTS 队列，与 /chat 同链路）。播报失败不丢消息（附进 notes）。
    """
    from libs import autonomy as _au

    def _gate(text: str) -> str | None:
        """红线过闸注入：放行返回原文；被拦返回 None（autonomy 放弃播报，
        拦截留痕与急停计数由 _gate_output 内部完成）。"""
        final, hit = _gate_output(text, actor=f"proactive:{pid}")
        return None if hit.blocked else final

    out = _au.tick(
        pid, memory_store=_mem(), complete_fn=_autonomy_complete_fn(),
        gate_fn=_gate, allowed_fn=_autonomous_write_allowed, now=_now_ms())
    if out.proactive and speak:
        try:
            hub = _drive_hub()
            hub.speak(out.proactive, persona_id=pid)
            audio = hub._last_tts                               # noqa: SLF001
            if audio:
                wav_b64, dur_ms = audio
                _queue_tts_audio(wav_b64, dur_ms, hub._expr)    # noqa: SLF001
        except Exception as e:                                  # noqa: BLE001
            out.notes = tuple(out.notes) + (f"播报失败（消息仍有效）: {e}",)
    if out.proactive:
        log.info("主动消息: persona=%s %r", pid, out.proactive[:40])
    return out








# ---------------------------------------------------------------- 自主心跳（路线 B 阶段 5）
# 批 5 的 tick 只能 admin 手动触发；心跳 = 后台线程定时 tick，让循环真正
# 自己跑。enabled 默认 false（configs/default.yaml autonomy 段）——上线即
# 自主行动是「行为改变」，必须显式开；lifespan 按开关启停，/health 与
# /autonomy/heartbeat 都能看心跳状态。
def _autonomy_push_beat(pid: str, out: Any) -> None:
    """心跳拍出的有信息量事件推到房间 WS（autonomy_beat）。

    只推「她动了」的拍：主动消息（全场可见的自主发言）或自主反思（沉淀事实）。
    空拍（只漂移/闭嘴）不推——60s 一拍的静默心跳刷屏只会淹没弹幕。
    桥接：心跳是后台线程，``run_coroutine_threadsafe`` 把广播协程安全地投递
    给事件循环；无 loop（服务未起）/循环已关/投递失败一律静默跳过——
    **推送不能成为心跳的故障点**。
    """
    payload: dict[str, Any] | None = None
    if out.proactive:
        payload = {"kind": "proactive", "persona_id": pid,
                   "text": out.proactive, "ts_ms": _now_ms()}
    elif out.reflected:
        payload = {"kind": "reflect", "persona_id": pid,
                   "note": out.reflect_note, "ts_ms": _now_ms()}
    if payload is None:
        return
    loop = _state.get("loop")
    if loop is None or loop.is_closed():
        return
    try:
        asyncio.run_coroutine_threadsafe(
            _room_broadcast({"type": "autonomy_beat", **payload}), loop)
    except RuntimeError:
        pass                                       # 循环正在关闭：放弃推送


def _heartbeat() -> Any:
    """心跳单例（懒建）。tick_fn 绑定当前激活人格 + _autonomy_tick_once 组装链。"""
    hb = _state.get("heartbeat")
    if hb is None:
        from libs import autonomy as _au

        def _beat() -> Any:
            # 每拍现解析激活人格：人格切换即时生效，不锁在启动时刻
            pid = _autonomy_pid(None)
            out = _autonomy_tick_once(pid, speak=_heartbeat_speak())
            try:
                _autonomy_push_beat(pid, out)      # 推送失败不影响节拍
            except Exception:                      # noqa: BLE001
                pass
            return {"persona_id": pid, "reflected": out.reflected,
                    "reflect_note": out.reflect_note,
                    "proactive": out.proactive,
                    "proactive_reason": out.proactive_reason}

        hb = _au.Heartbeat(_beat,
                           interval_s=float(_heartbeat_cfg().get("interval_s", 60.0)),
                           jitter_ratio=float(_heartbeat_cfg().get("jitter_ratio", 0.2)))
        _state["heartbeat"] = hb
    return hb


def _heartbeat_cfg() -> dict[str, Any]:
    """autonomy 配置段（dict 视图；cfg 缺段时给安全默认）。"""
    cfg = _state.get("config")
    au = getattr(cfg, "autonomy", None) if cfg else None
    if au is None:
        return {"enabled": False, "interval_s": 60.0, "jitter_ratio": 0.2,
                "speak": True}
    return {"enabled": bool(au.enabled), "interval_s": float(au.interval_s),
            "jitter_ratio": float(au.jitter_ratio), "speak": bool(au.speak)}


def _heartbeat_speak() -> bool:
    return bool(_heartbeat_cfg().get("speak", True))


def heartbeat_start_if_enabled() -> None:
    """按配置决定是否启动心跳（lifespan 启动钩子调用）。"""
    if not _heartbeat_cfg().get("enabled"):
        log.info("自主心跳未启用（autonomy.enabled=false）——数字人保持手动节拍")
        return
    if _heartbeat().start():
        cfgv = _heartbeat_cfg()
        log.info("自主心跳已启动: interval=%.0fs±%.0f%% speak=%s",
                 cfgv["interval_s"], cfgv["jitter_ratio"] * 100, cfgv["speak"])


def heartbeat_stop() -> None:
    """停止心跳（lifespan 关闭钩子调用；未启动过也安全）。"""
    hb = _state.get("heartbeat")
    if hb is not None:
        hb.stop(timeout=5.0)
        log.info("自主心跳已停止: beats=%s", hb.beat_count)
    background_heartbeats_stop()


# ---------------------------------------------------------------- 多心跳人格并行
# 主心跳只管激活人格；background_personas 列出的「后台人格」各自拥有独立
# Heartbeat 线程——不在线直播、但后台也活着：各自积累内在状态、到点自主
# 反思、偶发主动消息。后台拍恒 speak=False（TTS 音色按激活人格绑定，后台
# 人格不发声），主动消息仍经 _autonomy_push_beat 推 WS（观众可见
# 「她在后台也想说话」，含 persona_id 前端可分人展示）。
# 去重：后台心跳跳过当前激活人格（激活人格归主心跳管——同一人格两颗心跳
# 会双倍推进心理账本，且两颗心跳的频控记账互相看不见，冷却/配额全失效）。
def _background_pids() -> list[str]:
    """配置的后台心跳人格列表（规范过：去重保序；缺配置=空）。"""
    cfg = _state.get("config")
    au = getattr(cfg, "autonomy", None) if cfg else None
    if au is None:
        return []
    return [str(p) for p in (au.background_personas or ())]


def _background_beat_fn(pid: str):
    """单个后台人格的心跳拍（闭包绑 pid——后台人格不随激活指针漂移）。"""
    from libs import autonomy as _au

    def _beat() -> Any:
        # 激活人格跳过（防双重漂移）：跳过时也不推 WS（无事发生）
        if pid == _autonomy_pid(None):
            return {"persona_id": pid, "skipped": "active"}
        out = _autonomy_tick_once(pid, speak=False)   # 后台恒不播报
        try:
            _autonomy_push_beat(pid, out)             # 推送失败不影响节拍
        except Exception:                             # noqa: BLE001
            pass
        return {"persona_id": pid, "reflected": out.reflected,
                "reflect_note": out.reflect_note,
                "proactive": out.proactive,
                "proactive_reason": out.proactive_reason}

    return _beat


def background_heartbeats_start() -> dict[str, Any]:
    """按配置启动全部后台心跳（幂等；档案缺失的人格跳过并记原因）。"""
    started, skipped = [], []
    for pid in _background_pids():
        key = f"heartbeat_bg_{pid}"
        if _state.get(key) is not None and _state[key].running:
            started.append(pid)                        # 已在跑，幂等
            continue
        from libs import autonomy as _au
        from libs import personas as _ps
        if pid not in _ps.list_personas():
            skipped.append({"persona_id": pid, "reason": "no_persona_file"})
            continue
        cfgv = _heartbeat_cfg()
        hb = _au.Heartbeat(_background_beat_fn(pid),
                           interval_s=float(cfgv.get("interval_s", 60.0)),
                           jitter_ratio=float(cfgv.get("jitter_ratio", 0.2)))
        hb.start()
        _state[key] = hb
        started.append(pid)
        log.info("后台心跳已启动: persona=%s interval=%.0fs±%.0f%%",
                 pid, cfgv.get("interval_s", 60.0),
                 cfgv.get("jitter_ratio", 0.2) * 100)
    return {"started": started, "skipped": skipped}


def background_heartbeats_stop() -> list[str]:
    """停止全部后台心跳（幂等；返回停止了哪些）。"""
    stopped: list[str] = []
    for key in [k for k in _state if str(k).startswith("heartbeat_bg_")]:
        hb = _state.get(key)
        if hb is not None:
            hb.stop(timeout=5.0)
            stopped.append(str(key).removeprefix("heartbeat_bg_"))
        _state.pop(key, None)
    if stopped:
        log.info("后台心跳已停止: %s", ",".join(stopped))
    return stopped


def background_heartbeats_snapshot() -> dict[str, Any]:
    """全部后台心跳的运行状态（/autonomy/heartbeat 的 background 字段）。"""
    out: dict[str, Any] = {}
    for key in sorted(k for k in _state if str(k).startswith("heartbeat_bg_")):
        hb = _state.get(key)
        if hb is not None:
            out[str(key).removeprefix("heartbeat_bg_")] = hb.snapshot()
    return out








# ---------------------------------------------------------------- 团队（team）
# 把有交集的人格放一组，允许他们有「团队共同经历」的共享记忆。team_id 是独立
# 第三维度，与既有两维正交（详见 libs/personas.py 团队段注释）：
#   persona_id  私密归属（这条记忆属于哪个人格）
#   shareable   公众曝光（能否进 public prompt / 直播）
#   team_id     团队共享圈（在组内共享，组外不可见）
# 成员登记在独立 teams.json，单团队归属（一个人格最多属一个团队）。





# ---------------------------------------------------------------- 讨论组（group）
# 跨 IP 多人格临时会话圈：用户拉几个角色凑一桌聊。与 team 的区别：
#   team  = IP/剧情层面的长期归属（衔尾蛇/赛博朋克），单团队归属
#   group = 用户拉的讨论组，跨 IP 随意组合，一个人格可同时在多组
# 组记忆复用 memory 的 team_id 维度（team_id=group:<gid>），与既有三路检索/隔离
# 完全对齐（语义 A：组共享 = persona_id=_default + team_id=group:<gid>）。
# 登记在独立 groups.json，不碰 teams.json。











# ---------------------------------------------------------------- 讨论组对话（/group/chat）
# 用户在讨论组里说一句话，组内随机抽 N 个人格回复。关键设计：
# - 抽人：默认随机 1 个；可传 persona_id 指定；n>1 随机多个（顺序随机，串行生成）。
# - 回复：临时切换激活人格 → cortex.run 走正常 LLM 链路（prompt 按人格缓存自动重载）。
# - 记忆：用户的话 + 每句回复都写进「组共享」（team_id=group:<gid> + persona_id=_default），
#   这样后续抽到的任何人格 recall 都能看到前面的对话——形成「跨人格上下文」。
# - 人格私密不混：回复者自己的私密记忆仍可被它自己 recall（persona_id=<它>），
#   但写给组共享的记忆永远 persona_id=_default（语义 A），不会污染个人私密桶。

class GroupChatRequest(BaseModel):
    """讨论组对话 / 主题讨论（v1.2.0 · N2）。

    ``mode`` 三种形态：
    - user  ：人格↔用户。用户说话、抽 N 个人格回复（缺省，兼容旧调用）。
    - topic ：围绕主题。主持人拆 2~3 子议题、跑 rounds 轮、收尾总结。
    - free  ：人格↔人格自由讨论。不拆题，只保证换人、公平、承接上文。
    """
    group_id: str                                # 讨论组 id
    text: str = ""                               # 用户说的话（topic 模式可留空）
    n: int = 1                                   # user=抽几人回复；topic/free=每轮几人发言
    persona_id: str | None = None                # 指定人格（覆盖选人）
    smart: bool = False                          # True=智能选人（记忆相关度+扰动）
    mode: str = "user"                           # user / topic / free
    topic: str | None = None                     # 讨论主题（topic/free 用；缺省回退 text）
    rounds: int = 1                              # topic/free 跑几轮（1~5）
    session_id: str | None = None                # 会话 id（回放用；缺省自动生成）


def _group_pick_responders(members: list[str], n: int,
                           persona_id: str | None) -> list[str]:
    """抽回复者。指定了 persona_id 就只用它（须在组内）；否则随机 n 个。"""
    import random
    if persona_id:
        if persona_id not in members:
            raise HTTPException(status_code=400,
                                detail=f"人格 {persona_id} 不在该组（成员：{members}）")
        return [persona_id]
    n = max(1, min(int(n), len(members)))
    return random.sample(members, n)


def _group_pick_responders_smart(text: str, members: list[str], n: int,
                                 persona_id: str | None, mem, team_id: str) -> list[str]:
    """智能选人。指定了 persona_id 就只用它；否则用记忆相关度+扰动抽 n 个。"""
    if persona_id:
        if persona_id not in members:
            raise HTTPException(status_code=400,
                                detail=f"人格 {persona_id} 不在该组（成员：{members}）")
        return [persona_id]
    from libs import groups as _gr
    return _gr.smart_pick_responders(text, members, n, mem, team_id)


# ---------------------------------------------------------------- N2 星型讨论组

# group_id → {(WebSocket, 事件循环)}。/ws/group 只订阅广播，讨论统一走 POST /group/chat。
_GROUP_BUS: dict[str, set[tuple[WebSocket, asyncio.AbstractEventLoop]]] = {}
_GROUP_BUS_LOCK = threading.Lock()


def _group_bus_broadcast(group_id: str, event: dict[str, Any]) -> None:
    """把编排事件推给该组所有 /ws/group 连接（跨线程安全；断开即忽略）。"""
    with _GROUP_BUS_LOCK:
        pairs = list(_GROUP_BUS.get(group_id) or ())
    for ws, loop in pairs:
        try:
            asyncio.run_coroutine_threadsafe(ws.send_json(event), loop)
        except Exception:                                  # noqa: BLE001
            log.debug("讨论组广播失败（连接可能已断）")


def _group_topic_run(req: GroupChatRequest, request: Request, *, gid: str,
                     members: list[str], mem, gid_team: str, mode: str,
                     topic: str, rounds: int, session_id: str) -> dict[str, Any]:
    """主持人编排：拆题 → 选人 → 逐轮发言 → 收尾总结。

    同步执行（HTTP 请求线程里跑完），期间向 /ws/group 广播
    ``turn_start`` / ``token`` / ``turn_end`` / ``summary``，供前端逐条出气泡。
    """
    from libs import group_hub as _hub
    from libs.memory import DEFAULT_PERSONA

    rounds = max(1, min(int(rounds or 1), 5))
    per_round = max(1, min(int(req.n or 1), len(members)))
    if req.persona_id and req.persona_id not in members:
        raise HTTPException(status_code=400,
                            detail=f"人格 {req.persona_id} 不在该组（成员：{members}）")
    subtopics = _hub.split_subtopics(topic) if mode == "topic" else []
    _hub.start_session(gid, session_id=session_id, topic=topic, mode=mode,
                       rounds=rounds, subtopics=subtopics)
    # 主题/自由讨论的「开场」也落一条 user turn，回放时能看到这场的主题来源
    _hub.append_turn(gid, session_id, persona_id="user", text=topic,
                     role="user", round_no=0)
    # 与 user 模式一致：用户给的主题先写组共享记忆（任何成员 recall 都能看到）
    mem.write_episode(
        session_id=f"group-{gid}", profile="private",
        user_text=topic, reply_text="",
        emotion=None, salience=0.6, shareable=False,
        account_id=_current_account(request),
        persona_id=DEFAULT_PERSONA, team_id=gid_team)

    explicit = (req.persona_id if req.persona_id in members
                else _hub.extract_explicit(topic, members))
    turns: list[dict[str, Any]] = []
    spoken: dict[str, int] = {}
    last_speaker: str | None = None
    for r in range(1, rounds + 1):
        sub = subtopics[(r - 1) % len(subtopics)] if subtopics else ""
        used: set[str] = set()
        for _slot in range(per_round):
            pid = _hub.pick_speaker(topic=topic, subtopic=sub, members=members,
                                    mem=mem, team_id=gid_team, spoken=spoken,
                                    last_speaker=last_speaker, exclude=used,
                                    explicit=explicit)
            if not pid:
                break
            explicit = None                   # @ 只生效一次，避免整场被一个人包圆
            used.add(pid)
            _group_bus_broadcast(gid, {"type": "turn_start", "group_id": gid,
                                       "session_id": session_id, "persona_id": pid,
                                       "round": r, "subtopic": sub})
            prompt = _hub.build_prompt(topic=topic, subtopic=sub, round_no=r,
                                       rounds=rounds, history=turns,
                                       self_pid=pid, mode=mode)
            t0 = time.perf_counter()
            try:
                result = _state["cortex"].run(prompt, goal=topic, persona_id=pid)
                text = result.response_text
            except Exception as e:            # noqa: BLE001
                log.warning("讨论组编排推理失败 %s: %s", pid, e)
                turns.append({"persona_id": pid, "ok": False, "error": str(e),
                              "round": r, "subtopic": sub})
                _group_bus_broadcast(gid, {"type": "turn_end", "group_id": gid,
                                           "session_id": session_id,
                                           "persona_id": pid, "round": r, "ok": False})
                continue
            elapsed = (time.perf_counter() - t0) * 1000.0
            # 红线过闸：逐条发言过闸，命中该条替换为话术
            text, _hit = _gate_output(text, actor=f"group:{pid}")
            rec = _hub.append_turn(gid, session_id, persona_id=pid, text=text,
                                   role="assistant", round_no=r, subtopic=sub)
            turns.append({"persona_id": pid, "ok": True, "reply": text,
                          "text": text,
                          "round": r, "subtopic": sub, "turn": rec["turn"],
                          "elapsed_ms": round(elapsed, 1)})
            spoken[pid] = spoken.get(pid, 0) + 1
            last_speaker = pid
            _group_bus_broadcast(gid, {"type": "token", "group_id": gid,
                                       "session_id": session_id, "persona_id": pid,
                                       "round": r, "turn": rec["turn"], "text": text})
            _group_bus_broadcast(gid, {"type": "turn_end", "group_id": gid,
                                       "session_id": session_id, "persona_id": pid,
                                       "round": r, "turn": rec["turn"], "ok": True})
            # 组共享记忆：只留 40 字摘要供 recall，全文在 transcript 里
            if _autonomous_write_allowed(f"group:{pid}"):
                mem.write_episode(
                    session_id=f"group-{gid}", profile="private",
                    user_text=topic, reply_text=f"{pid} 说：{text}",
                    emotion=None, salience=0.7, shareable=False,
                    account_id=_current_account(request),
                    persona_id=DEFAULT_PERSONA, team_id=gid_team)

    summary = _hub.summarize_turns(topic, turns)
    _hub.finish_session(gid, session_id, summary)
    _group_bus_broadcast(gid, {"type": "summary", "group_id": gid,
                               "session_id": session_id, "summary": summary})
    ok_turns = [t for t in turns if t.get("ok")]
    return {"ok": True, "group_id": gid, "mode": mode, "session_id": session_id,
            "topic": topic, "rounds": rounds, "subtopics": subtopics,
            "responders": [t["persona_id"] for t in ok_turns],
            "turns": turns, "replies": ok_turns, "n": len(ok_turns),
            "summary": summary, "smart": True}








def _write_fact(subject: str, predicate: str, obj: str, *,
                confidence: float = 0.9, shareable: bool = False,
                actor: str = "persona_wizard",
                account_id: str = LOCAL_ACCOUNT,
                persona_id: str | None = None,
                team_id: str | None = None) -> dict[str, Any]:
    """写一条核心事实（/memory/fact 与 /ascend/apply 共用）。失败抛 HTTPException。

    ``persona_id``：多人格地基。None 归 ``_default``（单机无感）；传了归该人格。
    ``team_id``：团队地基。None 归 ``_default``（无团队）；传了挂该团队共享圈，
    组成员可读、组外不可见。``shareable`` 仍独立管「对公众/直播曝光」——
    team_id=team_a + shareable=false = 衔尾蛇组内共同经历、不对外直播。
    """
    if not (subject.strip() and predicate.strip() and obj.strip()):
        raise HTTPException(status_code=400, detail="subject/predicate/obj 都不能空")
    conf = max(0.0, min(1.0, float(confidence)))
    from libs.memory import DEFAULT_PERSONA, DEFAULT_TEAM
    pid = str(persona_id) if persona_id else DEFAULT_PERSONA
    tid = str(team_id) if team_id else DEFAULT_TEAM
    res = _mem().add_fact(subject.strip(), predicate.strip(), obj.strip(),
                          confidence=conf, shareable=bool(shareable), actor=actor,
                          account_id=account_id, persona_id=pid, team_id=tid)
    if not res.ok:
        raise HTTPException(status_code=400, detail=f"写入被拒：{res.reason}")
    return {"ok": True, "row_id": res.row_id, "sensitive": res.sensitive,
            "fact": f"{subject} {predicate} {obj}", "confidence": conf,
            "shareable": shareable, "account_id": account_id,
            "persona_id": pid, "team_id": tid}






# ---------------------------------------------------------------- 飞升流水线（ascend）
# 一个页面、一个「飞升」按钮：外貌/性格/声音/问卷分步收集，全部选填 +
# 每步给示例兜底（允许不用自己的信息），最后一键统一应用。
#
# 「飞升」这个名字对标赛博朋克的Beta·数字人——Soulkiller 之下意识上传。
# 外貌/声音这两步**不在本端点处理二进制**：照片走 scripts/prepare_portrait.py
# （pipeline 页已有入口），声音走克隆流水线；本端点只把「文本态的人格素材」
# （persona 六段 + 核心事实 + 自我叙事）一键落盘，并记一条「已飞升」里程碑。
def _analyze_answers(answers: list[str]) -> dict[str, Any]:
    """问卷启发式分析：情感基线 + 交流习惯 + 建议的人格关键词。

    用 HeuristicPerception.analyze_text_emotion 跑每段回答取情感分布；
    句长/标点/口头禅粗判交流风格。这是**引导性建议**，不是心理测量——
    帮用户起步，最终人格由用户在向导里定稿。
    """
    from libs.perception import HeuristicPerception
    per = HeuristicPerception()
    joined = " ".join(a for a in answers if a and a.strip())
    if not joined.strip():
        return {"skipped": True, "note": "未作答，已跳过问卷分析",
                "suggestion": {}}
    emo_count: dict[str, int] = {}
    total_chars = 0
    sentences = 0
    for a in answers:
        a = (a or "").strip()
        if not a:
            continue
        total_chars += len(a)
        sentences += max(1, sum(a.count(p) for p in "。！？!?.?"))
        r = per.analyze_text_emotion(a)
        emo_count[r.label] = emo_count.get(r.label, 0) + 1
    top_emo = max(emo_count.items(), key=lambda x: x[1])[0] if emo_count else "neutral"
    avg_len = total_chars / max(1, sentences)
    # 交流习惯粗判
    style = "短句直接" if avg_len < 25 else ("中等句长" if avg_len < 60 else "长句铺陈")
    # 人格关键词建议（情感基线 → 气质词）
    _EMO2TRAIT = {
        "positive": "温暖、乐观", "excited": "热情、好动", "curious": "好奇、爱探究",
        "negative": "敏感、深沉", "angry": "直率、有锋芒", "tired": "安静、低能耗",
        "hesitant": "谨慎、内敛", "neutral": "冷静、平和",
    }
    trait = _EMO2TRAIT.get(top_emo, "冷静、平和")
    # 建议的语气基线（可直接喂 persona.voice.base_tone）
    base_tone = f"{trait.split('、')[0]}，{style}"
    return {
        "skipped": False,
        "dominant_emotion": top_emo,
        "emotion_distribution": emo_count,
        "communication_style": style,
        "avg_sentence_len": round(avg_len, 1),
        "suggestion": {
            "traits": trait,
            "base_tone": base_tone,
            "self_description_seed": f"一个{trait}的数字存在，说话{style}。",
        },
        "note": "启发式引导建议（非心理测量），供你在向导里定稿参考",
    }














# ---------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="api", description="Digital Human API Server")
    # 默认回环，不是 0.0.0.0：本项目承载人格、三层记忆与麦克风/摄像头链路，
    # 合规约束要求控制面只绑 localhost。
    # libs/config.py 的 ControlConfig 会对 control.host 做强校验，
    # 这里以前是另一套 argparse，把那条校验整个绕开了——现在统一。
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--dry-run", action="store_true",
                        help="只加载配置并打印端点，不启动服务")
    parser.add_argument("--config", default="",
                        help="覆盖 configs/default.yaml 的配置文件路径")
    args = parser.parse_args(argv)
    if args.config:
        os.environ["LDT_CONFIG_PATH"] = str(Path(args.config).expanduser().resolve())
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        # 需要对外暴露时显式确认，别让一个默认值把本地服务暴露到局域网。
        print(f"拒绝绑定 {args.host!r}：API Server 承载记忆与媒体链路，"
              f"只允许回环地址（127.0.0.1 / localhost / ::1）。"
              f"确需外放请在前面套反向代理并自行加认证。", file=sys.stderr)
        return 2
    if args.dry_run:
        _load_state()
        print("dry-run OK. endpoints:")
        for path, methods in [
            ("/health", "GET"), ("/chat", "POST"), ("/ws/chat", "WS"),
            ("/ws/drive", "WS"),
            ("/cortex/run", "POST"), ("/memory/recall", "GET"), ("/memory/stats", "GET"),
            ("/ws/room", "WS"), ("/room/fans", "GET"), ("/room/admin", "POST"),
            ("/pipeline/status", "GET"), ("/pipeline/run", "POST"), ("/pipeline/log", "GET"),
            ("/sing/request", "POST"), ("/sing/status", "GET"), ("/sing/clear", "POST"),
            ("/memory/list", "GET"),
            ("/tts/speak", "POST"), ("/drive/emotion", "POST"), ("/drive/emotions", "GET"),
            ("/avatar/media", "GET/POST"),
            ("/avatar/media/{id}", "GET"),
            ("/avatar/media/{id}/audio", "GET"),
            ("/avatar/media/{id}/frames", "GET"),
            ("/avatar/media/{id}/preview", "GET"),
            ("/room/announce", "GET/POST"), ("/room/autorule", "GET/POST"),
            ("/room/persona", "GET/POST"),
            ("/persona", "GET/POST"), ("/memory/fact", "POST"), ("/memory/narrative", "POST"),
            ("/ascend/quiz", "POST"), ("/ascend/apply", "POST"),
            ("/auth/session", "POST"), ("/auth/whoami", "GET"),
            ("/auth/users", "GET"), ("/auth/set_role", "POST"),
            ("/persona/list", "GET"), ("/persona/activate", "POST"),
            ("/persona/ascended", "GET"),
            ("/team/list", "GET"), ("/team/create", "POST"), ("/team/assign", "POST"),
            ("/group/list", "GET"), ("/group/create", "POST"),
            ("/group/join", "POST"), ("/group/leave", "POST"),
            ("/group/delete", "POST"), ("/group/chat", "POST"),
        ]:
            print(f"  {methods:7} {path}")
        return 0
    import uvicorn
    uvicorn.run("services.api.main:app", host=args.host, port=args.port,
                reload=False, log_level="info")
    return 0


# ---------------------------------------------------------------- 域路由挂载
# 路由按域拆到 services/api/routers/，main.py 保留全局状态/helper/模型/app/lifespan。
# 必须放在文件末尾（app 与所有 helper 已定义）——router 模块顶部 import 本模块，
# 此时 main 已完全初始化，避免循环导入。
# 共享符号访问走 api.xxx（见 routers/__init__.py），保住测试对 api_main 的 monkeypatch。
from services.api.routers import ascend as _r_ascend  # noqa: E402
from services.api.routers import avatar_media as _r_avatar_media  # noqa: E402
from services.api.routers import chat as _r_chat  # noqa: E402
from services.api.routers import compliance as _r_compliance  # noqa: E402
from services.api.routers import group as _r_group  # noqa: E402
from services.api.routers import memory_fact as _r_memory_fact  # noqa: E402
from services.api.routers import ws_drive as _r_ws_drive  # noqa: E402
from services.api.routers import autonomy as _r_autonomy  # noqa: E402
from services.api.routers import auth as _r_auth  # noqa: E402
from services.api.routers import cortex as _r_cortex  # noqa: E402
from services.api.routers import health as _r_health  # noqa: E402
from services.api.routers import ip_project as _r_ip_project  # noqa: E402
from services.api.routers import pipeline as _r_pipeline  # noqa: E402
from services.api.routers import persona as _r_persona  # noqa: E402
from services.api.routers import room as _r_room  # noqa: E402
from services.api.routers import system as _r_system  # noqa: E402
from services.api.routers import memory as _r_memory  # noqa: E402
from services.api.routers import sing as _r_sing  # noqa: E402
from services.api.routers import team as _r_team  # noqa: E402
from services.api.routers import tts as _r_tts  # noqa: E402
from services.api.routers import voice_model as _r_voice_model  # noqa: E402
from services.api.routers import voice_ref as _r_voice_ref  # noqa: E402
from services.api.routers import wizard as _r_wizard  # noqa: E402
from services.api.routers import proposal as _r_proposal  # noqa: E402
from services.api.routers import evolution as _r_evolution  # noqa: E402

app.include_router(_r_ascend.router)
app.include_router(_r_avatar_media.router)
app.include_router(_r_chat.router)
app.include_router(_r_compliance.router)
app.include_router(_r_group.router)
app.include_router(_r_memory_fact.router)
app.include_router(_r_ws_drive.router)
app.include_router(_r_autonomy.router)
app.include_router(_r_auth.router)
app.include_router(_r_cortex.router)
app.include_router(_r_health.router)
app.include_router(_r_ip_project.router)
app.include_router(_r_pipeline.router)
app.include_router(_r_persona.router)
app.include_router(_r_room.router)
app.include_router(_r_system.router)
app.include_router(_r_memory.router)
app.include_router(_r_sing.router)
app.include_router(_r_team.router)
app.include_router(_r_tts.router)
app.include_router(_r_voice_model.router)
app.include_router(_r_voice_ref.router)
app.include_router(_r_wizard.router)
app.include_router(_r_proposal.router)
app.include_router(_r_evolution.router)


if __name__ == "__main__":
    raise SystemExit(main())
