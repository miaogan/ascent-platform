"""三层记忆：事件 / 事实 / 关系，含写入过滤、审计与遗忘。

设计来源：../docs/research/persona-core-design.md §4。四条不可绕过的约束
-----------------------------------------------------------
1. **先过滤再写**：硬过滤（身份证 / 银行卡 / 密码 / 手机号 / 邮箱 / 精确位置）
   任何情况都拦截；被拦的写请求记 audit（``sensitive_blocked``），**绝不落库**。
   除了内置模式，还会把 persona 的 ``memory_policy.never_remember`` 声明式并进来。
2. **只留摘要 + 引用片段**：不存完整聊天记录（那等于存了完整聊天记录，隐私风险大），
   ``detail`` 按字符截断。
3. **先答后记**：本模块只提供同步写；"不阻塞首包"由调用方（services/dialogue）
   放到后台线程。注意：这里没有向量服务，也绝不调用 LLM。
4. **可查可删可回滚**：每次 write / update / delete / reject 都写 ``memory_audit``；
   这是回答"它为什么变成这样"的唯一依据（设计文档 §8.1）。

检索遵循 §4.5：三路取（语义 top-k / 近期高 salience / 关系单行）→ 按 profile 过滤
（**public 只留 shareable**，这是三道校验里唯一"事前不让它知道"的硬隔离）→
拼成 ≤ token 预算的段落。

降级说明（写代码前已知的取舍）
-----------------------------
* 向量检索用 **纯 numpy 暴力检索**（256 维 crc32 字符二元组哈希）而不是真实 embedding
  模型：前者零依赖、可离线单测，能验证"检索逻辑与隔离规则"；召回质量要靠 P3.1 换真模型。
  5 万条以内暴力检索 < 10ms（见设计文档 §9.1），缓存矩阵常驻内存。
* ``summary`` 用启发式截断拼接，不是 LLM 摘要。离线摘要模型属于反思循环（P5）。
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger("memory")

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "memory" / "memory.db"

EMBED_DIM = 256                 # crc32 哈希向量维度（默认后端）：够用且省内存
DEFAULT_EMBED_BACKEND = "crc32" # 默认 embedding 后端：零依赖、可离线单测，向后兼容老库
# 真后端 sentence（BGE-small-zh）维度 512。维度是**库级**属性：写进 memory_meta，
# 重开时若后端维度 ≠ 库内已存维度则报错（否则查询向量与库向量点积直接崩）。
MIN_PROMPT_CONFIDENCE = 0.5     # 低于此置信度的事实不进 prompt（设计文档 §4.3 第 3 步）
MIN_RETRIEVABLE_SALIENCE = 0.1  # 衰减到此值以下从可检索集移除（不删，设计文档 §4.4）
DEFAULT_TOKEN_BUDGET = 400      # 记忆摘要段的硬预算（设计文档 §4.5）
DEFAULT_CAPACITY = 50_000
DEFAULT_DECAY_FACTOR = 0.998    # 每天 × 0.998
DEFAULT_RECENT_DAYS = 3
MS_PER_DAY = 86_400_000         # 注意：库内时间戳统一是**毫秒**，别按秒算
LOCAL_ACCOUNT = "local"         # v1.5 身份地基：未带令牌写入的统一归属账户（单机无感）
DEFAULT_PERSONA = "_default"    # 多人格地基：未指定人格写入的统一归属（回退旧单人格行为）
DEFAULT_TEAM = "_default"       # 团队地基：未指定团队写入的统一归属（无团队，单机无感）
DEFAULT_ENV = "today"           # 三备份容灾：记忆所属环境档位（today=活动副本，缺省单机无感）
ENV_LEVELS = ("yesterday", "today", "tomorrow")  # 三备份档位全集（顺序=稳定度从高到低）

_SCHEMA = """
CREATE TABLE IF NOT EXISTS episodic (
    id            INTEGER PRIMARY KEY,
    ts            INTEGER NOT NULL,
    session_id    TEXT    NOT NULL,
    profile       TEXT    NOT NULL,
    summary       TEXT    NOT NULL,
    detail        TEXT,
    emotion       TEXT,
    salience      REAL    DEFAULT 0.5,
    shareable     INTEGER DEFAULT 0,
    sensitive     INTEGER DEFAULT 0,   -- 扩展：软敏感标记，供 retention_days.sensitive 到期清理
    archived      INTEGER DEFAULT 0,   -- 扩展：容量归档（"归档最旧的"而不是删）
    account_id    TEXT    NOT NULL DEFAULT 'local',  -- v1.5 身份地基：来源账户，单机恒 'local'
    persona_id    TEXT    NOT NULL DEFAULT '_default',  -- 多人格地基：归属人格，单机恒 '_default'
    team_id       TEXT    NOT NULL DEFAULT '_default',  -- 团队地基：团队共享圈，单机恒 '_default'
    env           TEXT    NOT NULL DEFAULT 'today',     -- 三备份容灾：环境档位 yesterday/today/tomorrow
    embedding     BLOB
);
CREATE INDEX IF NOT EXISTS idx_episodic_ts ON episodic(ts);
CREATE INDEX IF NOT EXISTS idx_episodic_share ON episodic(shareable);

CREATE TABLE IF NOT EXISTS semantic (
    id            INTEGER PRIMARY KEY,
    subject       TEXT NOT NULL,
    predicate     TEXT NOT NULL,
    "object"      TEXT NOT NULL,
    confidence    REAL DEFAULT 0.6,
    first_seen    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL,
    evidence      TEXT,
    shareable     INTEGER DEFAULT 0,
    account_id    TEXT    NOT NULL DEFAULT 'local',  -- v1.5 身份地基：来源账户，单机恒 'local'
    persona_id    TEXT    NOT NULL DEFAULT '_default',  -- 多人格地基：归属人格，单机恒 '_default'
    team_id       TEXT    NOT NULL DEFAULT '_default',  -- 团队地基：团队共享圈，单机恒 '_default'
    env           TEXT    NOT NULL DEFAULT 'today',     -- 三备份容灾：环境档位 yesterday/today/tomorrow
    embedding     BLOB
);
-- 多人格+团队地基：同一 SPO 可属不同人格、不同团队（Alpha的私密「我 喜欢 同伴」≠
-- Beta的 ≠ 衔尾蛇团队的「我们 结为 小队」），唯一键扩为 (S,P,O,persona_id,team_id)。
-- 注意：该唯一索引**不在此 _SCHEMA 里建**——老库的 semantic 表缺 persona_id/team_id
-- 列，executescript 阶段就引用会报 "no such column"。它由 _migrate_team_columns()
-- 在补列之后创建（IF NOT EXISTS 幂等），新库老库都安全。

-- 关系记忆：**每 persona_id 一行**（2026-10-25 多人格叙事分档）。旧库是
-- 「单行 id=1 CHECK 约束」；新库直接建新形态，老库由 _migrate_relational_persona()
-- 重建（SQLite 无法去 CHECK 约束，只能建新表搬数据）。老行回填 '_default'。
CREATE TABLE IF NOT EXISTS relational (
    id              INTEGER PRIMARY KEY,
    persona_id      TEXT NOT NULL DEFAULT '_default' UNIQUE,
    intimacy        REAL DEFAULT 0.1,
    trust           REAL DEFAULT 0.5,
    open_questions  TEXT,
    self_narrative  TEXT,
    updated_at      INTEGER
);

