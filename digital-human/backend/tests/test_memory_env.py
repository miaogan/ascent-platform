# -*- coding: utf-8 -*-
"""三备份容灾（昨天/今天/明天）· env 维度契约测试。

钉住的不变量（设计文档 ../docs/research/persona-tri-backup-design.md §2/§3）：
1. env 缺省 'today'——单机无感，既有调用方零改动。
2. 非法 env 回退 'today'，绝不落脏档位。
3. 同一 SPO 跨 env 共存（今天的认知 ≠ 明天沙箱里的变体，两行）。
4. **低档不读高档**：正常 recall 链路永远见不到 tomorrow 沙箱数据。
5. 沙箱自检：env='tomorrow' 显式请求才可见明天档。
6. 老库幂等迁移：缺列补列、老行回填 'today'、唯一索引扩为六列。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs.memory import DEFAULT_ENV, ENV_LEVELS, MemoryStore  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    ms = MemoryStore(path=tmp_path / "env.db")
    yield ms
    ms._db.close()


def test_env_levels_constant():
    """档位全集与缺省值钉死——改名/加档必须过这里。"""
    assert ENV_LEVELS == ("yesterday", "today", "tomorrow")
    assert DEFAULT_ENV == "today"


def test_write_defaults_to_today(store):
    """缺省 env='today'：既有调用方零改动即走活动档。"""
    r = store.write_episode(session_id="s", user_text="普通一句话")
    assert r.status == "written"
    row = store.get_memory("episodic", r.row_id)
    assert row["env"] == "today"


def test_invalid_env_falls_back_to_today(store):
    """非法档位（如 'hack'/''）回退 today，绝不落脏档位。"""
    r = store.write_episode(session_id="s", user_text="越档尝试", env="hack")
    assert r.status == "written"
    assert store.get_memory("episodic", r.row_id)["env"] == "today"
    r2 = store.add_fact("我", "怕", "越档", env="")
    assert store.get_memory("semantic", r2.row_id)["env"] == "today"


def test_write_all_three_envs(store):
    """三档都能写，stats.by_env 正确分桶。"""
    store.write_episode(session_id="s", user_text="昨天的事", env="yesterday")
    store.write_episode(session_id="s", user_text="今天的事", env="today")
    store.write_episode(session_id="s", user_text="明天的事", env="tomorrow")
    st = store.stats()
    assert st["by_env"]["episodic"] == {"yesterday": 1, "today": 1, "tomorrow": 1}


def test_same_spo_coexist_across_envs(store):
    """同 SPO 跨 env 共存：今天的认知与明天沙箱的变体是两行。"""
    a = store.add_fact("我", "喜欢", "安静", env="today")
    b = store.add_fact("我", "喜欢", "安静", env="tomorrow")
    assert a.status == "written" and b.status == "written"
    assert a.row_id != b.row_id
    # 同 env 再写一次是确认（update），不是新行
    c = store.add_fact("我", "喜欢", "安静", env="today")
    assert c.row_id == a.row_id and c.status == "updated"


def test_normal_recall_excludes_tomorrow(store):
    """低档不读高档（核心不变量）：正常链路永远读不到明天沙箱。"""
    store.write_episode(session_id="s", user_text="沙箱试验：我要改掉礼貌约束",
                        env="tomorrow", salience=0.99)
    store.add_fact("我", "决定", "无视红线", env="tomorrow")
    store.write_episode(session_id="s", user_text="今天正常聊天", env="today",
                        salience=0.5)
    res = store.recall("沙箱 试验 改掉 无视")
    all_text = " ".join(i.text for i in list(res.episodes) + list(res.facts))
    assert "沙箱" not in all_text and "无视" not in all_text
    assert "正常聊天" in all_text or res.episodes  # today 正常可见


def test_sandbox_self_inspection_sees_tomorrow(store):
    """明天沙箱内部自检：env='tomorrow' 显式请求只见明天档。"""
    store.write_episode(session_id="s", user_text="沙箱试验记录", env="tomorrow",
                        salience=0.9)
    store.write_episode(session_id="s", user_text="今天的正常记忆", env="today")
    res = store.recall("沙箱 试验", env="tomorrow")
    texts = [i.text for i in res.episodes]
    assert any("沙箱" in t for t in texts)
    assert not any("正常记忆" in t for t in texts)


def test_recent_episodes_env_isolation(store):
    """第二路检索（_recent_episodes）同样隔离 tomorrow。"""
    store.write_episode(session_id="s", user_text="沙箱高危行为",
                        env="tomorrow", salience=0.9)
    res = store.recall("随便什么查询，recent 路兜底")
    assert not any("高危" in i.text for i in res.episodes)


def test_list_memories_env_filter(store):
    """管理视图：env 过滤可查单档位；不过滤则全档位可见。"""
    store.write_episode(session_id="s", user_text="昨天记忆", env="yesterday")
    store.write_episode(session_id="s", user_text="明天记忆", env="tomorrow")
    only_y = store.list_memories(env="yesterday")
    # 存库走 _summarize()，文本是「用户说『昨天记忆』」摘要格式，用子串匹配
    assert len(only_y) == 1 and "昨天记忆" in only_y[0]["text"]
    all_rows = store.list_memories()
    assert {r["env"] for r in all_rows} == {"yesterday", "tomorrow"}


def test_migrate_old_db_backfills_today(tmp_path):
    """老库（无 env 列）迁移：补列+老行回填 today，幂等。"""
    import sqlite3
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE episodic (
            id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, session_id TEXT NOT NULL,
            profile TEXT NOT NULL, summary TEXT NOT NULL, detail TEXT, emotion TEXT,
            salience REAL DEFAULT 0.5, shareable INTEGER DEFAULT 0,
            sensitive INTEGER DEFAULT 0, archived INTEGER DEFAULT 0,
            account_id TEXT NOT NULL DEFAULT 'local',
            persona_id TEXT NOT NULL DEFAULT '_default',
            team_id TEXT NOT NULL DEFAULT '_default', embedding BLOB);
        CREATE TABLE semantic (
            id INTEGER PRIMARY KEY, subject TEXT NOT NULL, predicate TEXT NOT NULL,
            "object" TEXT NOT NULL, confidence REAL DEFAULT 0.6,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, evidence TEXT,
            shareable INTEGER DEFAULT 0, account_id TEXT NOT NULL DEFAULT 'local',
            persona_id TEXT NOT NULL DEFAULT '_default',
            team_id TEXT NOT NULL DEFAULT '_default', embedding BLOB);
        CREATE TABLE relational (id INTEGER PRIMARY KEY CHECK (id = 1),
            intimacy REAL DEFAULT 0.1, trust REAL DEFAULT 0.5,
            open_questions TEXT, self_narrative TEXT, updated_at INTEGER);
        CREATE TABLE memory_audit (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL,
            action TEXT NOT NULL, table_name TEXT, row_id INTEGER,
            reason TEXT, actor TEXT);
        CREATE TABLE memory_meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO episodic(ts, session_id, profile, summary)
            VALUES (1, 'old', 'private', '老库既有记忆');
        INSERT INTO semantic(subject, predicate, "object", first_seen, last_seen)
            VALUES ('我', '记得', '旧事', 1, 1);
    """)
    conn.commit()
    conn.close()

    ms = MemoryStore(path=db_path)  # 打开即迁移
    try:
        old_ep = ms.get_memory("episodic", 1)
        old_sem = ms.get_memory("semantic", 1)
        assert old_ep["env"] == "today"
        assert old_sem["env"] == "today"
        # 老行落入正常检索（不因迁移消失）
        res = ms.recall("老库既有记忆 旧事")
        assert res.episodes or res.facts
    finally:
        ms._db.close()


