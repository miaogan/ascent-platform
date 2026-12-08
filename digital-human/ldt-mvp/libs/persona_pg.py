"""人格内核 · PostgreSQL 后端

与 libs/persona.py 的关系
-------------------------
``persona.py`` 负责「YAML → 强类型对象 + prompt 组装」，保持纯粹。
本模块负责「从 PostgreSQL 加载 persona」，替代原来的文件加载。

设计取舍
--------
* **保持 API 兼容**：`load_persona()` 返回的 Persona 对象与原来完全一致。
* **懒加载**：首次访问时才查库，之后缓存。
* **回退链**：PG 连不上 → 回退到 YAML 文件（如果存在）。
* **写入**：暂不支持——人格修改走离线脚本或 Web 界面，不在这里写。

连接配置（环境变量优先）
------------------------
LDT_PG_HOST / LDT_PG_PORT / LDT_PG_USER / LDT_PG_PASSWORD / LDT_PG_DB
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from libs import pg_probe
from libs.persona import (
    Appearance,
    Boundaries,
    Identity,
    MemoryPolicy,
    Persona,
    PersonaError,
    ProfileSpec,
    Voice,
)


@dataclass(frozen=True)
class PGConfig:
    host: str = "localhost"
    port: int = 5432
    user: str = "ldt"
    password: str = "ldt_dev_password"
    dbname: str = "ldt"

    @classmethod
    def from_env(cls) -> PGConfig:
        return cls(
            host=os.getenv("LDT_PG_HOST", "localhost"),
            port=int(os.getenv("LDT_PG_PORT", "5432")),
            user=os.getenv("LDT_PG_USER", "ldt"),
            password=os.getenv("LDT_PG_PASSWORD", "ldt_dev_password"),
            dbname=os.getenv("LDT_PG_DB", "ldt"),
        )


class PersonaPGError(PersonaError):
    """PostgreSQL 人格加载错误。"""


def _connect(cfg: PGConfig | None = None) -> psycopg2.extensions.connection:
    """建立 PG 连接。"""
    cfg = cfg or PGConfig.from_env()
    # 端口没监听时 Windows 上的 connect 不会立刻被拒绝，而是一路等到超时
    # （localhost 还要按 IPv6/IPv4 各试一遍）。先做 0.3s TCP 预检，
    # 不通就直接判离线，不让 psycopg2 承担秒级等待。
    if not pg_probe.tcp_reachable(cfg.host, cfg.port):
        raise PersonaPGError(
            f"PostgreSQL 未连接（{cfg.host}:{cfg.port} 端口不可达）")
    try:
        return psycopg2.connect(
            host=cfg.host,
            port=cfg.port,
            user=cfg.user,
            password=cfg.password,
            dbname=cfg.dbname,
            connect_timeout=int(os.getenv("LDT_PG_CONNECT_TIMEOUT", "2")),
            cursor_factory=RealDictCursor,
        )
    except psycopg2.OperationalError as e:
        raise PersonaPGError(f"PostgreSQL 连接失败: {e}") from e


_APPEARANCE_READY = False


def _ensure_appearance_column() -> None:
    """给老库补 ``personas.appearance`` 列（幂等，进程内只跑一次）。

    外观基色是后加的字段，老库没有这一列。PG 的 ``ADD COLUMN IF NOT EXISTS``
    原生幂等，所以直接执行即可；DDL 后必须 commit，否则事务快照会一直
    持锁（与 memory_pg 同一条纪律）。
    """
    global _APPEARANCE_READY
    if _APPEARANCE_READY:
        return
    try:
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE personas ADD COLUMN IF NOT EXISTS"
                    " appearance JSONB NOT NULL DEFAULT '{}'")
            conn.commit()
        _APPEARANCE_READY = True
    except Exception:
        # 列补不上（库只读 / PG 离线）不影响人格加载——退化成「无外观」，
        # 前端会按 persona_id 稳定派生配色。
        _APPEARANCE_READY = True


def _row_to_persona(row: dict[str, Any]) -> Persona:
    """把 PG 行转成 Persona 对象。"""
    identity = Identity(**row["identity"])
    voice = Voice(
        base_tone=row["voice"]["base_tone"],
        sentence_length=row["voice"].get("sentence_length", ""),
        verbal_tics=tuple(row["voice"].get("verbal_tics", [])),
        forbidden_phrases=tuple(row["voice"].get("forbidden_phrases", [])),
        examples=tuple(row["voice"].get("examples", [])),
    )
    boundaries = Boundaries(
        never_claim_human=row["boundaries"]["never_claim_human"],
        refuse_when_asked_if_ai=row["boundaries"]["refuse_when_asked_if_ai"],
        sensitive_topics=tuple(row["boundaries"].get("sensitive_topics", [])),
    )
    memory_policy = MemoryPolicy(
        remember=tuple(row["memory_policy"].get("remember", [])),
        never_remember=tuple(row["memory_policy"].get("never_remember", [])),
        retention_days=row["memory_policy"].get("retention_days", {}),
    )
    profiles = {
        name: ProfileSpec(
            openness=spec["openness"],
            self_disclosure=spec["self_disclosure"],
            may_ask_personal=spec["may_ask_personal"],
            allow_topics=tuple(spec.get("allow_topics", [])),
            deny_topics=tuple(spec.get("deny_topics", [])),
            must_disclose_ai=spec.get("must_disclose_ai", False),
        )
        for name, spec in row["profiles"].items()
    }
    # 外观基色（后加列，老库可能没有 → .get 兜底）
    app_raw = row.get("appearance") or {}
    if not isinstance(app_raw, dict):
        app_raw = {}
    appearance = Appearance(
        **{k: str(app_raw.get(k) or "")
           for k in ("skin", "hair", "eye", "cloth", "art",
                     "art_scale", "art_x", "art_y", "art_flip", "art_bg")}
    )
    return Persona(
        identity=identity,
        voice=voice,
        values=tuple(row["values"]),
        boundaries=boundaries,
        memory_policy=memory_policy,
        profiles=profiles,
        appearance=appearance,
        source=f"pg:{row['persona_id']}",
    )


@lru_cache(maxsize=32)
def load_persona_pg(persona_id: str = "_default") -> Persona:
    """从 PostgreSQL 加载人格。

    回退链：
      1. PG 里有 → 返回
      2. PG 没有 → 尝试 YAML 文件（如果存在）
      3. 都没有 → 抛 PersonaError
    """
    _ensure_appearance_column()
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM personas WHERE persona_id = %s",
                (persona_id,),
            )
            row = cur.fetchone()
        conn.commit()   # 读路径收尾事务（同 memory_pg 的纪律）

    if row:
        return _row_to_persona(dict(row))

    # 回退：YAML 文件
    from libs.persona import load_persona
    from libs.personas import persona_yaml_path

    try:
        yaml_path = persona_yaml_path(persona_id)
        if yaml_path.is_file():
            return load_persona(yaml_path)
    except Exception:
        pass

    raise PersonaPGError(f"人格不存在: {persona_id}（PG 和 YAML 都没有）")


def list_personas_pg() -> list[str]:
    """列出 PG 里全部人格 id。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT persona_id FROM personas ORDER BY persona_id")
            return [r["persona_id"] for r in cur.fetchall()]