CREATE TABLE IF NOT EXISTS memory_audit (
    id            INTEGER PRIMARY KEY,
    ts            INTEGER NOT NULL,
    action        TEXT NOT NULL,        -- write | update | delete | reject
    table_name    TEXT,
    row_id        INTEGER,
    reason        TEXT,
    actor         TEXT                  -- dialogue | reflect_loop | user | filter
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON memory_audit(ts);

-- embedding 维度等库级元信息。键值对，目前只存 embed_dim：库一旦用某维度写入，
-- 之后必须用同维度后端打开，否则召回的向量点积维度不匹配。
CREATE TABLE IF NOT EXISTS memory_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

# ---------------------------------------------------------------- 敏感过滤
# 硬过滤：命中即拒绝入库。用负向环视而不是 \b，避免中文与数字相邻时边界失效。
_HARD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("id_card", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("email", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")),
    ("password", re.compile(r"密码|口令|passwd|password", re.IGNORECASE)),
    ("secret", re.compile(r"验证码|短信码|动态码")),
)
# 软过滤：允许写，但打 sensitive 标记，到期由 retention_days.sensitive 清理
_SOFT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("address", re.compile(r"家庭住址|门牌|几号楼|小区|经纬度|坐标")),
)

_TOKEN_SPLIT = re.compile(r"[、,，;；/\s]+")


@dataclass(frozen=True)
class FilterHit:
    blocked: bool
    kind: str = ""
    soft: tuple[str, ...] = ()


class SensitiveFilter:
    """写入前的硬过滤（§4.3 第 1 步）。

    内置模式之外，把 persona 的 ``never_remember`` 条目按标点拆成关键词并进来：
    人格文件里写一条禁记规则，运行时立刻生效——这正是"外置成文件"的价值。
    """

    def __init__(self, extra_keywords: tuple[str, ...] = ()) -> None:
        self._extra = tuple(k for k in extra_keywords if len(k) >= 2)

    @classmethod
    def from_persona(cls, persona) -> SensitiveFilter:
        if persona is None:
            return cls()
        return cls(tuple(persona.memory_policy.never_remember))

    @property
    def extra_keywords(self) -> tuple[str, ...]:
        return self._extra

    def check(self, text: str) -> FilterHit:
        for kind, pat in _HARD_PATTERNS:
            if pat.search(text):
                return FilterHit(blocked=True, kind=kind)
        for kw in self._extra:
            for token in _TOKEN_SPLIT.split(kw):
                if len(token) >= 2 and token in text:
                    return FilterHit(blocked=True, kind=f"persona:{token}")
        soft = tuple(kind for kind, pat in _SOFT_PATTERNS if pat.search(text))
        return FilterHit(blocked=False, soft=soft)


# ---------------------------------------------------------------- 结果类型
@dataclass(frozen=True)
class WriteResult:
    status: str                    # written | updated | rejected
    reason: str = ""
    row_id: int | str | None = None
    sensitive: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status != "rejected"


@dataclass(frozen=True)
class RecallItem:
    kind: str                      # episodic | semantic
    row_id: int | str
    ts: int
    text: str
    score: float
    salience: float = 0.5
    confidence: float = 1.0
    # 为什么召回它：给「记忆可解释」用。不参与渲染，只透给只读接口。
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecallResult:
    episodes: tuple[RecallItem, ...] = ()
    facts: tuple[RecallItem, ...] = ()
    relational: dict[str, Any] = field(default_factory=dict)
    text: str = ""
    elapsed_ms: float = 0.0
    truncated: bool = False

    @property
    def empty(self) -> bool:
        return not (self.episodes or self.facts or self.text)


# ---------------------------------------------------------------- 向量
_crc = zlib.crc32


def embed(text: str) -> np.ndarray:
    """crc32 确定性哈希向量（默认后端的实现，向后兼容，模块级便于直接单测）。

    不是内置 hash（后者跨进程随机化），L2 归一化后返回。只求"同话题相似"，
    不求语义精度——精度靠 sentence 后端换真模型，逻辑先用它验。
    """
    vec = np.zeros(EMBED_DIM, dtype="float32")
    t = _collapse(text)
    if not t:
        return vec
    grams = [t[i:i + 2] for i in range(len(t) - 1)] or [t]
    for g in grams:
        vec[_crc(g.encode("utf-8")) % EMBED_DIM] += 1.0
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return vec


class _Embedder:
    """embedding 后端接口。``dim`` 决定库维度；``embed`` 返回 L2 归一化向量。"""

    dim: int = EMBED_DIM

    def embed(self, text: str) -> np.ndarray:  # pragma: no cover - 接口
        raise NotImplementedError


class Crc32Embedder(_Embedder):
    """默认后端：零依赖、可离线单测、跨进程确定。语义能力弱，但够验证检索逻辑。"""

    dim = EMBED_DIM

    def embed(self, text: str) -> np.ndarray:
        return embed(text)


class SentenceEmbedder(_Embedder):
    """真语义后端：BGE-small-zh（中文优化，512 维，CPU 可跑）。

    延迟加载（首次 embed 才载模型），避免 import 阶段就吃内存 / 在没装
    sentence-transformers 的环境直接崩。模型默认走 hf-mirror 镜像（同检索链路）。
    """

    dim = 512

    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5") -> None:
        self._model_name = model_name
        self._model = None

    def _load(self):
        if self._model is None:
            import os
            # 与检索链路同款镜像与绕坑：hf-mirror + 禁 xet（被代理截断）。
            os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
            os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self._model_name, device="cpu")
        return self._model

    def embed(self, text: str) -> np.ndarray:
        t = _collapse(text)
        if not t:
            return np.zeros(self.dim, dtype="float32")
        vec = np.asarray(self._load().encode([t], normalize_embeddings=True)[0],
                         dtype="float32")
        return vec


def _make_embedder(backend: str | None) -> _Embedder:
    """按名字造后端。默认/未知 → crc32（向后兼容，绝不让单机因配置崩掉）。"""
    name = (backend or DEFAULT_EMBED_BACKEND).strip().lower()
    if name in ("sentence", "bge", "sbert"):
        return SentenceEmbedder()
    return Crc32Embedder()


def make_memory_store(path: str | Path = DEFAULT_DB, *, persona=None,
                      clock=time.time, capacity: int = DEFAULT_CAPACITY,
                      embed_backend: str | None = None,
                      prefer_pg: bool | None = None):
    """记忆存储工厂：优先 PG，回退 SQLite。

    参数：
        prefer_pg: None 时读环境变量 LDT_USE_PG（默认 1=启用）；
                   True/False 强制指定；":memory:" path 强制走 SQLite（测试）
    返回：MemoryStore 或 MemoryStorePG（API 一致）
    """
    import os
    if prefer_pg is None:
        prefer_pg = os.getenv("LDT_USE_PG", "1") != "0"
    # 测试隔离：":memory:" 强制走 SQLite
    if str(path) == ":memory:":
        prefer_pg = False
    if prefer_pg:
        try:
            from libs.memory_pg import MemoryStorePG
            return MemoryStorePG(persona=persona, embed_backend=embed_backend,
                                 clock=clock, capacity=capacity)
        except Exception as e:                                  # noqa: BLE001
            # 这里原来是 `except Exception: pass`——全项目唯一的真静默点：
            # 用户以为数据进了 PG，实际换到 SQLite（重启/多进程/备份策略全不一样），
            # 事后没有任何线索。其它降级点都有 fallback_reason 或 warning，这里不能例外。
            # 异常文本截断：PG 连接串可能带凭据，日志里不需要完整回显。
            detail = str(e)[:300]
            log.warning(
                "PG 不可用（%s: %s）→ 回退 SQLite（%s）。"
                "后果：记忆不再跨进程/跨机共享，重启与备份策略按 SQLite 走。"
                "排查：确认 Docker ldt-postgres 在跑、localhost:5432 可达、库与用户 ldt 存在；"
                "若本就要用 SQLite，显式设 LDT_USE_PG=0（那条路径不会告警）。",
                type(e).__name__, detail, path)
    return MemoryStore(path, persona=persona, clock=clock, capacity=capacity,
                       embed_backend=embed_backend)