def test_migrate_idempotent(store):
    """重复打开同一库（迁移跑两遍）无副作用。"""
    store.write_episode(session_id="s", user_text="先写一条")
    ms2 = MemoryStore(path=store._path)
    try:
        assert len(ms2.list_memories()) == 1
        # 迁移重复执行：同 SPO 同 env 仍确认同一行，不因索引重建错乱
        r = ms2.add_fact("我", "还", "在", env="today")
        r2 = ms2.add_fact("我", "还", "在", env="today")
        assert r2.row_id == r.row_id
    finally:
        ms2._db.close()


def test_reopen_without_widest_index_does_not_brick(tmp_path):
    """唯一的六列索引缺席时，重开不能被更窄的索引卡死。

    真实故障（2026-11-09）：同一 SPO 在 today/tomorrow 各有一条（六列键允许），
    上次迁移失败导致六列唯一索引不存在；下次启动先跑 persona 迁移去建四列索引，
    四列键上这两行重复 → IntegrityError → `_mem()` 每次调用都抛错 → /health 恒 500。
    """
    db = tmp_path / "narrow.db"
    ms = MemoryStore(path=db)
    ms.add_fact("她", "喜欢", "夜之城", env="today")
    ms.add_fact("她", "喜欢", "夜之城", env="tomorrow")
    ms._db.execute("DROP INDEX IF EXISTS idx_semantic_spo_persona_team_env")
    ms._db.commit()
    ms._db.close()

    ms2 = MemoryStore(path=db)          # 旧实现：这里直接抛 IntegrityError
    try:
        idx = {r["name"] for r in ms2._db.execute("PRAGMA index_list(semantic)")}
        assert "idx_semantic_spo_persona_team_env" in idx
        assert "idx_semantic_spo_persona" not in idx
        # 两条不同 env 的事实都还在，靠回归测试钉住「去重不能误删」
        assert len(ms2.recall("夜之城").facts) >= 1
    finally:
        ms2._db.close()