def save_persona_pg(persona_id: str, data: dict[str, Any]) -> None:
    """把人格写入 PG（覆盖或新建）。

    用于 /persona 保存、/ascend 流水线写入。

    ``data["appearance"]``（可选）：外观基色 {skin,hair,eye,cloth}。没给就写空
    对象——前端按 persona_id 稳定派生配色，不会因此崩。
    """
    _ensure_appearance_column()
    app = data.get("appearance") or {}
    if not isinstance(app, dict):
        app = {}
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO personas (persona_id, identity, voice, values, boundaries, memory_policy, profiles, appearance)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (persona_id) DO UPDATE SET
                    identity = EXCLUDED.identity,
                    voice = EXCLUDED.voice,
                    values = EXCLUDED.values,
                    boundaries = EXCLUDED.boundaries,
                    memory_policy = EXCLUDED.memory_policy,
                    profiles = EXCLUDED.profiles,
                    appearance = EXCLUDED.appearance,
                    updated_at = NOW()
                """,
                (
                    persona_id,
                    Json(data["identity"]),
                    Json(data["voice"]),
                    Json(data.get("values", [])),
                    Json(data["boundaries"]),
                    Json(data.get("memory_policy", {})),
                    Json(data.get("profiles", {})),
                    Json(app),
                ),
            )
        conn.commit()
    # 失效缓存
    load_persona_pg.cache_clear()


def delete_persona_pg(persona_id: str) -> None:
    """从 PG 删除人格。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM personas WHERE persona_id = %s", (persona_id,))
        conn.commit()
    load_persona_pg.cache_clear()


# ================================================================ 团队
def list_teams_pg() -> dict[str, list[str]]:
    """全部团队 → 成员清单。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.team_id, tm.persona_id
                FROM teams t
                LEFT JOIN team_members tm ON t.team_id = tm.team_id
                ORDER BY t.team_id, tm.persona_id
                """
            )
            out: dict[str, list[str]] = {}
            for row in cur.fetchall():
                tid = row["team_id"]
                pid = row["persona_id"]
                if tid not in out:
                    out[tid] = []
                if pid:
                    out[tid].append(pid)
            return out


def team_of_pg(persona_id: str) -> str:
    """某人格所属团队 id；不属于任何团队返回 '_default'。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT team_id FROM team_members WHERE persona_id = %s",
                (persona_id,),
            )
            row = cur.fetchone()
            return row["team_id"] if row else "_default"


def create_team_pg(team_id: str, name: str = "") -> dict[str, list[str]]:
    """建空团队（幂等）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO teams (team_id, name) VALUES (%s, %s) ON CONFLICT (team_id) DO NOTHING",
                (team_id, name),
            )
        conn.commit()
    return {team_id: []}


def assign_member_pg(team_id: str, persona_id: str) -> dict[str, Any]:
    """把人格加入团队（单团队约束：先移出旧队）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            # 移出旧队
            cur.execute(
                "DELETE FROM team_members WHERE persona_id = %s RETURNING team_id",
                (persona_id,),
            )
            moved_from = cur.fetchone()
            moved_from = moved_from["team_id"] if moved_from else None

            # 加入新队
            cur.execute(
                "INSERT INTO team_members (team_id, persona_id) VALUES (%s, %s)",
                (team_id, persona_id),
            )

            # 返回成员清单
            cur.execute(
                "SELECT persona_id FROM team_members WHERE team_id = %s ORDER BY persona_id",
                (team_id,),
            )
            members = [r["persona_id"] for r in cur.fetchall()]

        conn.commit()

    return {"team_id": team_id, "persona_id": persona_id, "moved_from": moved_from, "members": members}


# ================================================================ 激活指针
def read_active_pg() -> str:
    """读当前激活人格 id。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT persona_id FROM active_persona WHERE id = 1")
            row = cur.fetchone()
            return row["persona_id"] if row else "_default"


def write_active_pg(persona_id: str) -> None:
    """写入激活指针。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO active_persona (id, persona_id) VALUES (1, %s)
                ON CONFLICT (id) DO UPDATE SET persona_id = EXCLUDED.persona_id, updated_at = NOW()
                """,
                (persona_id,),
            )
        conn.commit()
    load_persona_pg.cache_clear()


def remove_member_all_pg(persona_id: str) -> list[str]:
    """把人格从它所在的**所有**团队移出，返回被移出的 team_id 列表。

    用于「下台」级联：飞升撤销时，团队归属属于"对外身份"的一部分，
    留着会出现"不在池里却还在某个团队里被当成员"的矛盾状态。
    """
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM team_members WHERE persona_id = %s RETURNING team_id",
                (persona_id,),
            )
            rows = cur.fetchall()
        conn.commit()
    return [r["team_id"] if isinstance(r, dict) else r[0] for r in rows]