# ---------------------------------------------------------------- 主类
class MemoryStore:
    """SQLite 三层记忆。单进程使用；跨进程只读（WAL）。"""

    def __init__(self, path: str | Path = DEFAULT_DB, *, persona=None,
                 clock=time.time, capacity: int = DEFAULT_CAPACITY,
                 embed_backend: str | None = None) -> None:
        self._clock = clock
        self._capacity = int(capacity)
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._sensitive = SensitiveFilter.from_persona(persona)
        self._embedder = _make_embedder(embed_backend)
        self._db = sqlite3.connect(self._path, check_same_thread=False, timeout=5.0)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._db.execute("PRAGMA busy_timeout=5000")
            self._migrate_relational_persona()
            self._ensure_relational()
            self._migrate_account_columns()
            self._migrate_persona_columns()
            self._migrate_team_columns()
            self._migrate_env_columns()
            self._check_embed_dim()
            self._db.commit()
        self._cache: dict[str, Any] | None = None

    # ------------------------------------------------------------ embedding
    def _embed(self, text: str) -> np.ndarray:
        """写入/查询统一的向量入口：走当前后端，维度与库一致。"""
        return self._embedder.embed(text)

    @property
    def embed_dim(self) -> int:
        return self._embedder.dim

    def _check_embed_dim(self) -> None:
        """库维度 = 后端维度。新库写入维度，老库校验——不一致直接报错（防点积崩）。

        老库（无 meta）按默认 crc32 维度 256 记；想用 sentence 后端得先迁移/重建库。
        """
        dim = self._embedder.dim
        row = self._db.execute(
            "SELECT value FROM memory_meta WHERE key='embed_dim'").fetchone()
        if row is None:
            self._db.execute(
                "INSERT INTO memory_meta(key, value) VALUES('embed_dim', ?)",
                (str(dim),))
            return
        stored = int(row["value"])
        if stored != dim:
            raise ValueError(
                f"记忆库 embedding 维度不匹配：库={stored} 维，后端={dim} 维。"
                "维度是库级属性，换后端前需迁移/重建库（或保持 crc32 后端）。")

    # ------------------------------------------------------------ 生命周期
    def close(self) -> None:
        with self._lock:
            self._db.commit()
            self._db.close()

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------ 写入
    def write_episode(self, *, session_id: str, profile: str = "private",
                      user_text: str = "", reply_text: str = "",
                      emotion: str | None = None, salience: float = 0.5,
                      shareable: bool = False, ts: int | None = None,
                      account_id: str = LOCAL_ACCOUNT,
                      persona_id: str = DEFAULT_PERSONA,
                      team_id: str = DEFAULT_TEAM,
                      env: str = DEFAULT_ENV) -> WriteResult:
        """写一条事件记忆。被硬过滤拦住时返回 rejected 并留痕（不落库）。

        ``account_id`` 是 v1.5 身份地基的来源归属：缺省 ``local``，单机无感。
        ``persona_id`` 是多人格地基的归属人格：缺省 ``_default``，单机无感。
        ``team_id`` 是团队地基的团队共享圈：缺省 ``_default``（无团队），单机无感。
        ``env`` 是三备份容灾的环境档位：缺省 ``today``（活动副本），单机无感。
        """
        ts = self._ts(ts)
        combined = f"{user_text} {reply_text}".strip()
        hit = self._sensitive.check(combined)
        if hit.blocked:
            self._audit("reject", "episodic", None, f"sensitive_blocked:{hit.kind}", "filter", ts)
            return WriteResult("rejected", f"sensitive_blocked:{hit.kind}")

        summary = _summarize(user_text, reply_text)
        if not summary:
            return WriteResult("rejected", "empty")
        detail = _clip(user_text, 200)
        vec = self._embed(combined)
        emo = emotion if emotion is not None else _guess_emotion(user_text)
        env_val = env if env in ENV_LEVELS else DEFAULT_ENV

        with self._lock:
            cur = self._db.execute(
                "INSERT INTO episodic(ts, session_id, profile, summary, detail, emotion,"
                " salience, shareable, sensitive, archived, account_id, persona_id,"
                " team_id, env, embedding)"
                " VALUES (?,?,?,?,?,?,?,?,?,0,?,?,?,?,?)",
                (ts, session_id, profile, summary, detail, emo,
                 float(salience), int(bool(shareable)), int(bool(hit.soft)),
                 str(account_id or LOCAL_ACCOUNT),
                 str(persona_id or DEFAULT_PERSONA),
                 str(team_id or DEFAULT_TEAM), env_val, vec.tobytes()),
            )
            rid = int(cur.lastrowid)
            self._db.commit()
        self._invalidate()
        self._audit("write", "episodic", rid, "turn_end", "dialogue", ts)
        return WriteResult("written", "", rid, hit.soft)

    def add_fact(self, subject: str, predicate: str, obj: str, *,
                 confidence: float = 0.6, evidence: str = "",
                 shareable: bool = False, ts: int | None = None,
                 actor: str = "dialogue", account_id: str = LOCAL_ACCOUNT,
                 persona_id: str = DEFAULT_PERSONA,
                 team_id: str = DEFAULT_TEAM,
                 env: str = DEFAULT_ENV) -> WriteResult:
        """写/更新一条事实记忆（主谓宾）。同一 SPO 再次确认会抬升置信度。

        ``actor`` 用于审计归属：实时链路写用 ``dialogue``，离线反思循环写用
        ``reflect_loop``——这是回答"它为什么变成这样"的关键区分（设计文档 §8.1）。
        ``account_id`` 是 v1.5 身份地基的来源归属：缺省 ``local``，单机无感。
        ``persona_id`` 是多人格地基的归属人格：缺省 ``_default``，单机无感。
        ``team_id`` 是团队地基的团队共享圈：缺省 ``_default``（无团队）。
        ``env`` 是三备份容灾的环境档位：缺省 ``today``，单机无感。
        唯一性按 (S,P,O,persona_id,team_id,env)——同 SPO 同人格同团队同环境才算同一条。
        """
        ts = self._ts(ts)
        text = f"{subject} {predicate} {obj}".strip()
        if not (subject and predicate and obj):
            return WriteResult("rejected", "incomplete_spo")
        hit = self._sensitive.check(text + " " + evidence)
        if hit.blocked:
            self._audit("reject", "semantic", None, f"sensitive_blocked:{hit.kind}", actor, ts)
            return WriteResult("rejected", f"sensitive_blocked:{hit.kind}")

        vec = self._embed(text)
        env_val = env if env in ENV_LEVELS else DEFAULT_ENV
        with self._lock:
            row = self._db.execute(
                'SELECT * FROM semantic WHERE subject=? AND predicate=? AND "object"=?'
                " AND persona_id=? AND team_id=? AND env=?",
                (subject, predicate, obj, str(persona_id or DEFAULT_PERSONA),
                 str(team_id or DEFAULT_TEAM), env_val),
            ).fetchone()
            if row is None:
                cur = self._db.execute(
                    'INSERT INTO semantic(subject, predicate, "object", confidence,'
                    " first_seen, last_seen, evidence, shareable, account_id, persona_id,"
                    " team_id, env, embedding) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (subject, predicate, obj, float(confidence), ts, ts,
                     evidence, int(bool(shareable)),
                     str(account_id or LOCAL_ACCOUNT),
                     str(persona_id or DEFAULT_PERSONA),
                     str(team_id or DEFAULT_TEAM), env_val, vec.tobytes()),
                )
                rid, status = int(cur.lastrowid), "written"
                self._audit("write", "semantic", rid, "new_fact", actor, ts)
            else:
                rid = int(row["id"])
                conf = _bump_confidence(float(row["confidence"]), float(confidence))
                self._db.execute(
                    "UPDATE semantic SET confidence=?, last_seen=?,"
                    " evidence=COALESCE(?, evidence), embedding=?"
                    ' WHERE id=?',
                    (conf, ts, evidence or None, vec.tobytes(), rid),
                )
                status = "updated"
                self._audit("update", "semantic", rid, "confirm_fact", actor, ts)
            self._db.commit()
        self._invalidate()
        return WriteResult(status, "", rid, hit.soft)

    def _ensure_relational_row(self, pid: str) -> None:
        """确保某人格的关系行存在（upsert 语义的前提；调用方持锁）。"""
        self._db.execute(
            "INSERT OR IGNORE INTO relational(persona_id, intimacy, trust,"
            " open_questions, self_narrative, updated_at)"
            " VALUES (?, 0.1, 0.5, '[]', '', 0)", (pid,))

    def set_self_narrative(self, text: str, ts: int | None = None,
                           persona_id: str | None = None) -> WriteResult:
        """L3 自我叙事：由离线反思循环写（P5），实时链路只读。

        ``persona_id``（多人格叙事分档）：每人格一份「我是谁」。None=_default
        （旧行为，单机无感）。该人格无行时先建默认行（upsert）。
        """
        ts = self._ts(ts)
        pid = str(persona_id) if persona_id else DEFAULT_PERSONA
        with self._lock:
            self._ensure_relational_row(pid)
            self._db.execute(
                "UPDATE relational SET self_narrative=?, updated_at=?"
                " WHERE persona_id=?", (text, ts, pid))
            self._db.commit()
        self._audit("update", "relational", 1, "self_narrative", "reflect_loop", ts)
        return WriteResult("updated", "", 1)

    def set_relational(self, *, intimacy: float | None = None, trust: float | None = None,
                       open_questions: list[str] | None = None,
                       ts: int | None = None,
                       persona_id: str | None = None) -> None:
        """关系状态调整。``persona_id`` 分档语义同 set_self_narrative。"""
        ts = self._ts(ts)
        pid = str(persona_id) if persona_id else DEFAULT_PERSONA
        row = self.relational(persona_id=pid)
        with self._lock:
            self._ensure_relational_row(pid)
            self._db.execute(
                "UPDATE relational SET intimacy=?, trust=?, open_questions=?, updated_at=?"
                " WHERE persona_id=?",
                (row["intimacy"] if intimacy is None else float(intimacy),
                 row["trust"] if trust is None else float(trust),
                 # relational() 返回的 open_questions 是 list，两个分支都要序列化后
                 # 再绑定，否则只调 intimacy 时会抛 "type 'list' is not supported"
                 _dumps(open_questions if open_questions is not None
                        else row["open_questions"]),
                 ts, pid),
            )
            self._db.commit()
        self._audit("update", "relational", 1, "adjust", "reflect_loop", ts)

    # ------------------------------------------------------------ 检索
    def recall(self, query: str, *, profile: str = "private", now: int | None = None,
               top_k: int = 5, token_budget: int = DEFAULT_TOKEN_BUDGET,
               recent_days: int = DEFAULT_RECENT_DAYS,
               persona_id: str | None = None, team_id: str | None = None,
               env: str | None = None) -> RecallResult:
        """三路取 + profile 过滤 + 预算裁剪。public 只留 shareable（硬隔离）。

        团队地基三路检索（private profile 下生效）——给「当前主导人格」取它该看到的：
          私密（persona_id 是自己的）∪ 团队共享（team_id 是自己所属团队的）
          ∪ 全局（shareable=true 对全员可读）。
        三个维度正交：persona_id 私密归属 / shareable 公众曝光 / team_id 团队共享圈。
        ``persona_id``/``team_id`` 缺省 None = 不按人格/团队收窄（旧行为，单机无感，
        返回全部私密+共享）。public profile 维持「只 shareable」硬隔离，不受此影响。
        ``env`` 是三备份容灾的档位过滤：缺省 None = 只取 yesterday+today（正常
        运行永远读不到 tomorrow 沙箱——低档不读高档，试验数据污染不进来）。
        传 "tomorrow" 只用于明天沙箱内部自检，正常链路不该传。
        """
        t0 = time.perf_counter()
        now = self._ts(now)
        public = (profile == "public")

        cache = self._load_cache()
        items: list[RecallItem] = []
        n = len(cache["ids"])
        if n:
            # 位置索引而不是行 id：掩码之后 ids 与 texts / ts 的下标才对得上
            pos = np.arange(n)
            if public:
                pos = pos[cache["shareable"].astype(bool)]
            else:
                # env 硬隔离（三备份容灾「低档不读高档」）：正常链路只见
                # yesterday∪today；tomorrow 只在沙箱内显式请求时可见。
                env_keep = (cache["env"][pos] != "tomorrow") if env != "tomorrow" \
                    else (cache["env"][pos] == "tomorrow")
                pos = pos[env_keep]
            if not public and (persona_id is not None or team_id is not None):
                # 三路并集：私密(本人) ∪ 团队共享(本团队) ∪ 全局(shareable)
                # 关键边界：**团队共享 = team_id 匹配 且 该行 persona_id 是 _default**
                # （纯团队经历，不属任何具体人格）。一条「具体人格 + 团队」的行是
                # 该人格的私密，即便同团队成员也读不到——否则私密经团队路泄漏。
                pid = str(persona_id) if persona_id is not None else None
                tid = str(team_id) if team_id is not None else None
                keep = np.array([
                    bool(cache["shareable"][p])
                    or (pid is not None and cache["persona_id"][p] == pid)
                    or (tid is not None and cache["team_id"][p] == tid
                        and cache["persona_id"][p] == DEFAULT_PERSONA)
                    for p in pos
                ], dtype=bool)
                pos = pos[keep]
            if pos.size:
                mat = cache["mat"][pos]
                score = mat @ self._embed(query)
                for j in np.argsort(-score)[: max(1, top_k)]:
                    p = int(pos[j])
                    items.append(RecallItem(
                        kind=str(cache["kinds"][p]), row_id=int(cache["ids"][p]),
                        ts=int(cache["ts"][p]), text=str(cache["texts"][p]),
                        score=float(score[j]),
                        salience=float(cache["salience"][p]),
                        confidence=float(cache["confidence"][p]),
                        reasons=("语义相似",),
                    ))

        # 第二路：最近 N 天的高 salience 事件（不看词汇重合，保证"提得到第一次的事"）
        recent = self._recent_episodes(now, recent_days, public, limit=3,
                                       persona_id=persona_id, team_id=team_id,
                                       env=env)
        seen = {i.row_id for i in items}
        for r in recent:
            if r.row_id not in seen:
                items.append(r)
                seen.add(r.row_id)

        # 按文本去重：同一句话被重复入库（重灌/补录/两次写入不同行 id）时，
        # 向量路与近期路会各取一份，拼出来的上下文就是同一行印 3~4 遍。
        # 行 id 不同靠 seen 挡不住，这里按 (kind, text) 收一次，保留分数高的先到者。
        deduped: list[RecallItem] = []
        seen_text: set[tuple[str, str]] = set()
        for i in items:
            key = (i.kind, " ".join(i.text.split()))
            if key in seen_text:
                continue
            seen_text.add(key)
            deduped.append(i)

        episodes = tuple(i for i in deduped if i.kind == "episodic")
        facts = tuple(i for i in deduped if i.kind == "semantic")
        # 关系状态没有 shareable 标记，public 一律不注入（§3.3：public 只读 shareable）。
        # 多人格叙事分档：按激活人格取它自己的关系行（intimacy/自我叙事）；
        # 该人格尚无关系行时返回默认值——不串别人的，也不串 _default 的。
        rel = {} if public else dict(self.relational(persona_id=persona_id))

        text, truncated = _render(episodes, facts, rel, token_budget)
        return RecallResult(
            episodes=episodes, facts=facts, relational=rel, text=text,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0, truncated=truncated,
        )

    def episodes_since(self, now: int | None = None, *, hours: int = 24,
                       limit: int = 50,
                       persona_id: str | None = None) -> list[dict[str, Any]]:
        """取窗口内的事件记忆（反思循环用，设计文档 §5.2）。

        返回最新的 ``limit`` 条、按时间**升序**排列（便于"按时间回顾"）。
        不带 profile 过滤：反思是实体对自身的回顾，两副面具下发生的事都属于它。
        ``persona_id``（批 5 自主反思）：给了就按三路并集取该人格该看到的——
        私密(本人 persona_id) ∪ 团队共享(team_id 匹配且 persona_id=_default)
        ∪ 全局(shareable)。与 recall 的三路语义一致；None=旧行为（全部）。
        恒排除 ``env='tomorrow'``（流转律 2：低档不读高档——明天沙箱里的
        试验对话永不进反思窗口，此前漏了这层过滤，批 5 一并补上）。
        """
        now = self._ts(now)
        cutoff = now - int(hours) * 3_600_000
        args: list[Any] = [cutoff, max(1, int(limit))]
        if persona_id is not None:
            from libs.personas import team_of as _team_of
            try:
                tid = _team_of(str(persona_id))
            except Exception:                              # noqa: BLE001
                tid = DEFAULT_TEAM
            args = [cutoff, str(persona_id), tid, DEFAULT_PERSONA,
                    max(1, int(limit))]
            with self._lock:
                rows = self._db.execute(
                    "SELECT id, ts, summary, emotion, salience, profile FROM episodic"
                    " WHERE archived=0 AND ts>=? AND env<>'tomorrow'"
                    " AND (persona_id=? OR (team_id=? AND persona_id=?)"
                    "      OR shareable=1)"
                    " ORDER BY ts DESC LIMIT ?",
                    args,
                ).fetchall()
            return [dict(r) for r in reversed(rows)]
        with self._lock:
            rows = self._db.execute(
                "SELECT id, ts, summary, emotion, salience, profile FROM episodic"
                " WHERE archived=0 AND ts>=? AND env<>'tomorrow'"
                " ORDER BY ts DESC LIMIT ?",
                args,
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def _recent_episodes(self, now: int, days: int, public: bool, limit: int,
                         persona_id: str | None = None,
                         team_id: str | None = None,
                         env: str | None = None) -> list[RecallItem]:
        sql = ("SELECT id, ts, summary, detail, salience FROM episodic"
               " WHERE archived=0 AND salience>=? AND ts>=?" + (" AND shareable=1" if public else "")
               )
        args: list[Any] = [MIN_RETRIEVABLE_SALIENCE, now - days * MS_PER_DAY]
        # env 硬隔离与主路一致：正常链路排除 tomorrow；沙箱自检只读 tomorrow
        if env == "tomorrow":
            sql += " AND env=?"; args.append(env)
        else:
            sql += " AND env<>'tomorrow'"
        if not public and (persona_id is not None or team_id is not None):
            # 三路并集（与 recall 主路一致）：私密(本人) ∪ 团队共享(本团队) ∪ 全局
            # 团队路只放行 persona_id=_default 的纯团队经历，避免某人格私密经团队泄漏。
            conds = ["shareable=1"]
            if persona_id is not None:
                conds.append("persona_id=?"); args.append(str(persona_id))
            if team_id is not None:
                conds.append("(team_id=? AND persona_id=?)")
                args.extend([str(team_id), DEFAULT_PERSONA])
            sql += " AND (" + " OR ".join(conds) + ")"
        sql += " ORDER BY salience DESC, ts DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [RecallItem("episodic", int(r["id"]), int(r["ts"]),
                           str(r["summary"]), 0.0, float(r["salience"]),
                           reasons=("近期高显著度",))
                for r in rows]

    # ------------------------------------------------ 快照/归档/回退（三备份容灾批 2）
    def export_all(self) -> dict[str, Any]:
        """全量导出记忆（快照用）：episodic/semantic/relational 三层。

        **不含 embedding**——向量是文本的派生物且维度绑定后端，文本才是事实源；
        恢复时按恢复端后端重算。显式列名而非 SELECT *：未来加列不破坏快照格式。
        """
        with self._lock:
            epi = [{"ts": int(r["ts"]), "session_id": str(r["session_id"]),
                    "profile": str(r["profile"]), "summary": str(r["summary"]),
                    "detail": str(r["detail"] or ""), "emotion": str(r["emotion"] or ""),
                    "salience": float(r["salience"]), "shareable": bool(r["shareable"]),
                    "sensitive": bool(r["sensitive"]), "archived": bool(r["archived"]),
                    "account_id": str(r["account_id"]), "persona_id": str(r["persona_id"]),
                    "team_id": str(r["team_id"]), "env": str(r["env"])}
                   for r in self._db.execute(
                       "SELECT ts, session_id, profile, summary, detail, emotion, salience,"
                       " shareable, sensitive, archived, account_id, persona_id, team_id, env"
                       " FROM episodic ORDER BY id")]
            sem = [{"subject": str(r["subject"]), "predicate": str(r["predicate"]),
                    "object": str(r["object"]), "confidence": float(r["confidence"]),
                    "first_seen": int(r["first_seen"]), "last_seen": int(r["last_seen"]),
                    "evidence": str(r["evidence"] or ""), "shareable": bool(r["shareable"]),
                    "account_id": str(r["account_id"]), "persona_id": str(r["persona_id"]),
                    "team_id": str(r["team_id"]), "env": str(r["env"])}
                   for r in self._db.execute(
                       'SELECT subject, predicate, "object", confidence, first_seen,'
                       " last_seen, evidence, shareable, account_id, persona_id, team_id, env"
                       " FROM semantic ORDER BY id")]
            # 快照格式（v2，多人格叙事分档）：relational 从扁平单行 dict 变
            # {persona_id: state} 嵌套——每人格一份关系记忆整体带走。
            rel_rows = self._db.execute(
                "SELECT persona_id, intimacy, trust, open_questions,"
                " self_narrative, updated_at FROM relational").fetchall()
            rel = {str(r["persona_id"]): {
                "intimacy": float(r["intimacy"]), "trust": float(r["trust"]),
                "open_questions": _loads(r["open_questions"]),
                "self_narrative": str(r["self_narrative"] or ""),
                "updated_at": int(r["updated_at"] or 0)} for r in rel_rows}
        return {"episodic": epi, "semantic": sem, "relational": rel}

    def restore_all(self, data: dict[str, Any]) -> dict[str, int]:
        """整库直插（完整回退用）：清空 episodic/semantic 后按导出行恢复。

        绕过敏感过滤与摘要链（快照内容是已过滤的成品）；embedding 按**导出文本**
        重算（维度跟恢复端后端走）；保留原 ts/account/persona/team/env 归属字段；
        行 id 由新库自排（旧 id 不恢复，审计引用以 restore 动作本身为准）。
        relational 按人格逐行恢复；**兼容旧快照**的扁平单行格式（视为 _default）。
        memory_audit **不清**——审计链必须保留，回退动作本身也要留痕。
        """
        epi = data.get("episodic") or []
        sem = data.get("semantic") or []
        with self._lock:
            self._db.execute("DELETE FROM episodic")
            self._db.execute("DELETE FROM semantic")
            for r in epi:
                summary = str(r.get("summary") or "")
                detail = str(r.get("detail") or "")
                vec = self._embed(f"{summary} {detail}".strip())
                self._db.execute(
                    "INSERT INTO episodic(ts, session_id, profile, summary, detail, emotion,"
                    " salience, shareable, sensitive, archived, account_id, persona_id,"
                    " team_id, env, embedding) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (int(r["ts"]), str(r.get("session_id") or "restored"),
                     str(r.get("profile") or "private"), summary, detail,
                     str(r.get("emotion") or ""), float(r.get("salience") or 0.5),
                     int(bool(r.get("shareable"))), int(bool(r.get("sensitive"))),
                     int(bool(r.get("archived"))), str(r.get("account_id") or LOCAL_ACCOUNT),
                     str(r.get("persona_id") or DEFAULT_PERSONA),
                     str(r.get("team_id") or DEFAULT_TEAM),
                     str(r.get("env") if r.get("env") in ENV_LEVELS else DEFAULT_ENV),
                     vec.tobytes()))
            for r in sem:
                subj, pred, obj = str(r["subject"]), str(r["predicate"]), str(r["object"])
                vec = self._embed(f"{subj} {pred} {obj}")
                self._db.execute(
                    'INSERT INTO semantic(subject, predicate, "object", confidence,'
                    " first_seen, last_seen, evidence, shareable, account_id, persona_id,"
                    " team_id, env, embedding) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (subj, pred, obj, float(r.get("confidence") or 0.6),
                     int(r.get("first_seen") or 0), int(r.get("last_seen") or 0),
                     str(r.get("evidence") or ""), int(bool(r.get("shareable"))),
                     str(r.get("account_id") or LOCAL_ACCOUNT),
                     str(r.get("persona_id") or DEFAULT_PERSONA),
                     str(r.get("team_id") or DEFAULT_TEAM),
                     str(r.get("env") if r.get("env") in ENV_LEVELS else DEFAULT_ENV),
                     vec.tobytes()))
            rel = data.get("relational") or {}
            if rel:
                # v2 嵌套格式 {persona_id: state}；旧快照扁平 dict（无 persona 键、
                # 值是标量）兼容为 _default 一行——判断依据：值不是 dict。
                rel_rows = (rel.items() if all(isinstance(v, dict) for v in rel.values())
                            else [(DEFAULT_PERSONA, rel)])
                for pid, state in rel_rows:
                    self._ensure_relational_row(str(pid))
                    self._db.execute(
                        "UPDATE relational SET intimacy=?, trust=?, open_questions=?,"
                        " self_narrative=?, updated_at=? WHERE persona_id=?",
                        (float(state.get("intimacy") or 0.1),
                         float(state.get("trust") or 0.5),
                         _dumps(list(state.get("open_questions") or [])),
                         str(state.get("self_narrative") or ""),
                         int(state.get("updated_at") or 0), str(pid)))
            self._db.commit()
            self._invalidate()
        self._audit("restore", None, None, f"rows={len(epi)}+{len(sem)}", "admin", self._ts(None))
        return {"episodic": len(epi), "semantic": len(sem)}

    def archive_today_to_yesterday(self, now: int | None = None) -> dict[str, int]:
        """每日归档：today → yesterday 固化（流转律：今天→昨天，单向）。

        semantic：同键 (S,P,O,persona,team) upsert 到 yesterday 档（最新值覆盖）。
        episodic：以上次 archive 审计水位为界**增量复制**（episodic 无业务键，
        全量复制会无限膨胀；水位取自 _audit 链，天然随归档推进）。
        幂等：重复执行无副作用——水位不前进就没有新行；semantic 同值覆盖。
        tomorrow 沙箱档永不参与归档（流转律 1：明天 →审核→ 今天 →归档→ 昨天）。
        """
        now = self._ts(now)
        with self._lock:
            wm_row = self._db.execute(
                "SELECT ts FROM memory_audit WHERE action='archive'"
                " AND reason='today_to_yesterday' ORDER BY id DESC LIMIT 1").fetchone()
            watermark = int(wm_row["ts"]) if wm_row else 0
            # episodic：水位增量复制（embedding 同库同维度，原样复制字节）
            ep_rows = self._db.execute(
                "SELECT ts, session_id, profile, summary, detail, emotion, salience,"
                " shareable, sensitive, archived, account_id, persona_id, team_id, embedding"
                " FROM episodic WHERE env='today' AND ts>?", (watermark,)).fetchall()
            for r in ep_rows:
                self._db.execute(
                    "INSERT INTO episodic(ts, session_id, profile, summary, detail, emotion,"
                    " salience, shareable, sensitive, archived, account_id, persona_id,"
                    " team_id, env, embedding) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'yesterday',?)",
                    (int(r["ts"]), str(r["session_id"]), str(r["profile"]),
                     str(r["summary"]), str(r["detail"] or ""), str(r["emotion"] or ""),
                     float(r["salience"]), int(r["shareable"]), int(r["sensitive"]),
                     int(r["archived"]), str(r["account_id"]), str(r["persona_id"]),
                     str(r["team_id"]), r["embedding"]))
            # semantic：同键 upsert 到 yesterday 档
            sem_rows = self._db.execute(
                'SELECT subject, predicate, "object", confidence, first_seen, last_seen,'
                " evidence, shareable, account_id, persona_id, team_id, embedding"
                " FROM semantic WHERE env='today'").fetchall()
            for r in sem_rows:
                self._db.execute(
                    'INSERT INTO semantic(subject, predicate, "object", confidence,'
                    " first_seen, last_seen, evidence, shareable, account_id, persona_id,"
                    " team_id, env, embedding) VALUES (?,?,?,?,?,?,?,?,?,?,?,'yesterday',?)"
                    ' ON CONFLICT(subject, predicate, "object", persona_id, team_id, env)'
                    " DO UPDATE SET confidence=excluded.confidence,"
                    " last_seen=excluded.last_seen, evidence=excluded.evidence,"
                    " embedding=excluded.embedding",
                    (str(r["subject"]), str(r["predicate"]), str(r["object"]),
                     float(r["confidence"]), int(r["first_seen"]), int(r["last_seen"]),
                     str(r["evidence"] or ""), int(r["shareable"]), str(r["account_id"]),
                     str(r["persona_id"]), str(r["team_id"]), r["embedding"]))
            self._db.commit()
            self._invalidate()
        self._audit("archive", None, None, "today_to_yesterday", "system", now)
        return {"episodic": len(ep_rows), "semantic": len(sem_rows),
                "watermark": watermark, "archived_at": now}

    def relational(self, persona_id: str | None = None) -> dict[str, Any]:
        """读关系记忆（intimacy/trust/自我叙事）。``persona_id`` 分档：每人格
        一行，None=_default（旧行为，单机无感）。行不存在返回默认值（不自动建）。"""
        pid = str(persona_id) if persona_id else DEFAULT_PERSONA
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM relational WHERE persona_id=?", (pid,)).fetchone()
        if row is None:
            return {"intimacy": 0.1, "trust": 0.5, "open_questions": [],
                    "self_narrative": "", "updated_at": 0}
        return {"intimacy": float(row["intimacy"]), "trust": float(row["trust"]),
                "open_questions": _loads(row["open_questions"]),
                "self_narrative": str(row["self_narrative"] or ""),
                "updated_at": int(row["updated_at"] or 0)}

    # ------------------------------------------------------------ 遗忘
    def apply_decay(self, now: int | None = None,
                    factor: float = DEFAULT_DECAY_FACTOR) -> int:
        """时间衰减：salience ×= factor^距上次衰减的天数。返回受影响行数。

        只调 salience，**不删**；低于 MIN_RETRIEVABLE_SALIENCE 的自然退出检索集。
        """
        now = self._ts(now)
        last = self._last_audit_ts("update", "decay")
        days = 1 if last is None else max(1, int(round((now - last) / MS_PER_DAY)))
        scale = float(factor) ** days
        with self._lock:
            cur = self._db.execute(
                "UPDATE episodic SET salience = salience * ?"
                " WHERE archived=0 AND salience>=?", (scale, MIN_RETRIEVABLE_SALIENCE))
            self._db.commit()
        self._invalidate()
        self._audit("update", "episodic", None, "decay", "reflect_loop", now)
        return int(cur.rowcount or 0)

    def expire_sensitive(self, now: int | None = None, days: int | None = None) -> int:
        """敏感记忆到期删除（retention_days.sensitive，persona 里配置）。"""
        now = self._ts(now)
        cutoff = now - (30 if days is None else int(days)) * MS_PER_DAY
        with self._lock:
            rows = self._db.execute(
                "SELECT id FROM episodic WHERE sensitive=1 AND ts<?", (cutoff,)).fetchall()
            if rows:
                self._db.executemany("DELETE FROM episodic WHERE id=?", [(r["id"],) for r in rows])
                self._db.commit()
        self._invalidate()
        for r in rows:
            self._audit("delete", "episodic", int(r["id"]), "sensitive_expired", "policy", now)
        return len(rows)

    def enforce_capacity(self, cap: int | None = None) -> int:
        """容量上限：超了把最旧的（按 salience、ts 升序）**归档**而不是删除。"""
        cap = self._capacity if cap is None else int(cap)
        now = self._ts(None)
        with self._lock:
            total = int(self._db.execute(
                "SELECT COUNT(*) FROM episodic WHERE archived=0").fetchone()[0])
            excess = total - cap
            if excess <= 0:
                return 0
            rows = self._db.execute(
                "SELECT id FROM episodic WHERE archived=0"
                " ORDER BY salience ASC, ts ASC LIMIT ?", (excess,)).fetchall()
            self._db.executemany("UPDATE episodic SET archived=1 WHERE id=?",
                                 [(r["id"],) for r in rows])
            self._db.commit()
        self._invalidate()
        for r in rows:
            self._audit("update", "episodic", int(r["id"]), "capacity_archive", "policy", now)
        return len(rows)

    def delete(self, table: str, row_id: int, *, actor: str = "user",
               ts: int | None = None) -> bool:
        """手动删除。删完它"不记得"，但 audit 留痕（设计文档 §8.1）。"""
        if table not in ("episodic", "semantic"):
            raise ValueError(f"不可删除的表: {table!r}")
        ts = self._ts(ts)
        with self._lock:
            cur = self._db.execute(f"DELETE FROM {table} WHERE id=?", (row_id,))
            self._db.commit()
            gone = bool(cur.rowcount)
        if gone:
            self._invalidate()
            self._audit("delete", table, row_id, "user_request", actor, ts)
        return gone

    # ------------------------------------------------------------ 审计 / 统计
    def audit_log(self, limit: int = 50, since: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory_audit" + (" WHERE ts>=?" if since is not None else "")
        sql += " ORDER BY id DESC LIMIT ?"
        args = (since, limit) if since is not None else (limit,)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            ep = int(self._db.execute("SELECT COUNT(*) FROM episodic").fetchone()[0])
            ar = int(self._db.execute(
                "SELECT COUNT(*) FROM episodic WHERE archived=1").fetchone()[0])
            sem = int(self._db.execute("SELECT COUNT(*) FROM semantic").fetchone()[0])
            rejects = int(self._db.execute(
                "SELECT COUNT(*) FROM memory_audit WHERE action='reject'").fetchone()[0])
            # v1.5 身份地基：按来源账户分桶计数（{account_id: 条数}），单机恒 {'local': N}
            acct = {
                "episodic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT account_id, COUNT(*) FROM episodic GROUP BY account_id")},
                "semantic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT account_id, COUNT(*) FROM semantic GROUP BY account_id")},
            }
            # 多人格地基：按归属人格分桶计数（{persona_id: 条数}），单机恒 {'_default': N}
            by_persona = {
                "episodic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT persona_id, COUNT(*) FROM episodic GROUP BY persona_id")},
                "semantic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT persona_id, COUNT(*) FROM semantic GROUP BY persona_id")},
            }
            # 团队地基：按团队分桶计数（{team_id: 条数}），单机恒 {'_default': N}
            by_team = {
                "episodic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT team_id, COUNT(*) FROM episodic GROUP BY team_id")},
                "semantic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT team_id, COUNT(*) FROM semantic GROUP BY team_id")},
            }
            # 三备份容灾：按环境档位分桶计数（{env: 条数}），单机恒 {'today': N}
            by_env = {
                "episodic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT env, COUNT(*) FROM episodic GROUP BY env")},
                "semantic": {str(r[0]): int(r[1]) for r in self._db.execute(
                    "SELECT env, COUNT(*) FROM semantic GROUP BY env")},
            }
        return {"episodic": ep, "archived": ar, "semantic": sem,
                "rejected_writes": rejects, "path": self._path,
                "never_remember": list(self._sensitive.extra_keywords),
                "by_account": acct, "by_persona": by_persona, "by_team": by_team,
                "by_env": by_env}

    def list_memories(self, *, kind: str = "all", since: int | None = None,
                      limit: int = 50, profile: str | None = None,
                      include_archived: bool = False,
                      account_id: str | None = None,
                      persona_id: str | None = None,
                      team_id: str | None = None,
                      env: str | None = None) -> list[dict[str, Any]]:
        """列出记忆（管理 CLI 用，设计文档 §8.1 第 3 问："它记住了什么我不知道的"）。

        与 ``recall()`` 的区别：recall 是给模型看的、按相关度取；这里是给人看的、
        按时间倒序列全量。**不过滤 shareable**——管理员有权看到全部内容。

        ``account_id``：v2.0 记忆隔离。传了则只列该账户的记忆（user 视角）；
        None 则列全部（admin 视角）。由服务层按当前身份注入。
        ``persona_id``：多人格隔离。传了则只列该人格的记忆；None 则列全部。
        ``team_id``：团队隔离。传了则只列该团队的共享记忆；None 则不限。
        ``env``：三备份容灾档位过滤。传了只列该档位；None 则全档位（管理视图）。
        """
        since_ms = None if since is None else int(since)
        out: list[dict[str, Any]] = []
        with self._lock:
            if kind in ("all", "episodic"):
                sql = ("SELECT id, ts, profile, summary, emotion, salience, shareable,"
                       " archived, account_id, persona_id, team_id, env FROM episodic WHERE 1=1")
                args: list[Any] = []
                if not include_archived:
                    sql += " AND archived=0"
                if since_ms is not None:
                    sql += " AND ts>=?"; args.append(since_ms)
                if profile is not None:
                    sql += " AND profile=?"; args.append(profile)
                if account_id is not None:
                    sql += " AND account_id=?"; args.append(account_id)
                if persona_id is not None:
                    sql += " AND persona_id=?"; args.append(persona_id)
                if team_id is not None:
                    sql += " AND team_id=?"; args.append(team_id)
                if env is not None:
                    sql += " AND env=?"; args.append(env)
                for r in self._db.execute(sql, args).fetchall():
                    out.append({"kind": "episodic", "id": int(r["id"]), "ts": int(r["ts"]),
                                "profile": str(r["profile"]), "text": str(r["summary"]),
                                "emotion": str(r["emotion"] or ""),
                                "salience": float(r["salience"]),
                                "shareable": bool(r["shareable"]),
                                "archived": bool(r["archived"]),
                                "account_id": str(r["account_id"] if "account_id"
                                                  in r.keys() else LOCAL_ACCOUNT),
                                "persona_id": str(r["persona_id"] if "persona_id"
                                                  in r.keys() else DEFAULT_PERSONA),
                                "team_id": str(r["team_id"] if "team_id"
                                               in r.keys() else DEFAULT_TEAM),
                                "env": str(r["env"] if "env" in r.keys() else DEFAULT_ENV)})
            if kind in ("all", "semantic"):
                sql = ("SELECT id, subject, predicate, \"object\", confidence, shareable,"
                       " first_seen, last_seen, account_id, persona_id, team_id, env"
                       " FROM semantic WHERE 1=1")
                args = []
                if since_ms is not None:
                    sql += " AND last_seen>=?"; args.append(since_ms)
                if account_id is not None:
                    sql += " AND account_id=?"; args.append(account_id)
                if persona_id is not None:
                    sql += " AND persona_id=?"; args.append(persona_id)
                if team_id is not None:
                    sql += " AND team_id=?"; args.append(team_id)
                if env is not None:
                    sql += " AND env=?"; args.append(env)
                for r in self._db.execute(sql, args).fetchall():
                    out.append({"kind": "semantic", "id": int(r["id"]),
                                "ts": int(r["last_seen"]),
                                "first_seen": int(r["first_seen"]), "profile": "",
                                "text": f"{r['subject']} {r['predicate']} {r['object']}".strip(),
                                "emotion": "",
                                "confidence": float(r["confidence"]),
                                "shareable": bool(r["shareable"]), "archived": False,
                                "account_id": str(r["account_id"] if "account_id"
                                                  in r.keys() else LOCAL_ACCOUNT),
                                "persona_id": str(r["persona_id"] if "persona_id"
                                                  in r.keys() else DEFAULT_PERSONA),
                                "team_id": str(r["team_id"] if "team_id"
                                               in r.keys() else DEFAULT_TEAM),
                                "env": str(r["env"] if "env" in r.keys() else DEFAULT_ENV)})
        out.sort(key=lambda d: d["ts"], reverse=True)
        return out[: max(1, int(limit))]

    def get_memory(self, kind: str, row_id: int) -> dict[str, Any] | None:
        """取单条记忆的完整字段（管理 CLI ``memory show`` 用）。"""
        if kind not in ("episodic", "semantic"):
            raise ValueError(f"不支持的记忆类型: {kind!r}")
        with self._lock:
            row = self._db.execute(
                f"SELECT * FROM {kind} WHERE id=?", (int(row_id),)).fetchone()
        return dict(row) if row is not None else None

    # ------------------------------------------------------------ 内部
    def _ts(self, ts: int | None) -> int:
        return int(self._clock() * 1000) if ts is None else int(ts)

    def _ensure_relational(self) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO relational(persona_id, intimacy, trust,"
            " open_questions, self_narrative, updated_at)"
            " VALUES ('_default', 0.1, 0.5, '[]', '', 0)")

    def _migrate_relational_persona(self) -> None:
        """多人格叙事分档：老 relational 表（单行 id=1 CHECK）重建为按 persona_id
        分行（幂等）。

        SQLite 无法去掉 CHECK(id=1) 约束，只能**建新表搬数据**：检测旧形态的
        依据是 persona_id 列不存在。搬数据时旧行归属 '_default'（单机既有
        关系状态天然归属旧单人格，单机无感）。

        踩坑记录：RENAMES 后不能靠 ``executescript(_SCHEMA)`` 建新表——
        ``CREATE TABLE IF NOT EXISTS relational`` 见名即跳（旧表刚被改名，
        名字空缺，但 IF NOT EXISTS 判断的是「建表语句能否执行」？不——
        真正原因：executescript 之前 RENAME 已把旧表挪走，IF NOT EXISTS
        应能建出。实测 no-op 的根因是同一次连接里 DDL 缓存/事务语义），
        故这里**显式写建表语句**，与 _SCHEMA 的 relational 段保持一致。
        """
        cols = {r["name"] for r in self._db.execute(
            "PRAGMA table_info(relational)").fetchall()}
        if "persona_id" in cols:
            return
        rows = self._db.execute(
            "SELECT intimacy, trust, open_questions, self_narrative, updated_at"
            " FROM relational").fetchall()
        self._db.execute("DROP TABLE relational")
        self._db.execute(
            "CREATE TABLE relational ("
            " id INTEGER PRIMARY KEY,"
            " persona_id TEXT NOT NULL DEFAULT '_default' UNIQUE,"
            " intimacy REAL DEFAULT 0.1,"
            " trust REAL DEFAULT 0.5,"
            " open_questions TEXT,"
            " self_narrative TEXT,"
            " updated_at INTEGER)")
        for r in rows:
            self._db.execute(
                "INSERT INTO relational(persona_id, intimacy, trust,"
                " open_questions, self_narrative, updated_at)"
                " VALUES ('_default', ?, ?, ?, ?, ?)",
                (r["intimacy"], r["trust"], r["open_questions"],
                 r["self_narrative"], r["updated_at"]))
        # _default 行由搬入数据提供；若旧表为空，补一行默认
        self._ensure_relational()

    def _migrate_account_columns(self) -> None:
        """v1.5 身份地基：给老库补 account_id 列（幂等）。

        新库由 _SCHEMA 直接建出带列的表；这里只对**已存在但缺列**的老库补列，
        老行回填 'local'（单机既有数据的天然归属）。SQLite 不支持 IF NOT EXISTS
        加列，故先查 PRAGMA 再决定是否 ALTER，重复执行无副作用。
        """
        for table in ("episodic", "semantic"):
            cols = {r["name"] for r in self._db.execute(
                f"PRAGMA table_info({table})").fetchall()}
            if "account_id" not in cols:
                self._db.execute(
                    f"ALTER TABLE {table} ADD COLUMN account_id"
                    f" TEXT NOT NULL DEFAULT '{LOCAL_ACCOUNT}'")

    def _migrate_persona_columns(self) -> None:
        """多人格地基：给老库补 persona_id 列 + 重建 SPO 唯一索引（幂等）。

        老行回填 '_default'——单机既有数据天然归属旧单人格，与「从没建过
        多档案时回退 DEFAULT_PATH」对齐，单机无感。

        唯一索引：老库若还挂着三列唯一索引 ``idx_semantic_spo``，会与「同 SPO
        不同 persona 共存」冲突，这里 drop。四列索引 ``idx_semantic_spo_persona``
        由本函数在补列后建出（IF NOT EXISTS 幂等；_SCHEMA 不建索引，因为老库
        executescript 阶段还没有 persona_id 列，引用会报 no such column）。
        SQLite 的 ALTER 不能改索引，但 DROP/CREATE INDEX 幂等，重复执行无副作用。
        """
        for table in ("episodic", "semantic"):
            cols = {r["name"] for r in self._db.execute(
                f"PRAGMA table_info({table})").fetchall()}
            if "persona_id" not in cols:
                self._db.execute(
                    f"ALTER TABLE {table} ADD COLUMN persona_id"
                    f" TEXT NOT NULL DEFAULT '{DEFAULT_PERSONA}'")
        idx = {r["name"] for r in self._db.execute(
            "PRAGMA index_list(semantic)").fetchall()}
        if "idx_semantic_spo" in idx:
            self._db.execute("DROP INDEX IF EXISTS idx_semantic_spo")
        # 只在没有更宽索引时建四列：team/env 迁移随后会把唯一键扩到五/六列，
        # 这里若强行重建四列，含「同 SPO 不同 team/env」的库会直接 IntegrityError，
        # 导致每次启动 _mem() 抛错、/health 恒 500（2026-11-09 实测）。
        self._ensure_semantic_index(
            "idx_semantic_spo_persona",
            'subject, predicate, "object", persona_id',
            wider=("idx_semantic_spo_persona_team",
                   "idx_semantic_spo_persona_team_env"))

    def _migrate_team_columns(self) -> None:
        """团队地基：给老库补 team_id 列 + 重建 SPO 唯一索引（幂等）。

        老行回填 '_default'（无团队）——单机既有数据天然不入任何团队，与
        「从没建过团队时回退无团队」对齐，单机无感。team_id 是独立第三维度：
        与 persona_id（私密归属）、shareable（对公众曝光）正交。

        唯一索引：上一轮多人格建的四列索引 ``idx_semantic_spo_persona`` 会被
        「同 SPO 同 persona 不同 team 共存」撑破，这里 drop；五列唯一索引
        ``idx_semantic_spo_persona_team`` 由本函数在补列后建出（IF NOT EXISTS
        幂等；_SCHEMA 不建索引，理由同上——老库 executescript 阶段无此列）。
        """
        for table in ("episodic", "semantic"):
            cols = {r["name"] for r in self._db.execute(
                f"PRAGMA table_info({table})").fetchall()}
            if "team_id" not in cols:
                self._db.execute(
                    f"ALTER TABLE {table} ADD COLUMN team_id"
                    f" TEXT NOT NULL DEFAULT '{DEFAULT_TEAM}'")
        idx = {r["name"] for r in self._db.execute(
            "PRAGMA index_list(semantic)").fetchall()}
        if "idx_semantic_spo_persona" in idx:
            self._db.execute("DROP INDEX IF EXISTS idx_semantic_spo_persona")
        self._ensure_semantic_index(
            "idx_semantic_spo_persona_team",
            'subject, predicate, "object", persona_id, team_id',
            wider=("idx_semantic_spo_persona_team_env",))

    def _migrate_env_columns(self) -> None:
        """三备份容灾：给老库补 env 列（幂等）。

        老行回填 'today'——既有数据天然属于活动档（真实发生过的经历），
        单机无感。与 account_id/persona_id/team_id 同款迁移模式：
        SQLite 不支持 IF NOT EXISTS 加列，先查 PRAGMA 再 ALTER。
        注意沿用既有教训：涉及新列的索引不在 _SCHEMA 建（老库
        executescript 阶段没有该列），在本函数补列后建。
        """
        for table in ("episodic", "semantic"):
            cols = {r["name"] for r in self._db.execute(
                f"PRAGMA table_info({table})").fetchall()}
            if "env" not in cols:
                self._db.execute(
                    f"ALTER TABLE {table} ADD COLUMN env"
                    f" TEXT NOT NULL DEFAULT '{DEFAULT_ENV}'")
        # 同 SPO 跨 env 共存（今天的经历与明天沙箱里的变体是两行）——
        # 唯一索引从五列扩为六列。旧五列索引会被「同 SPO 同 persona 同 team
        # 不同 env」撑破，drop 后建六列（DROP/CREATE 幂等）。
        idx = {r["name"] for r in self._db.execute(
            "PRAGMA index_list(semantic)").fetchall()}
        if "idx_semantic_spo_persona_team" in idx:
            self._db.execute("DROP INDEX IF EXISTS idx_semantic_spo_persona_team")
        # 先清完全重复行再建唯一索引。唯一索引一旦缺席（如上次迁移失败），
        # 归档路径的 ON CONFLICT 就失去去重能力，重复行会越积越多，
        # 之后任何一次重建索引都必然失败——2026-11-09 的库就是这样卡死的。
        dropped = self._dedupe_semantic()
        if dropped:
            log.warning("semantic 清理完全重复行 %d 条（唯一索引重建前的兜底）", dropped)
        self._ensure_semantic_index(
            "idx_semantic_spo_persona_team_env",
            'subject, predicate, "object", persona_id, team_id, env')

    def _dedupe_semantic(self) -> int:
        """删除六列完全重复的 semantic 行，保留 id 最大的一行（最近写入）。"""
        cur = self._db.execute(
            "DELETE FROM semantic WHERE id NOT IN ("
            '  SELECT MAX(id) FROM semantic GROUP BY subject, predicate, "object",'
            " persona_id, team_id, env)")
        return int(cur.rowcount or 0)

    def _ensure_semantic_index(self, name: str, cols: str,
                               wider: tuple[str, ...] = ()) -> None:
        """建唯一索引；已被更宽索引覆盖时跳过，建不成也只告警不阻断启动。

        `wider` 是比本索引更宽的同类索引名：它们存在时本索引不可能再建出来
        （同一组行在窄键上必然重复），也不该建——宽索引已经是更严格的约束。
        索引建失败不能拖垮 `MemoryStore.__init__`：一旦这里抛错，`_mem()`
        每次调用都会异常，/health 与全部记忆接口恒 500。
        """
        idx = {r["name"] for r in self._db.execute(
            "PRAGMA index_list(semantic)").fetchall()}
        if name in idx or any(w in idx for w in wider):
            return
        try:
            self._db.execute(
                f'CREATE UNIQUE INDEX IF NOT EXISTS {name} ON semantic({cols})')
        except sqlite3.IntegrityError as e:
            log.warning("唯一索引 %s 建失败（存在重复行，已跳过）：%s", name, e)

    def _audit(self, action: str, table: str | None, row_id: int | None,
               reason: str, actor: str, ts: int) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO memory_audit(ts, action, table_name, row_id, reason, actor)"
                " VALUES (?,?,?,?,?,?)", (ts, action, table, row_id, reason, actor))
            self._db.commit()

    def _last_audit_ts(self, action: str, reason: str) -> int | None:
        with self._lock:
            row = self._db.execute(
                "SELECT ts FROM memory_audit WHERE action=? AND reason=?"
                " ORDER BY id DESC LIMIT 1", (action, reason)).fetchone()
        return int(row["ts"]) if row else None

    def _invalidate(self) -> None:
        self._cache = None

    def _load_cache(self) -> dict[str, Any]:
        """懒加载可检索集（含向量矩阵）。写操作后失效重建。"""
        if self._cache is not None:
            return self._cache
        with self._lock:
            eps = self._db.execute(
                "SELECT id, ts, summary, detail, salience, shareable, persona_id, team_id, env,"
                " embedding FROM episodic WHERE archived=0 AND salience>=?",
                (MIN_RETRIEVABLE_SALIENCE,)).fetchall()
            sems = self._db.execute(
                "SELECT id, last_seen AS ts, subject, predicate, \"object\" AS obj, confidence,"
                " shareable, persona_id, team_id, env, embedding FROM semantic WHERE confidence>=?"
                , (MIN_PROMPT_CONFIDENCE,)
            ).fetchall()

        kinds: list[str] = []
        ids: list[int] = []
        tss: list[int] = []
        sal: list[float] = []
        conf: list[float] = []
        share: list[bool] = []
        pids: list[str] = []
        tids: list[str] = []
        envs: list[str] = []
        texts: list[str] = []
        vecs: list[np.ndarray] = []
        for r in eps:
            kinds.append("episodic"); ids.append(int(r["id"])); tss.append(int(r["ts"]))
            sal.append(float(r["salience"])); conf.append(1.0)
            share.append(bool(r["shareable"]))
            pids.append(str(r["persona_id"] if "persona_id" in r.keys() else DEFAULT_PERSONA))
            tids.append(str(r["team_id"] if "team_id" in r.keys() else DEFAULT_TEAM))
            envs.append(str(r["env"] if "env" in r.keys() else DEFAULT_ENV))
            texts.append(str(r["summary"]))
            vecs.append(_to_vec(r["embedding"], self._embedder.dim))
        for r in sems:
            kinds.append("semantic"); ids.append(int(r["id"])); tss.append(int(r["ts"]))
            sal.append(1.0); conf.append(float(r["confidence"]))
            share.append(bool(r["shareable"]))
            pids.append(str(r["persona_id"] if "persona_id" in r.keys() else DEFAULT_PERSONA))
            tids.append(str(r["team_id"] if "team_id" in r.keys() else DEFAULT_TEAM))
            envs.append(str(r["env"] if "env" in r.keys() else DEFAULT_ENV))
            texts.append(f'{r["subject"]}{r["predicate"]}{r["obj"]}')
            vecs.append(_to_vec(r["embedding"], self._embedder.dim))

        n = len(ids)
        self._cache = {
            "kinds": kinds, "ids": np.asarray(ids, dtype="int64"),
            "ts": np.asarray(tss, dtype="int64"),
            "salience": np.asarray(sal, dtype="float32"),
            "confidence": np.asarray(conf, dtype="float32"),
            "shareable": np.asarray(share, dtype=bool),
            "persona_id": pids,
            "team_id": tids,
            "env": np.array(envs, dtype=object),
            "texts": texts,
            "mat": (np.vstack(vecs) if n
                    else np.zeros((0, self._embedder.dim), dtype="float32")),
        }
        return self._cache


