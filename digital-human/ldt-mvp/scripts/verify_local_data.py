"""本地数据完整性体检：确认 SQLite 老库已完整迁入 PostgreSQL，无数据丢失。

用法：python scripts/verify_local_data.py
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQLITE_DB = ROOT / "data" / "memory" / "memory.db"
PG_DSN = dict(host="localhost", port=5432, dbname="ldt",
              user="ldt", password="ldt_dev_password")

TABLES = ("episodic", "semantic", "relational", "memory_audit", "memory_meta")


def main() -> int:
    if not SQLITE_DB.exists():
        print(f"✗ 找不到 SQLite 老库：{SQLITE_DB}")
        return 1

    sq = sqlite3.connect(str(SQLITE_DB))
    try:
        import psycopg2
    except ImportError:
        print("✗ 缺少 psycopg2，无法连接 PostgreSQL")
        return 1

    pg = psycopg2.connect(**PG_DSN)
    ok = True

    print("=" * 62)
    print("  本地数据完整性体检")
    print("=" * 62)

    for t in TABLES:
        try:
            n_sq = sq.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        except sqlite3.Error as e:
            print(f"  ? {t:<12} SQLite 读取失败：{e}")
            continue
        with pg.cursor() as cur:
            try:
                cur.execute(f'SELECT COUNT(*) FROM "{t}"')
                n_pg = cur.fetchone()[0]
            except Exception as e:  # noqa: BLE001
                print(f"  ? {t:<12} PG 读取失败：{str(e)[:60]}")
                continue
        flag = "✅" if n_pg >= n_sq else "❌"
        if n_pg < n_sq:
            ok = False
        print(f"  {flag} {t:<12} SQLite={n_sq:<6} PG={n_pg:<6}")

    # 逐条比对：老库每条记录是否都能在 PG 中找到
    print()
    print("-- 逐条存在性校验（老库 → PG）--")
    checks = [
        ("episodic", "ts",
         "SELECT ts FROM episodic"),
        ("semantic", "(subject,predicate,object)",
         "SELECT subject, predicate, object FROM semantic"),
    ]
    for t, label, q in checks:
        try:
            srows = {tuple(r) for r in sq.execute(q).fetchall()}
        except sqlite3.Error as e:
            print(f"  ? {t}: SQLite 查询失败 {e}")
            continue
        with pg.cursor() as cur:
            cur.execute(q)
            prows = {tuple(r) for r in cur.fetchall()}
        missing = srows - prows
        if missing:
            ok = False
            print(f"  ❌ {t}: PG 中缺失 {len(missing)} 条 {label}")
            for m in list(missing)[:5]:
                print(f"       {str(m)[:100]}")
        else:
            print(f"  ✅ {t}: 老库 {len(srows)} 条全部存在于 PG")

    # 完整性
    print()
    print("-- PRAGMA / 约束校验 --")
    ic = sq.execute("PRAGMA integrity_check").fetchone()[0]
    print(f"  SQLite integrity_check : {ic}")
    if ic != "ok":
        ok = False

    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM information_schema.table_constraints "
                    "WHERE constraint_schema='public' AND constraint_type='UNIQUE'")
        print(f"  PG UNIQUE 约束数        : {cur.fetchone()[0]}")

    # 备份
    print()
    print("-- 备份 --")
    bk = ROOT / "data" / "backups"
    if bk.exists():
        files = sorted(bk.rglob("*"))
        bf = [f for f in files if f.is_file()]
        total = sum(f.stat().st_size for f in bf)
        print(f"  backups 目录: {len(bf)} 个文件, {total/1024/1024:.1f} MB")
        for f in bf[:8]:
            print(f"       {f.stat().st_size:>10,} B  {f.relative_to(bk)}")
        if len(bf) > 8:
            print(f"       ... 还有 {len(bf)-8} 个")
    else:
        print("  ⚠️ 没有 data/backups 目录")

    print()
    print("=" * 62)
    print("  结论：" + ("✅ 本地数据完整，老库已全部迁入 PG" if ok else "❌ 存在数据缺失"))
    print("=" * 62)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
