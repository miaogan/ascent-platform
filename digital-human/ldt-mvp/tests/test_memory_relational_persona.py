"""多人格叙事分档测试（2026-10-25）：relational 表按 persona_id 分行。

验收线：
    - 每人格一份亲密度/信任/自我叙事——「她对他的看法」归属人格，不串档；
    - 旧行为兼容：不带 persona_id 的读写全落 _default（单机无感）；
    - 老库（单行 id=1 CHECK）自动迁移，数据零丢失；
    - recall 按激活人格取它自己的关系行；
    - 快照 v2 格式 {persona_id: state}，旧扁平快照可恢复；
    - SQLite / PG 双后端 parity（ast 签名钉住）。

全部 `:memory:` 库 + 注入时钟，不碰真实文件。
"""
from __future__ import annotations


import inspect
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.memory import DEFAULT_PERSONA, MemoryStore  # noqa: E402

NOW_MS = 1_000_000


def store(path=":memory:") -> MemoryStore:
    return MemoryStore(path, clock=lambda: NOW_MS / 1000.0)


# ---------------------------------------------------------------- 基本分档
class TestPersonaScoped:
    def test_per_persona_isolation(self):
        """两个人格各写各的自我叙事与亲密度，互不可见。"""
        with store() as m:
            m.set_self_narrative("我是诺亚。", persona_id="noah")
            m.set_self_narrative("我是弥央。", persona_id="mio")
            m.set_relational(intimacy=0.8, persona_id="noah")
            m.set_relational(intimacy=0.2, persona_id="mio")
            assert m.relational(persona_id="noah")["self_narrative"] == "我是诺亚。"
            assert m.relational(persona_id="noah")["intimacy"] == 0.8
            assert m.relational(persona_id="mio")["self_narrative"] == "我是弥央。"
            assert m.relational(persona_id="mio")["intimacy"] == 0.2

    def test_default_compat_no_pid(self):
        """不带 persona_id 的旧调用全落 _default——单机旧行为无感。"""
        with store() as m:
            m.set_self_narrative("旧单机叙事")
            m.set_relational(intimacy=0.5, trust=0.7)
            assert m.relational()["self_narrative"] == "旧单机叙事"
            assert m.relational()["intimacy"] == 0.5
            assert m.relational()["trust"] == 0.7
            # None 与 DEFAULT_PERSONA 等价
            assert m.relational(persona_id=None)["intimacy"] == 0.5

    def test_missing_persona_row_returns_defaults(self):
        """没写过的人格返回默认值（不串别人的行，不自动建行）。"""
        with store() as m:
            m.set_self_narrative("只有我有叙事", persona_id="noah")
            rel = m.relational(persona_id="mio")
            assert rel["self_narrative"] == ""
            assert rel["intimacy"] == 0.1 and rel["trust"] == 0.5
            # 默认值读取不建行：再写 mio 时从默认值出发
            m.set_relational(intimacy=0.9, persona_id="mio")
            assert m.relational(persona_id="mio")["intimacy"] == 0.9

    def test_partial_update_keeps_other_fields(self):
        """只调 intimacy 不丢该人格已写的自我叙事。"""
        with store() as m:
            m.set_self_narrative("叙事在", persona_id="noah")
            m.set_relational(intimacy=0.66, persona_id="noah")
            rel = m.relational(persona_id="noah")
            assert rel["self_narrative"] == "叙事在"
            assert rel["intimacy"] == 0.66


# ---------------------------------------------------------------- recall 分档
class TestRecallScoped:
    def test_recall_relational_follows_persona(self):
        """recall 按 persona_id 取该人格自己的关系行。"""
        with store() as m:
            m.set_self_narrative("诺亚的我是谁", persona_id="noah")
            m.set_self_narrative("弥央的我是谁", persona_id="mio")
            r1 = m.recall("随便", persona_id="noah")
            r2 = m.recall("随便", persona_id="mio")
            r3 = m.recall("随便")                       # 旧行为：_default
            assert r1.relational["self_narrative"] == "诺亚的我是谁"
            assert r2.relational["self_narrative"] == "弥央的我是谁"
            assert r3.relational["self_narrative"] == ""

    def test_recall_public_still_empty_relational(self):
        """public profile 恒不注入关系状态（§3.3 硬隔离，分档不放宽）。"""
        with store() as m:
            m.set_self_narrative("私货", persona_id="noah")
            r = m.recall("随便", profile="public", persona_id="noah")
            assert r.relational == {}


# ---------------------------------------------------------------- 老库迁移
class TestLegacyMigration:
    def _legacy_db(self, path):
        """手工造一个旧形态库（单行 id=1 CHECK 约束）。"""
        db = sqlite3.connect(path)
        db.executescript(
            "CREATE TABLE relational ("
            " id INTEGER PRIMARY KEY CHECK (id = 1),"
            " intimacy REAL DEFAULT 0.1,"
            " trust REAL DEFAULT 0.5,"
            " open_questions TEXT,"
            " self_narrative TEXT,"
            " updated_at INTEGER);"
            "INSERT INTO relational(id, intimacy, trust, open_questions,"
            " self_narrative, updated_at) VALUES (1, 0.42, 0.77, '[\"旧问题\"]',"
            " '旧单机叙事', 123)")
        db.commit()
        db.close()

    def test_legacy_single_row_migrates(self, tmp_path):
        """老库打开自动重建为分行形态，数据归 _default 零丢失。"""
        p = str(tmp_path / "legacy.db")
        self._legacy_db(p)
        m = MemoryStore(p, clock=lambda: NOW_MS / 1000.0)
        try:
            rel = m.relational()                       # _default 继承旧数据
            assert rel["intimacy"] == 0.42
            assert rel["trust"] == 0.77
            assert rel["self_narrative"] == "旧单机叙事"
            assert rel["open_questions"] == ["旧问题"]
            # 新形态可用：其他人格照常分档
            m.set_self_narrative("新人格叙事", persona_id="noah")
            assert m.relational(persona_id="noah")["self_narrative"] == "新人格叙事"
            assert m.relational()["self_narrative"] == "旧单机叙事"
        finally:
            m.close()

    def test_migration_idempotent(self, tmp_path):
        """迁移过的库再开一次 no-op（persona_id 列已在）。"""
        p = str(tmp_path / "legacy.db")
        self._legacy_db(p)
        for _ in range(2):
            m = MemoryStore(p, clock=lambda: NOW_MS / 1000.0)
            m.close()
        m = MemoryStore(p, clock=lambda: NOW_MS / 1000.0)
        try:
            assert m.relational()["intimacy"] == 0.42
        finally:
            m.close()


# ---------------------------------------------------------------- 快照格式
class TestSnapshotFormat:
    def test_export_all_nested_v2(self, tmp_path):
        """export_all 的 relational 是 {persona_id: state} 嵌套。"""
        p = str(tmp_path / "s.db")
        with MemoryStore(p, clock=lambda: NOW_MS / 1000.0) as m:
            m.set_self_narrative("诺亚", persona_id="noah")
            m.set_relational(intimacy=0.9, persona_id="noah")
            m.set_self_narrative("默认", persona_id="_default")
            data = m.export_all()
        rel = data["relational"]
        assert set(rel) == {"_default", "noah"}
        assert rel["noah"]["self_narrative"] == "诺亚"
        assert rel["noah"]["intimacy"] == 0.9

    def test_restore_v2_and_legacy_flat(self, tmp_path):
        """restore 吃 v2 嵌套格式；旧扁平格式兼容为 _default。"""
        p = str(tmp_path / "s.db")
        with MemoryStore(p, clock=lambda: NOW_MS / 1000.0) as m:
            m.restore_all({"episodic": [], "semantic": [], "relational": {
                "noah": {"intimacy": 0.88, "self_narrative": "恢复的诺亚"},
                "_default": {"trust": 0.66},
            }})
            assert m.relational(persona_id="noah")["intimacy"] == 0.88
            assert m.relational(persona_id="noah")["self_narrative"] == "恢复的诺亚"
            assert m.relational()["trust"] == 0.66
        # 旧扁平格式（值非 dict）→ 整包归 _default
        with MemoryStore(":memory:", clock=lambda: NOW_MS / 1000.0) as m:
            m.restore_all({"episodic": [], "semantic": [],
                           "relational": {"intimacy": 0.55, "self_narrative": "旧快照"}})
            rel = m.relational()
            assert rel["intimacy"] == 0.55
            assert rel["self_narrative"] == "旧快照"

    def test_backup_roundtrip_two_personas(self, tmp_path):
        """快照→恢复往返：两个人格的关系记忆都回来。"""
        p1, p2 = str(tmp_path / "a.db"), str(tmp_path / "b.db")
        with MemoryStore(p1, clock=lambda: NOW_MS / 1000.0) as src:
            src.set_self_narrative("甲的叙事", persona_id="noah")
            src.set_relational(intimacy=0.7, persona_id="noah")
            src.set_self_narrative("乙的叙事", persona_id="mio")
            snap = src.export_all()
        with MemoryStore(p2, clock=lambda: NOW_MS / 1000.0) as dst:
            dst.restore_all(snap)
            assert dst.relational(persona_id="noah")["self_narrative"] == "甲的叙事"
            assert dst.relational(persona_id="noah")["intimacy"] == 0.7
            assert dst.relational(persona_id="mio")["self_narrative"] == "乙的叙事"


# ---------------------------------------------------------------- 双后端 parity
class TestPGParity:
    def test_signature_parity_with_pg(self):
        """PG 后端三方法签名必须与 SQLite 版一致（字符串比对，防两侧漂移）。"""
        from libs import memory_pg
        for name in ("relational", "set_self_narrative", "set_relational"):
            sq = str(inspect.signature(getattr(MemoryStore, name)))
            pg = str(inspect.signature(getattr(memory_pg.MemoryStorePG, name)))
            assert pg == sq, f"{name} 签名漂移:\n  SQLite: {sq}\n  PG:     {pg}"