# ---------------------------------------------------------------- 工具
def _to_vec(blob: Any, dim: int = EMBED_DIM) -> np.ndarray:
    if not blob:
        return np.zeros(dim, dtype="float32")
    return np.frombuffer(blob, dtype="float32").astype("float32")


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _clip(text: str, width: int) -> str:
    t = _collapse(text)
    return t if len(t) <= width else t[:width] + "…"


def _summarize(user: str, reply: str, width: int = 40) -> str:
    """启发式摘要（真正的 LLM 摘要属于离线反思，见模块 docstring 的降级说明）。"""
    u, r = _clip(user, width), _clip(reply, width)
    if u and r:
        return f"用户说「{u}」，我答「{r}」"
    return f"用户说「{u}」" if u else (f"我答「{r}」" if r else "")


def _guess_emotion(text: str) -> str:
    t = text or ""
    if any(k in t for k in ("烦", "累", "讨厌", "难受", "生气")):
        return "negative"
    if any(k in t for k in ("谢谢", "喜欢", "开心", "太好了")):
        return "positive"
    if "?" in t or "？" in t or "吗" in t:
        return "curious"
    if "!" in t or "！" in t:
        return "excited"
    return "neutral"


def _bump_confidence(old: float, incoming: float) -> float:
    """置信度门槛（§4.3 第 3 步）：单次 0.6 / 二次一致 0.8 / 明确确认 1.0。"""
    if incoming >= 0.99:
        return 1.0
    if old >= 0.6:
        return 0.8
    return max(old, 0.6, min(incoming, 0.8))


