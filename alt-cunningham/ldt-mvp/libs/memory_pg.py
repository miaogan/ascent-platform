"""记忆系统 · PostgreSQL 后端（完整版）

完整实现 MemoryStore 接口，把 SQLite 后端迁到 PostgreSQL。

设计原则
--------
* **API 完全兼容**：所有公开方法与 MemoryStore 一致
* **线程安全**：psycopg2 连接非线程安全，加锁
* **回退链**：调用方决定——PG 不可用时回退 SQLite 版 MemoryStore
* **缓存**：recall 用的向量矩阵缓存与 SQLite 版同思路（_load_cache）
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

import numpy as np
import psycopg2
import psycopg2.extras

from libs.memory import (
    DEFAULT_CAPACITY,
    DEFAULT_DECAY_FACTOR,
    DEFAULT_ENV,
    DEFAULT_PERSONA,
    DEFAULT_RECENT_DAYS,
    DEFAULT_TEAM,
    DEFAULT_TOKEN_BUDGET,
    ENV_LEVELS,
    LOCAL_ACCOUNT,
    MIN_RETRIEVABLE_SALIENCE,
    MS_PER_DAY,
    RecallItem,
    RecallResult,
    SensitiveFilter,
    WriteResult,
    _dumps,
    _loads,
    _make_embedder,
    _render,
)
from libs.persona_pg import PGConfig, _connect


class MemoryPGError(Exception):
    """PostgreSQL 记忆后端错误。"""


class MemoryStorePG:
    """PostgreSQL 版 MemoryStore（完整实现）。"""

    def __init__(self, *, persona=None, embed_backend: str | None = None,
                 clock: Callable[[], float] = time.time,
                 capacity: int = DEFAULT_CAPACITY):
        self._embedder = _make_embedder(embed_backend)
        self._filter = SensitiveFilter.from_persona(persona) if persona else SensitiveFilter()
        self._clock = clock
        self._capacity = capacity
        self._pg_cfg = PGConfig.from_env()
        self._conn = _connect(self._pg_cfg)
        self._lock = threading.Lock()
        self._cache: dict[str, Any] | None = None
        self._path = f"pg://{self._pg_cfg.host}:{self._pg_cfg.port}/{self._pg_cfg.dbname}"
        self._migrate_env_columns()
        self._migrate_relational_persona()
        self._ensure_relational()
        self._check_embed_dim()

    def _migrate_env_columns(self) -> None:
        """三备份容灾：给老 PG 库补 env 列 + 扩唯一约束（幂等）。

        老行回填 'today'（既有经历天然属活动档）。唯一约束从五列
        (S,P,O,persona,team) 扩为六列（+env）——同 SPO 跨档位共存。
        PostgreSQL 的 ADD COLUMN IF NOT EXISTS 原生幂等，比 SQLite 省事。
        """
        with self._lock, self._cur() as cur:
            for table in ("episodic", "semantic"):
                cur.execute(
                    f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS env"
                    f" TEXT NOT NULL DEFAULT '{DEFAULT_ENV}'")
            # 老五列约束若在，drop（约束名由 initdb 生成，用 pg_constraint 反查）
            cur.execute(
                "SELECT conname FROM pg_constraint"
                " WHERE conrelid = 'semantic'::regclass AND contype = 'u'")
            for r in cur.fetchall():
                name = str(r["conname"])
                if name != "semantic_spo_env_key" and "subject_predicate_object" in name:
                    cur.execute(f'ALTER TABLE semantic DROP CONSTRAINT "{name}"')
            # 六列约束若已在（批1已迁过的库），跳过——ADD CONSTRAINT 不幂等，
            # 重复执行会 DuplicateTable 崩在构造期（PG 容器实测抓到的真 bug）
            cur.execute(
                "SELECT 1 FROM pg_constraint"
                " WHERE conname = 'semantic_spo_env_key'"
                " AND conrelid = 'semantic'::regclass")
            if cur.fetchone() is None:
                cur.execute(
                    "ALTER TABLE semantic ADD CONSTRAINT semantic_spo_env_key"
                    " UNIQUE (subject, predicate, object, persona_id, team_id, env)")
            # 索引：env 过滤加速
            cur.execute("CREATE INDEX IF NOT EXISTS idx_episodic_env ON episodic(env)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_semantic_env ON semantic(env)")
            self._conn.commit()

    # ================================================================ 工具
    def _embed(self, text: str) -> np.ndarray:
        return self._embedder.embed(text)

    @property
    def embed_dim(self) -> int:
        return self._embedder.dim

    def _cur(self):
        return self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    def _check_embed_dim(self) -> None:
        with self._lock, self._cur() as cur:
            cur.execute("SELECT value FROM memory_meta WHERE key='embed_dim'")
            row = cur.fetchone()
            if row:
                stored = int(row["value"])
                if stored != self.embed_dim:
                    raise MemoryPGError(
                        f"库内向量维度 {stored} ≠ 当前后端维度 {self.embed_dim}。")
            else:
                cur.execute(
                    "INSERT INTO memory_meta (key, value) VALUES ('embed_dim', %s)",
                    (str(self.embed_dim),))
                self._conn.commit()

    def _migrate_relational_persona(self) -> None:
        """多人格叙事分档：relational 加 persona_id 列 + 单行约束解除（幂等）。

        与 SQLite 不同，PG 原生 ADD COLUMN IF NOT EXISTS + DROP CONSTRAINT
        即可，无需重建表。老行回填 '_default'（单机既有关系状态天然归属旧单
        人格）。CHECK (id = 1) 约束按 pg_constraint 反查后 drop（约束名由
        initdb 生成，反查稳妥）；UNIQUE(persona_id) 约束若在则跳过。

        **id 也要 serial 化**：老库 id 是手工 INTEGER PRIMARY KEY（无默认值），
        单行时代永远手工插 id=1；分行后按 persona 插行，id 必须自增——否则
        _ensure_relational 的 INSERT 缺 id 直接 NotNullViolation（PG 容器
        实测踩到）。CREATE SEQUENCE + SET DEFAULT 幂等。
        """
        with self._lock, self._cur() as cur:
            cur.execute(
                "ALTER TABLE relational"
                " ADD COLUMN IF NOT EXISTS persona_id"
                f" TEXT NOT NULL DEFAULT '{DEFAULT_PERSONA}'")
            cur.execute(
                "SELECT conname FROM pg_constraint"
                " WHERE conrelid = 'relational'::regclass AND contype = 'c'")
            for r in cur.fetchall():
                cur.execute(f'ALTER TABLE relational DROP CONSTRAINT "{r["conname"]}"')
            cur.execute(
                "SELECT 1 FROM pg_constraint"
                " WHERE conrelid = 'relational'::regclass AND contype = 'u'"
                " AND pg_get_constraintdef(oid) LIKE '%persona_id%'")
            if cur.fetchone() is None:
                cur.execute(
                    "ALTER TABLE relational"
                    " ADD CONSTRAINT relational_persona_key UNIQUE (persona_id)")
            # id serial 化（老库无默认值；新库由 initdb BIGSERIAL 建出，此处 no-op）
            cur.execute(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name='relational' AND column_name='id'"
                " AND column_default LIKE 'nextval%'")
            if cur.fetchone() is None:
                cur.execute(
                    "CREATE SEQUENCE IF NOT EXISTS relational_id_seq"
                    " OWNED BY relational.id")
                cur.execute(
                    "ALTER TABLE relational ALTER COLUMN id"
                    " SET DEFAULT nextval('relational_id_seq')")
            self._conn.commit()

    def _ensure_relational(self) -> None:
        with self._lock, self._cur() as cur:
            cur.execute(
                "INSERT INTO relational (persona_id, intimacy, trust, open_questions, "
                "self_narrative, updated_at) VALUES (%s, 0.1, 0.5, '[]', '', 0) "
                "ON CONFLICT (persona_id) DO NOTHING", (DEFAULT_PERSONA,))
            self._conn.commit()

    def close(self) -> None:
        if self._conn:
            self._conn.close()

    def __enter__(self) -> "MemoryStorePG":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ================================================================ 写入
    def write_episode(self, *, session_id: str, profile: str = "private",
                      user_text: str = "", reply_text: str = "",
                      summary: str | None = None, detail: str | None = None,
                      emotion: str | None = None,
                      salience: float = 0.5, shareable: bool = False,
                      sensitive: bool = False,
                      account_id: str = LOCAL_ACCOUNT,
                      persona_id: str = DEFAULT_PERSONA,
                      team_id: str = DEFAULT_TEAM,
                      env: str = DEFAULT_ENV,
                      ts: int | None = None) -> WriteResult:
        """与 SQLite 版签名对齐（user_text/reply_text 进、内部做摘要）。

        背景：PG 版此前形参是 summary/detail，与 MemoryStore 接口的
        user_text/reply_text 不一致——业务层全部按 user_text/reply_text
        调用（_chat_impl/群聊/沙箱），PG 容器在跑时一写就 TypeError。
        ``summary``/``detail`` 保留为兼容别名：显式传 summary 时按旧语义用。
        """
        if summary is None:
            from libs.memory import _summarize, _clip
            summary = _summarize(user_text, reply_text)
            detail = user_text if detail is None else detail
            detail = _clip(str(detail), 200)
        else:
            summary = str(summary)
            if detail is None:
                detail = user_text or ""
        if not str(summary or "").strip():
            return WriteResult("rejected", "empty")
        if emotion is None:
            from libs.memory import _guess_emotion
            emotion = _guess_emotion(user_text or summary)
        hit = self._filter.check(summary + " " + detail)
        if hit.blocked:
            self._audit("reject", "episodic", None, hit.kind, "filter", self._ts(None))
            return WriteResult("rejected", hit.kind, None, tuple(hit.soft))

        ts = self._ts(ts)
        env_val = env if env in ENV_LEVELS else DEFAULT_ENV
        embedding = self._embed(summary + " " + detail)
        with self._lock, self._cur() as cur:
            cur.execute(
                """
                INSERT INTO episodic
                (ts, session_id, profile, summary, detail, emotion, salience,
                 shareable, sensitive, archived, account_id, persona_id, team_id, env, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (ts, session_id, profile, summary, detail, emotion,
                 float(salience), shareable, sensitive,
                 account_id, persona_id, team_id, env_val,
                 psycopg2.Binary(embedding.astype(np.float32).tobytes())),
            )
            row_id = int(cur.fetchone()["id"])
            self._conn.commit()
        self._invalidate()
        self._audit("write", "episodic", row_id, "", "dialogue", ts)
        return WriteResult("written", "", row_id, tuple(hit.soft))

    def add_fact(self, subject: str, predicate: str, obj: str, *,
                 confidence: float = 0.6, evidence: str = "",
                 shareable: bool = False, ts: int | None = None,
                 actor: str = "dialogue", account_id: str = LOCAL_ACCOUNT,
                 persona_id: str = DEFAULT_PERSONA,
                 team_id: str = DEFAULT_TEAM,
                 env: str = DEFAULT_ENV) -> WriteResult:
        hit = self._filter.check(f"{subject} {predicate} {obj}")
        if hit.blocked:
            self._audit("reject", "semantic", None, hit.kind, "filter", self._ts(None))
            return WriteResult("rejected", hit.kind, None, tuple(hit.soft))

        now = self._ts(ts)
        env_val = env if env in ENV_LEVELS else DEFAULT_ENV
        embedding = self._embed(f"{subject} {predicate} {obj}")
        with self._lock, self._cur() as cur:
            cur.execute(
                """
                INSERT INTO semantic
                (subject, predicate, object, confidence, first_seen, last_seen,
                 evidence, shareable, account_id, persona_id, team_id, env, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (subject, predicate, object, persona_id, team_id, env)
                DO UPDATE SET
                    last_seen = EXCLUDED.last_seen,
                    confidence = GREATEST(semantic.confidence, EXCLUDED.confidence),
                    evidence = EXCLUDED.evidence
                RETURNING id
                """,
                (subject, predicate, obj, float(confidence), now, now,
                 evidence, shareable, account_id, persona_id, team_id, env_val,
                 psycopg2.Binary(embedding.astype(np.float32).tobytes())),
            )
            row_id = int(cur.fetchone()["id"])
            self._conn.commit()
        self._invalidate()
        self._audit("write", "semantic", row_id, "", actor, now)
        return WriteResult("written", "", row_id, tuple(hit.soft))

    def _ensure_relational_row(self, pid: str) -> None:
        """确保某人格的关系行存在（upsert 语义的前提；调用方持锁+游标）。"""
        cur = self._cur()
        cur.execute(
            "INSERT INTO relational (persona_id, intimacy, trust, open_questions, "
            "self_narrative, updated_at) VALUES (%s, 0.1, 0.5, '[]', '', 0) "
            "ON CONFLICT (persona_id) DO NOTHING", (pid,))
        cur.close()

    def set_self_narrative(self, text: str, ts: int | None = None,
                           persona_id: str | None = None) -> WriteResult:
        """L3 自我叙事。``persona_id`` 分档语义与 SQLite 版一致（None=_default，
        无行先建默认行）。"""
        ts = self._ts(ts)
        pid = str(persona_id) if persona_id else DEFAULT_PERSONA
        with self._lock, self._cur() as cur:
            self._ensure_relational_row(pid)
            cur.execute(
                "UPDATE relational SET self_narrative=%s, updated_at=%s"
                " WHERE persona_id=%s", (text, ts, pid))
            self._conn.commit()
        self._audit("update", "relational", 1, "self_narrative", "reflect_loop", ts)
        return WriteResult("updated", "", 1)

    def set_relational(self, *, intimacy: float | None = None,
                       trust: float | None = None,
                       open_questions: list[str] | None = None,
                       ts: int | None = None,
                       persona_id: str | None = None) -> None:
        ts = self._ts(ts)
        pid = str(persona_id) if persona_id else DEFAULT_PERSONA
        row = self.relational(persona_id=pid)
        with self._lock, self._cur() as cur:
            self._ensure_relational_row(pid)
            cur.execute(
                "UPDATE relational SET intimacy=%s, trust=%s, open_questions=%s, "
                "updated_at=%s WHERE persona_id=%s",
                (row["intimacy"] if intimacy is None else float(intimacy),
                 row["trust"] if trust is None else float(trust),
                 _dumps(open_questions if open_questions is not None
                        else row["open_questions"]),
                 ts, pid))
            self._conn.commit()
        self._audit("update", "relational", 1, "adjust", "reflect_loop", ts)

    # ================================================================ 快照/归档/回退
    def export_all(self) -> dict[str, Any]:
        """全量导出记忆（快照用）。与 SQLite 版同格式：三层、不含 embedding。"""
        with self._lock, self._cur() as cur:
            cur.execute(
                "SELECT ts, session_id, profile, summary, detail, emotion, salience,"
                " shareable, sensitive, archived, account_id, persona_id, team_id, env"
                " FROM episodic ORDER BY id")
            epi = [{"ts": int(r["ts"]), "session_id": str(r["session_id"]),
                    "profile": str(r["profile"]), "summary": str(r["summary"]),
                    "detail": str(r["detail"] or ""), "emotion": str(r["emotion"] or ""),
                    "salience": float(r["salience"]), "shareable": bool(r["shareable"]),
                    "sensitive": bool(r["sensitive"]), "archived": bool(r["archived"]),
                    "account_id": str(r["account_id"]), "persona_id": str(r["persona_id"]),
                    "team_id": str(r["team_id"]), "env": str(r["env"])}
                   for r in cur.fetchall()]
            cur.execute(
                'SELECT subject, predicate, object, confidence, first_seen, last_seen,'
                " evidence, shareable, account_id, persona_id, team_id, env"
                " FROM semantic ORDER BY id")
            sem = [{"subject": str(r["subject"]), "predicate": str(r["predicate"]),
                    "object": str(r["object"]), "confidence": float(r["confidence"]),
                    "first_seen": int(r["first_seen"]), "last_seen": int(r["last_seen"]),
                    "evidence": str(r["evidence"] or ""), "shareable": bool(r["shareable"]),
                    "account_id": str(r["account_id"]), "persona_id": str(r["persona_id"]),
                    "team_id": str(r["team_id"]), "env": str(r["env"])}
                   for r in cur.fetchall()]
            cur.execute(
                "SELECT persona_id, intimacy, trust, open_questions,"
                " self_narrative, updated_at FROM relational")
            # 快照格式（v2）：relational 是 {persona_id: state} 嵌套，与 SQLite 版一致。
            rel = {str(r["persona_id"]): {
                "intimacy": float(r["intimacy"]), "trust": float(r["trust"]),
                "open_questions": _loads(r["open_questions"]),
                "self_narrative": str(r["self_narrative"] or ""),
                "updated_at": int(r["updated_at"] or 0)} for r in cur.fetchall()}
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
        return {"episodic": epi, "semantic": sem, "relational": rel}

    def restore_all(self, data: dict[str, Any]) -> dict[str, int]:
        """整库直插（完整回退用）：TRUNCATE 后按导出行恢复。

        与 SQLite 版同语义：绕过过滤链、embedding 按恢复端重算、
        审计链保留、relational upsert、行 id 由新库自排。
        """
        epi = data.get("episodic") or []
        sem = data.get("semantic") or []
        with self._lock, self._cur() as cur:
            cur.execute("TRUNCATE episodic, semantic")
            for r in epi:
                summary = str(r.get("summary") or "")
                detail = str(r.get("detail") or "")
                vec = self._embed(f"{summary} {detail}".strip())
                env_val = str(r.get("env") if r.get("env") in ENV_LEVELS else DEFAULT_ENV)
                cur.execute(
                    "INSERT INTO episodic(ts, session_id, profile, summary, detail, emotion,"
                    " salience, shareable, sensitive, archived, account_id, persona_id,"
                    " team_id, env, embedding)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (int(r["ts"]), str(r.get("session_id") or "restored"),
                     str(r.get("profile") or "private"), summary, detail,
                     str(r.get("emotion") or ""), float(r.get("salience") or 0.5),
                     bool(r.get("shareable")), bool(r.get("sensitive")),
                     bool(r.get("archived")), str(r.get("account_id") or LOCAL_ACCOUNT),
                     str(r.get("persona_id") or DEFAULT_PERSONA),
                     str(r.get("team_id") or DEFAULT_TEAM), env_val,
                     psycopg2.Binary(vec.astype(np.float32).tobytes())))
            for r in sem:
                subj, pred, obj = str(r["subject"]), str(r["predicate"]), str(r["object"])
                vec = self._embed(f"{subj} {pred} {obj}")
                env_val = str(r.get("env") if r.get("env") in ENV_LEVELS else DEFAULT_ENV)
                cur.execute(
                    "INSERT INTO semantic(subject, predicate, object, confidence,"
                    " first_seen, last_seen, evidence, shareable, account_id, persona_id,"
                    " team_id, env, embedding) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (subj, pred, obj, float(r.get("confidence") or 0.6),
                     int(r.get("first_seen") or 0), int(r.get("last_seen") or 0),
                     str(r.get("evidence") or ""), bool(r.get("shareable")),
                     str(r.get("account_id") or LOCAL_ACCOUNT),
                     str(r.get("persona_id") or DEFAULT_PERSONA),
                     str(r.get("team_id") or DEFAULT_TEAM), env_val,
                     psycopg2.Binary(vec.astype(np.float32).tobytes())))
            rel = data.get("relational") or {}
            if rel:
                # v2 嵌套格式；旧快照扁平 dict 兼容为 _default 一行（与 SQLite 版一致）。
                rel_rows = (rel.items() if all(isinstance(v, dict) for v in rel.values())
                            else [(DEFAULT_PERSONA, rel)])
                for pid, state in rel_rows:
                    self._ensure_relational_row(str(pid))
                    cur.execute(
                        "UPDATE relational SET intimacy=%s, trust=%s, open_questions=%s,"
                        " self_narrative=%s, updated_at=%s WHERE persona_id=%s",
                        (float(state.get("intimacy") or 0.1),
                         float(state.get("trust") or 0.5),
                         _dumps(list(state.get("open_questions") or [])),
                         str(state.get("self_narrative") or ""),
                         int(state.get("updated_at") or 0), str(pid)))
            self._conn.commit()
        self._invalidate()
        self._audit("restore", None, None, f"rows={len(epi)}+{len(sem)}", "admin", self._ts(None))
        return {"episodic": len(epi), "semantic": len(sem)}

    def archive_today_to_yesterday(self, now: int | None = None) -> dict[str, int]:
        """每日归档：today → yesterday 固化。与 SQLite 版同语义（水位增量+upsert）。"""
        now = self._ts(now)
        with self._lock, self._cur() as cur:
            cur.execute(
                "SELECT ts FROM memory_audit WHERE action='archive'"
                " AND reason='today_to_yesterday' ORDER BY id DESC LIMIT 1")
            wm_row = cur.fetchone()
            watermark = int(wm_row["ts"]) if wm_row else 0
            cur.execute(
                "SELECT ts, session_id, profile, summary, detail, emotion, salience,"
                " shareable, sensitive, archived, account_id, persona_id, team_id, embedding"
                " FROM episodic WHERE env='today' AND ts>=%s", (watermark,))
            ep_rows = cur.fetchall()
            for r in ep_rows:
                cur.execute(
                    "INSERT INTO episodic(ts, session_id, profile, summary, detail, emotion,"
                    " salience, shareable, sensitive, archived, account_id, persona_id,"
                    " team_id, env, embedding)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'yesterday',%s)",
                    (int(r["ts"]), str(r["session_id"]), str(r["profile"]),
                     str(r["summary"]), str(r["detail"] or ""), str(r["emotion"] or ""),
                     float(r["salience"]), bool(r["shareable"]), bool(r["sensitive"]),
                     bool(r["archived"]), str(r["account_id"]), str(r["persona_id"]),
                     str(r["team_id"]), r["embedding"]))
            cur.execute(
                'SELECT subject, predicate, object, confidence, first_seen, last_seen,'
                " evidence, shareable, account_id, persona_id, team_id, embedding"
                " FROM semantic WHERE env='today'")
            sem_rows = cur.fetchall()
            for r in sem_rows:
                cur.execute(
                    "INSERT INTO semantic(subject, predicate, object, confidence,"
                    " first_seen, last_seen, evidence, shareable, account_id, persona_id,"
                    " team_id, env, embedding)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'yesterday',%s)"
                    " ON CONFLICT(subject, predicate, object, persona_id, team_id, env)"
                    " DO UPDATE SET confidence=EXCLUDED.confidence,"
                    " last_seen=EXCLUDED.last_seen, evidence=EXCLUDED.evidence,"
                    " embedding=EXCLUDED.embedding",
                    (str(r["subject"]), str(r["predicate"]), str(r["object"]),
                     float(r["confidence"]), int(r["first_seen"]), int(r["last_seen"]),
                     str(r["evidence"] or ""), bool(r["shareable"]), str(r["account_id"]),
                     str(r["persona_id"]), str(r["team_id"]), r["embedding"]))
            self._conn.commit()
        self._invalidate()
        self._audit("archive", None, None, "today_to_yesterday", "system", now)
        return {"episodic": len(ep_rows), "semantic": len(sem_rows),
                "watermark": watermark, "archived_at": now}

    # ================================================================ 检索
    def recall(self, query: str, *, profile: str = "private",
               now: int | None = None, top_k: int = 5,
               token_budget: int = DEFAULT_TOKEN_BUDGET,
               recent_days: int = DEFAULT_RECENT_DAYS,
               persona_id: str | None = None,
               team_id: str | None = None,
               env: str | None = None) -> RecallResult:
        t0 = time.perf_counter()
        now = self._ts(now)
        public = (profile == "public")

        cache = self._load_cache()
        items: list[RecallItem] = []
        n = len(cache["ids"])
        if n:
            pos = np.arange(n)
            if public:
                pos = pos[cache["shareable"].astype(bool)]
            else:
                # env 硬隔离（低档不读高档）：正常链路排除 tomorrow 沙箱
                env_keep = (cache["env"][pos] != "tomorrow") if env != "tomorrow" \
                    else (cache["env"][pos] == "tomorrow")
                pos = pos[env_keep]
            if not public and (persona_id is not None or team_id is not None):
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

        recent = self._recent_episodes(now, recent_days, public, limit=3,
                                       persona_id=persona_id, team_id=team_id,
                                       env=env)
        seen = {i.row_id for i in items}
        for r in recent:
            if r.row_id not in seen:
                items.append(r)
                seen.add(r.row_id)

        episodes = tuple(i for i in items if i.kind == "episodic")
        facts = tuple(i for i in items if i.kind == "semantic")
        # 多人格叙事分档：关系状态按激活人格取它自己的行（与 SQLite 版一致）
        rel = {} if public else dict(self.relational(persona_id=persona_id))

        text, truncated = _render(episodes, facts, rel, token_budget)
        return RecallResult(
            episodes=episodes, facts=facts, relational=rel, text=text,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0, truncated=truncated,
        )

    def episodes_since(self, now: int | None = None, *, hours: int = 24,
                       limit: int = 50,
                       persona_id: str | None = None) -> list[dict[str, Any]]:
        """取窗口内事件记忆。与 SQLite 版语义一致（见 memory.episodes_since）：

        ``persona_id`` 三路并集（私密 ∪ 团队共享 ∪ 全局 shareable）；
        恒排除 tomorrow 档（流转律 2：低档不读高档）。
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
            with self._lock, self._cur() as cur:
                cur.execute(
                    "SELECT id, ts, summary, emotion, salience, profile FROM episodic"
                    " WHERE archived=FALSE AND ts>=%s AND env<>'tomorrow'"
                    " AND (persona_id=%s OR (team_id=%s AND persona_id=%s)"
                    "      OR shareable=TRUE)"
                    " ORDER BY ts DESC LIMIT %s",
                    args)
                rows = cur.fetchall()
                self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
            return [dict(r) for r in reversed(rows)]
        with self._lock, self._cur() as cur:
            cur.execute(
                "SELECT id, ts, summary, emotion, salience, profile FROM episodic"
                " WHERE archived=FALSE AND ts>=%s AND env<>'tomorrow'"
                " ORDER BY ts DESC LIMIT %s",
                args)
            rows = cur.fetchall()
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
        return [dict(r) for r in reversed(rows)]

    def _recent_episodes(self, now: int, days: int, public: bool, limit: int,
                         persona_id: str | None = None,
                         team_id: str | None = None,
                         env: str | None = None) -> list[RecallItem]:
        sql = ("SELECT id, ts, summary, detail, salience FROM episodic"
               " WHERE archived=FALSE AND salience>=%s AND ts>=%s")
        args: list[Any] = [MIN_RETRIEVABLE_SALIENCE, now - days * MS_PER_DAY]
        # env 硬隔离与主路一致：正常链路排除 tomorrow；沙箱自检只读 tomorrow
        if env == "tomorrow":
            sql += " AND env=%s"; args.append(env)
        else:
            sql += " AND env<>'tomorrow'"
        if public:
            sql += " AND shareable=TRUE"
        elif persona_id is not None or team_id is not None:
            conds = ["shareable=TRUE"]
            if persona_id is not None:
                conds.append("persona_id=%s"); args.append(str(persona_id))
            if team_id is not None:
                conds.append("(team_id=%s AND persona_id=%s)")
                args.extend([str(team_id), DEFAULT_PERSONA])
            sql += " AND (" + " OR ".join(conds) + ")"
        sql += " ORDER BY salience DESC, ts DESC LIMIT %s"
        args.append(limit)
        with self._lock, self._cur() as cur:
            cur.execute(sql, args)
            rows = cur.fetchall()
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
        return [RecallItem("episodic", int(r["id"]), int(r["ts"]),
                           str(r["summary"]), 0.0, float(r["salience"]),
                           reasons=("近期高显著度",))
                for r in rows]

    def relational(self, persona_id: str | None = None) -> dict[str, Any]:
        """读关系记忆。``persona_id`` 分档：每人格一行，None=_default；
        行不存在返回默认值（与 SQLite 版一致，不自动建）。

        读路径也 commit：psycopg2 默认非 autocommit，SELECT 开启的事务
        若不收尾，快照持锁会让其他进程构造期的 ALTER TABLE 迁移无限
        等待（全量回归被卡 30 分钟的实录，2026-10-25）。
        """
        pid = str(persona_id) if persona_id else DEFAULT_PERSONA
        with self._lock, self._cur() as cur:
            cur.execute("SELECT * FROM relational WHERE persona_id=%s", (pid,))
            row = cur.fetchone()
            self._conn.commit()
        if row is None:
            return {"intimacy": 0.1, "trust": 0.5, "open_questions": [],
                    "self_narrative": "", "updated_at": 0}
        return {"intimacy": float(row["intimacy"]),
                "trust": float(row["trust"]),
                "open_questions": _loads(row["open_questions"]),
                "self_narrative": str(row["self_narrative"] or ""),
                "updated_at": int(row["updated_at"] or 0)}

    # ================================================================ 遗忘
    def apply_decay(self, now: int | None = None,
                    factor: float = DEFAULT_DECAY_FACTOR) -> int:
        now = self._ts(now)
        last = self._last_audit_ts("update", "decay")
        days = 1 if last is None else max(1, int(round((now - last) / MS_PER_DAY)))
        scale = float(factor) ** days
        with self._lock, self._cur() as cur:
            cur.execute(
                "UPDATE episodic SET salience = salience * %s"
                " WHERE archived=FALSE AND salience>=%s",
                (scale, MIN_RETRIEVABLE_SALIENCE))
            n = cur.rowcount
            self._conn.commit()
        self._invalidate()
        self._audit("update", "episodic", None, "decay", "reflect_loop", now)
        return int(n or 0)

    def expire_sensitive(self, now: int | None = None,
                         days: int | None = None) -> int:
        now = self._ts(now)
        cutoff = now - (30 if days is None else int(days)) * MS_PER_DAY
        with self._lock, self._cur() as cur:
            cur.execute(
                "SELECT id FROM episodic WHERE sensitive=TRUE AND ts<%s", (cutoff,))
            rows = cur.fetchall()
            if rows:
                cur.executemany("DELETE FROM episodic WHERE id=%s",
                                [(r["id"],) for r in rows])
                self._conn.commit()
        self._invalidate()
        for r in rows:
            self._audit("delete", "episodic", int(r["id"]),
                        "sensitive_expired", "policy", now)
        return len(rows)

    def enforce_capacity(self, cap: int | None = None) -> int:
        cap = self._capacity if cap is None else int(cap)
        now = self._ts(None)
        with self._lock, self._cur() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM episodic WHERE archived=FALSE")
            total = int(cur.fetchone()["c"])
            excess = total - cap
            if excess <= 0:
                return 0
            cur.execute(
                "SELECT id FROM episodic WHERE archived=FALSE"
                " ORDER BY salience ASC, ts ASC LIMIT %s", (excess,))
            rows = cur.fetchall()
            cur.executemany("UPDATE episodic SET archived=TRUE WHERE id=%s",
                            [(r["id"],) for r in rows])
            self._conn.commit()
        self._invalidate()
        for r in rows:
            self._audit("update", "episodic", int(r["id"]),
                        "capacity_archive", "policy", now)
        return len(rows)

    def delete(self, table: str, row_id: int, *, actor: str = "user",
               ts: int | None = None) -> bool:
        if table not in ("episodic", "semantic"):
            raise ValueError(f"不可删除的表: {table!r}")
        ts = self._ts(ts)
        with self._lock, self._cur() as cur:
            cur.execute(f"DELETE FROM {table} WHERE id=%s", (int(row_id),))
            gone = bool(cur.rowcount)
            self._conn.commit()
        if gone:
            self._invalidate()
            self._audit("delete", table, row_id, "user_request", actor, ts)
        return gone

    # ================================================================ 审计 / 统计
    def audit_log(self, limit: int = 50,
                  since: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory_audit"
        args: list[Any] = []
        if since is not None:
            sql += " WHERE ts>=%s"; args.append(since)
        sql += " ORDER BY id DESC LIMIT %s"; args.append(limit)
        with self._lock, self._cur() as cur:
            cur.execute(sql, args)
            rows = [dict(r) for r in cur.fetchall()]
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
            return rows

    def stats(self) -> dict[str, Any]:
        with self._lock, self._cur() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM episodic")
            ep = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM episodic WHERE archived=TRUE")
            ar = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM semantic")
            sem = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) AS c FROM memory_audit WHERE action='reject'")
            rejects = int(cur.fetchone()["c"])

            def _group(table: str, col: str) -> dict[str, int]:
                cur.execute(f"SELECT {col} AS k, COUNT(*) AS c FROM {table} GROUP BY {col}")
                return {str(r["k"]): int(r["c"]) for r in cur.fetchall()}

            acct = {"episodic": _group("episodic", "account_id"),
                    "semantic": _group("semantic", "account_id")}
            by_persona = {"episodic": _group("episodic", "persona_id"),
                          "semantic": _group("semantic", "persona_id")}
            by_team = {"episodic": _group("episodic", "team_id"),
                       "semantic": _group("semantic", "team_id")}
            by_env = {"episodic": _group("episodic", "env"),
                      "semantic": _group("semantic", "env")}
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
        return {"episodic": ep, "archived": ar, "semantic": sem,
                "rejected_writes": rejects, "path": self._path,
                "never_remember": list(self._filter.extra_keywords),
                "by_account": acct, "by_persona": by_persona, "by_team": by_team,
                "by_env": by_env}

    def list_memories(self, *, kind: str = "all", since: int | None = None,
                      limit: int = 50, profile: str | None = None,
                      include_archived: bool = False,
                      account_id: str | None = None,
                      persona_id: str | None = None,
                      team_id: str | None = None,
                      env: str | None = None) -> list[dict[str, Any]]:
        since_ms = None if since is None else int(since)
        out: list[dict[str, Any]] = []
        with self._lock, self._cur() as cur:
            if kind in ("all", "episodic"):
                sql = ("SELECT id, ts, profile, summary, emotion, salience, shareable,"
                       " archived, account_id, persona_id, team_id, env FROM episodic WHERE TRUE")
                args: list[Any] = []
                if not include_archived:
                    sql += " AND archived=FALSE"
                if since_ms is not None:
                    sql += " AND ts>=%s"; args.append(since_ms)
                if profile is not None:
                    sql += " AND profile=%s"; args.append(profile)
                if account_id is not None:
                    sql += " AND account_id=%s"; args.append(account_id)
                if persona_id is not None:
                    sql += " AND persona_id=%s"; args.append(persona_id)
                if team_id is not None:
                    sql += " AND team_id=%s"; args.append(team_id)
                if env is not None:
                    sql += " AND env=%s"; args.append(env)
                cur.execute(sql, args)
                for r in cur.fetchall():
                    out.append({"kind": "episodic", "id": int(r["id"]),
                                "ts": int(r["ts"]), "profile": str(r["profile"]),
                                "text": str(r["summary"]),
                                "emotion": str(r["emotion"] or ""),
                                "salience": float(r["salience"]),
                                "shareable": bool(r["shareable"]),
                                "archived": bool(r["archived"]),
                                "account_id": str(r["account_id"]),
                                "persona_id": str(r["persona_id"]),
                                "team_id": str(r["team_id"]),
                                "env": str(r["env"])})
            if kind in ("all", "semantic"):
                sql = ("SELECT id, subject, predicate, object, confidence, shareable,"
                       " first_seen, last_seen, account_id, persona_id, team_id, env"
                       " FROM semantic WHERE TRUE")
                args = []
                if since_ms is not None:
                    sql += " AND last_seen>=%s"; args.append(since_ms)
                if account_id is not None:
                    sql += " AND account_id=%s"; args.append(account_id)
                if persona_id is not None:
                    sql += " AND persona_id=%s"; args.append(persona_id)
                if team_id is not None:
                    sql += " AND team_id=%s"; args.append(team_id)
                if env is not None:
                    sql += " AND env=%s"; args.append(env)
                cur.execute(sql, args)
                for r in cur.fetchall():
                    out.append({"kind": "semantic", "id": int(r["id"]),
                                "ts": int(r["last_seen"]),
                                "first_seen": int(r["first_seen"]), "profile": "",
                                "text": f"{r['subject']} {r['predicate']} {r['object']}".strip(),
                                "emotion": "",
                                "confidence": float(r["confidence"]),
                                "shareable": bool(r["shareable"]), "archived": False,
                                "account_id": str(r["account_id"]),
                                "persona_id": str(r["persona_id"]),
                                "team_id": str(r["team_id"]),
                                "env": str(r["env"])})
        out.sort(key=lambda d: d["ts"], reverse=True)
        self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
        return out[: max(1, int(limit))]

    def get_memory(self, kind: str, row_id: int) -> dict[str, Any] | None:
        if kind not in ("episodic", "semantic"):
            raise ValueError(f"不支持的记忆类型: {kind!r}")
        with self._lock, self._cur() as cur:
            cur.execute(f"SELECT * FROM {kind} WHERE id=%s", (int(row_id),))
            row = cur.fetchone()
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
        return dict(row) if row is not None else None

    # ================================================================ 内部
    def _ts(self, ts: int | None) -> int:
        return int(self._clock() * 1000) if ts is None else int(ts)

    def _audit(self, action: str, table: str | None, row_id: int | None,
               reason: str, actor: str, ts: int) -> None:
        with self._lock, self._cur() as cur:
            try:
                cur.execute(
                    "INSERT INTO memory_audit (ts, action, table_name, row_id, reason, actor)"
                    " VALUES (%s, %s, %s, %s, %s, %s)",
                    (ts, action, table, row_id, reason, actor))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _last_audit_ts(self, action: str, reason: str) -> int | None:
        with self._lock, self._cur() as cur:
            cur.execute(
                "SELECT ts FROM memory_audit WHERE action=%s AND reason=%s"
                " ORDER BY id DESC LIMIT 1", (action, reason))
            row = cur.fetchone()
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）
            return int(row["ts"]) if row else None

    def _invalidate(self) -> None:
        self._cache = None

    def _load_cache(self) -> dict[str, Any]:
        """加载向量缓存（与 SQLite 版同思路，常驻内存加速 recall）。"""
        if self._cache is not None:
            return self._cache
        with self._lock, self._cur() as cur:
            cur.execute(
                "SELECT id, ts, summary, salience, shareable, persona_id, team_id, env, embedding"
                " FROM episodic WHERE archived=FALSE")
            ep_rows = cur.fetchall()
            cur.execute(
                "SELECT id, last_seen, subject, predicate, object, confidence,"
                " shareable, persona_id, team_id, env, embedding FROM semantic")
            sem_rows = cur.fetchall()
            self._conn.commit()  # 读路径收尾事务（同 relational() 注释）

        ids, kinds, ts_list, texts = [], [], [], []
        salience, confidence, shareable = [], [], []
        persona_ids, team_ids, envs = [], [], []
        vecs: list[np.ndarray] = []

        for r in ep_rows:
            if r["embedding"] is None:
                continue
            vec = np.frombuffer(bytes(r["embedding"]), dtype=np.float32)
            if vec.size != self.embed_dim:
                continue
            ids.append(int(r["id"])); kinds.append("episodic")
            ts_list.append(int(r["ts"]))
            texts.append(str(r["summary"]))
            salience.append(float(r["salience"]))
            confidence.append(1.0)
            shareable.append(bool(r["shareable"]))
            persona_ids.append(str(r["persona_id"]))
            team_ids.append(str(r["team_id"]))
            envs.append(str(r["env"] if "env" in r.keys() else DEFAULT_ENV))
            vecs.append(vec)

        for r in sem_rows:
            if r["embedding"] is None:
                continue
            vec = np.frombuffer(bytes(r["embedding"]), dtype=np.float32)
            if vec.size != self.embed_dim:
                continue
            ids.append(int(r["id"])); kinds.append("semantic")
            ts_list.append(int(r["last_seen"]))
            texts.append(f"{r['subject']} {r['predicate']} {r['object']}")
            salience.append(float(r["confidence"]))
            confidence.append(float(r["confidence"]))
            shareable.append(bool(r["shareable"]))
            persona_ids.append(str(r["persona_id"]))
            team_ids.append(str(r["team_id"]))
            envs.append(str(r["env"] if "env" in r.keys() else DEFAULT_ENV))
            vecs.append(vec)

        mat = np.stack(vecs) if vecs else np.zeros((0, self.embed_dim), dtype=np.float32)
        # 单位化以便点积即余弦
        if mat.shape[0]:
            norms = np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9
            mat = mat / norms
        self._cache = {
            "ids": np.array(ids, dtype=np.int64),
            "kinds": np.array(kinds, dtype=object),
            "ts": np.array(ts_list, dtype=np.int64),
            "texts": np.array(texts, dtype=object),
            "salience": np.array(salience, dtype=np.float32),
            "confidence": np.array(confidence, dtype=np.float32),
            "shareable": np.array(shareable, dtype=bool),
            "persona_id": np.array(persona_ids, dtype=object),
            "team_id": np.array(team_ids, dtype=object),
            "env": np.array(envs, dtype=object),
            "mat": mat,
        }
        return self._cache
