#!/usr/bin/env python3
"""把现有 SQLite memory.db 的数据搬到 PostgreSQL。

幂等：可重跑。已存在的行跳过（按内容哈希判重）。

用法：
    python scripts/migrate_sqlite_to_pg.py [--db-path PATH]

环境变量：
    LDT_PG_HOST / LDT_PG_PORT / LDT_PG_USER / LDT_PG_PASSWORD / LDT_PG_DB
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import psycopg2
import psycopg2.extras

from libs.persona_pg import PGConfig


def migrate_episodic(sqlite_conn: sqlite3.Connection, pg_conn) -> int:
    """迁移 episodic 表。"""
    cur = sqlite_conn.cursor()
    cur.execute(
        "SELECT id, ts, session_id, profile, summary, detail, emotion, salience,"
        " shareable, sensitive, archived, account_id, persona_id, team_id, embedding"
        " FROM episodic")
    rows = cur.fetchall()
    if not rows:
        return 0

    pg_cur = pg_conn.cursor()
    n = 0
    for r in rows:
        try:
            pg_cur.execute(
                """
                INSERT INTO episodic
                (ts, session_id, profile, summary, detail, emotion, salience,
                 shareable, sensitive, archived, account_id, persona_id, team_id, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (r[1], r[2], r[3], r[4], r[5], r[6], r[7],
                 bool(r[8]), bool(r[9]), bool(r[10]),
                 r[11], r[12], r[13],
                 psycopg2.Binary(r[14]) if r[14] else None),
            )
            n += 1
        except psycopg2.errors.UniqueViolation:
            pg_conn.rollback()
    pg_conn.commit()
    return n


def migrate_semantic(sqlite_conn: sqlite3.Connection, pg_conn) -> int:
    """迁移 semantic 表。"""
    cur = sqlite_conn.cursor()
    cur.execute(
        'SELECT id, subject, predicate, "object", confidence, first_seen, last_seen,'
        " evidence, shareable, account_id, persona_id, team_id, embedding"
        " FROM semantic")
    rows = cur.fetchall()
    if not rows:
        return 0

    pg_cur = pg_conn.cursor()
    n = 0
    for r in rows:
        try:
            pg_cur.execute(
                """
                INSERT INTO semantic
                (subject, predicate, object, confidence, first_seen, last_seen,
                 evidence, shareable, account_id, persona_id, team_id, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (subject, predicate, object, persona_id, team_id) DO NOTHING
                """,
                (r[1], r[2], r[3], r[4], r[5], r[6], r[7],
                 bool(r[8]), r[9], r[10], r[11],
                 psycopg2.Binary(r[12]) if r[12] else None),
            )
            n += 1
        except psycopg2.errors.UniqueViolation:
            pg_conn.rollback()
    pg_conn.commit()
    return n


def migrate_relational(sqlite_conn: sqlite3.Connection, pg_conn) -> int:
    """迁移 relational 表（多人格叙事分档：每 persona_id 一行）。

    SQLite 侧兼容两种形态：新形态带 persona_id 列（逐行迁），旧形态单行
    id=1（整行归 _default）。PG 侧 upsert 按 persona_id 冲突（幂等可重跑）。
    """
    cur = sqlite_conn.cursor()
    cols = {r[1] for r in cur.execute("PRAGMA table_info(relational)").fetchall()}
    if "persona_id" in cols:
        cur.execute("SELECT persona_id, intimacy, trust, open_questions,"
                    " self_narrative, updated_at FROM relational")
        rows = [("_default" if not r[0] else r[0],) + r[1:] for r in cur.fetchall()]
    else:
        cur.execute("SELECT intimacy, trust, open_questions, self_narrative, updated_at"
                    " FROM relational WHERE id=1")
        row = cur.fetchone()
        rows = [("_default",) + row] if row else []
    if not rows:
        return 0

    pg_cur = pg_conn.cursor()
    for pid, intimacy, trust, oq, narr, updated in rows:
        pg_cur.execute(
            """
            INSERT INTO relational (persona_id, intimacy, trust, open_questions, self_narrative, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (persona_id) DO UPDATE SET
                intimacy = EXCLUDED.intimacy,
                trust = EXCLUDED.trust,
                open_questions = EXCLUDED.open_questions,
                self_narrative = EXCLUDED.self_narrative,
                updated_at = EXCLUDED.updated_at
            """,
            (str(pid), intimacy, trust, oq, narr, updated),
        )
    pg_conn.commit()
    return len(rows)


def migrate_audit(sqlite_conn: sqlite3.Connection, pg_conn) -> int:
    """迁移 memory_audit 表。"""
    cur = sqlite_conn.cursor()
    cur.execute("SELECT ts, action, table_name, row_id, reason, actor FROM memory_audit")
    rows = cur.fetchall()
    if not rows:
        return 0

    pg_cur = pg_conn.cursor()
    n = 0
    for r in rows:
        try:
            pg_cur.execute(
                "INSERT INTO memory_audit (ts, action, table_name, row_id, reason, actor)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                r,
            )
            n += 1
        except psycopg2.errors.UniqueViolation:
            pg_conn.rollback()
    pg_conn.commit()
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db-path", default="data/memory/memory.db",
                    help="SQLite memory.db 路径")
    args = ap.parse_args()

    db_path = Path(args.db_path)
    if not db_path.is_file():
        print(f"[migrate] SQLite 库不存在: {db_path}")
        return

    print(f"[migrate] 从 {db_path} 迁移到 PG")

    sqlite_conn = sqlite3.connect(str(db_path))
    cfg = PGConfig.from_env()
    pg_conn = psycopg2.connect(
        host=cfg.host, port=cfg.port, user=cfg.user,
        password=cfg.password, dbname=cfg.dbname,
    )

    try:
        n_ep = migrate_episodic(sqlite_conn, pg_conn)
        print(f"  ✓ episodic: {n_ep} 条")

        n_sem = migrate_semantic(sqlite_conn, pg_conn)
        print(f"  ✓ semantic: {n_sem} 条")

        n_rel = migrate_relational(sqlite_conn, pg_conn)
        print(f"  ✓ relational: {n_rel} 条")

        n_audit = migrate_audit(sqlite_conn, pg_conn)
        print(f"  ✓ audit: {n_audit} 条")

        print(f"[migrate] 完成，共 {n_ep + n_sem + n_rel + n_audit} 条")
    finally:
        sqlite_conn.close()
        pg_conn.close()


if __name__ == "__main__":
    main()