def _render(episodes: tuple[RecallItem, ...], facts: tuple[RecallItem, ...],
            rel: dict[str, Any], token_budget: int) -> tuple[str, bool]:
    """拼成注入 prompt 的段落，硬上限 token_budget（超了优先砍记忆，见 §6.2）。"""
    lines: list[str] = []
    if episodes:
        lines.append("【你记得的事】")
        lines.extend(f"- {e.text}" for e in episodes)
    if facts:
        lines.append("【你知道的事实】")
        lines.extend(f"- {f.text}（置信度 {f.confidence:.1f}）" for f in facts)
    if rel:
        lines.append("【你和对方的关系】")
        lines.append(f"- 亲密度 {rel.get('intimacy', 0):.2f}；信任 {rel.get('trust', 0):.2f}")
        if rel.get("open_questions"):
            lines.append("- 还没聊完的事：" + "；".join(str(q) for q in rel["open_questions"]))
        if rel.get("self_narrative"):
            lines.append("- 我对自己的理解：" + _clip(str(rel["self_narrative"]), 120))
    if not lines:
        return "", False

    budget = max(1, int(token_budget))
    kept: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        cost = _est_tokens(line)
        if used + cost > budget:
            truncated = True
            break
        kept.append(line)
        used += cost
    return "\n".join(kept), truncated


def _est_tokens(text: str) -> int:
    """粗估 token：中英混排按 2 字符 ≈ 1 token。只用于预算裁剪，不追求精确。"""
    return max(1, (len(text) + 1) // 2)


def _dumps(obj: Any) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)


def _loads(raw: Any) -> list[str]:
    if not raw:
        return []
    import json
    try:
        v = json.loads(raw)
        return [str(x) for x in v] if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []
