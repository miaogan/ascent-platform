"""把 SQLite 老库里有、但 PostgreSQL 里没有的记忆补迁进去。

起因：全量体检发现 `episodic` 老库 83 条 / PG 195 条，逐条比对后确认
      有 1 条（ts=1792862861711，即老库最后一条）在迁移边界被漏掉了。

匹配键：episodic 用 (ts, summary)，semantic 用 (subject, predicate, object)。
重复执行安全（幂等：每次重新比对，已有的一律跳过）。

用法：
    python scripts/backfill_missing_memory.py          # 干跑，只报告不写入
    python scripts/backfill_missing_memory.py --apply   # 真正补迁
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQLITE_DB = ROOT / "data" / "memory" / "memory.db"
PG_DSN = dict(host="localhost", port=5432, dbname="ldt",
              user="ldt", password="ldt_dev_password")

# 表 -> (主键比对 SQL, 缺失时插入的列, 占位符)
EPISODIC_COLS = [
    "ts", "session_id", "profile", "summary", "detail", "emotion",
    "salience", "shareable", "sensitive", "archived",
    "account_id", "persona_id", "team_id", "embedding", "env",
]
SEMANTIC_COLS = [
    "subject", "predicate", "object", "confidence", "first_seen",
    "last_seen", "evidence", "shareable", "embedding",
    "account_id", "persona_id", "team_id", "env",
]


BOOL_COLS = {"shareable", "sensitive", "archived"}


def fetch_sqlite(sq: sqlite3.Connection, table: str, cols: list[str]) -> list[tuple]:
    sql = "SELECT %s FROM \"%s\"" % (", ".join('"%s"' % c for c in cols), table)
    out = []
    for r in sq.execute(sql).fetchall():
        vals = []
        for c, v in zip(cols, tuple(r)):
            # SQLite 存 0/1，PG 对应列是 boolean，必须显式转换
            vals.append(bool(v) if c in BOOL_COLS and v is not None else v)
        out.append(tuple(vals))
    return out


def fetch_pg(cur, table: str, cols: list[str]) -> list[tuple]:
    sql = "SELECT %s FROM \"%s\"" % (", ".join('"%s"' % c for c in cols), table)
    cur.execute(sql)
    return [tuple(r) for r in cur.fetchall()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写入 PG（默认干跑）")
    args = ap.parse_args(argv)

    if not SQLITE_DB.exists():
        print(f"✗ 找不到 SQLite 老库：{SQLITE_DB}")
        return 1

    sq = sqlite3.connect(str(SQLITE_DB))
    try:
        import psycopg2
    except ImportError:
        print("✗ 缺少 psycopg2")
        return 1
    pg = psycopg2.connect(**PG_DSN)

    print("=" * 62)
    print("  缺失记忆补迁（SQLite → PostgreSQL）")
    print("=" * 62)

    plans = []

    # episodic：键 = (ts, summary)
    srows = fetch_sqlite(sq, "episodic", EPISODIC_COLS)
    with pg.cursor() as cur:
        prows = fetch_pg(cur, "episodic", EPISODIC_COLS)
    ihave = {(r[0], r[3]) for r in prows}  # ts, summary
    for r in srows:
        if (r[0], r[3]) not in ihave:
            plans.append(("episodic", r))

    # semantic：键 = (subject, predicate, object)
    srows2 = fetch_sqlite(sq, "semantic", SEMANTIC_COLS)
    with pg.cursor() as cur:
        prows2 = fetch_pg(cur, "semantic", SEMANTIC_COLS)
    ihave2 = {(r[0], r[1], r[2]) for r in prows2}
    for r in srows2:
        if (r[0], r[1], r[2]) not in ihave2:
            plans.append(("semantic", r))

    if not plans:
        print("  ✅ 没有缺失，无需补迁")
        return 0

    print(f"  发现 {len(plans)} 条待补迁：\n")
    for tbl, r in plans:
        preview = str(r[3] if tbl == "episodic" else (r[0], r[1], r[2]))[:90]
        print(f"   - [{tbl}] ts={r[0]}  {preview}")

    if not args.apply:
        print("\n  （干跑模式，未写入。加 --apply 执行补迁）")
        return 0

    inserted = 0
    with pg.cursor() as cur:
        for tbl, r in plans:
            cols = EPISODIC_COLS if tbl == "episodic" else SEMANTIC_COLS
            ph = ", ".join(["%s"] * len(cols))
            col_sql = ", ".join('"%s"' % c for c in cols)
            cur.execute(
                f'INSERT INTO "{tbl}" ({col_sql}) VALUES ({ph}) '
                f'ON CONFLICT DO NOTHING',
                list(r),
            )
            inserted += cur.rowcount
    pg.commit()
    print(f"\n  ✅ 已插入 {inserted} 条")

    # 复核
    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM episodic")
        n1 = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM semantic")
        n2 = cur.fetchone()[0]
    print(f"  补迁后 PG：episodic={n1}  semantic={n2}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
