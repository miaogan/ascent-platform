"""三层记忆测试：写入过滤、置信度、隔离、遗忘、审计。

验收线（persona-core-design.md §10 的 P3）：
    第二次对话能提到第一次的事 → 检索必须跨会话命中（TestRecallCrossSession）。
安全线（§4.3 / §8）：
    敏感内容拦在写入前（TestWriteFilter）；public 读不到私人记忆（TestIsolation）。

全部用 `:memory:` 库 + 注入时钟，不碰真实文件、不依赖时间。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.memory import (  # noqa: E402
    DEFAULT_TOKEN_BUDGET,
    MemoryStore,
    SensitiveFilter,
    _bump_confidence,
    embed,
)

NOW_MS = 1_000_000          # 固定"当前时间"（毫秒），便于跨天测试
HOUR = 3_600_000


def store(path=":memory:", persona=None, capacity=50_000) -> MemoryStore:
    return MemoryStore(path, persona=persona, clock=lambda: NOW_MS / 1000.0,
                       capacity=capacity)


# ---------------------------------------------------------------- 建表
class TestSchema:
    def test_empty_store(self):
        with store() as m:
            s = m.stats()
            assert s["episodic"] == 0 and s["semantic"] == 0
            assert s["rejected_writes"] == 0

    def test_relational_seeded(self):
        with store() as m:
            rel = m.relational()
            assert rel["intimacy"] == pytest.approx(0.1)
            assert rel["trust"] == pytest.approx(0.5)
            assert rel["self_narrative"] == ""

    def test_file_store_creates_parent_dir(self, tmp_path):
        m = store(tmp_path / "deep" / "mem.db")
        try:
            assert (tmp_path / "deep" / "mem.db").exists()
        finally:
            m.close()

    def test_legacy_db_migrates_persona_team_columns(self, tmp_path):
        """老库（v1.5 之前：semantic/episodic 无 persona_id/team_id 列）打开时平滑迁移。

        钉住的回归：唯一索引曾在 _SCHEMA 里 CREATE，老库 executescript 阶段还没有
        persona_id/team_id 列 → "no such column" 崩在建表之后、迁移之前。现索引改由
        迁移函数在补列后建出，老库能正常打开并补全列。
        """
        import sqlite3
        db = tmp_path / "legacy.db"
        # 手工建一个「旧 schema」：只有 v1.5 前的列 + 三列旧唯一索引
        conn = sqlite3.connect(db)
        conn.executescript("""
        CREATE TABLE episodic(
            id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, session_id TEXT NOT NULL,
            profile TEXT NOT NULL, summary TEXT NOT NULL, detail TEXT, emotion TEXT,
            salience REAL DEFAULT 0.5, shareable INTEGER DEFAULT 0,
            sensitive INTEGER DEFAULT 0, archived INTEGER DEFAULT 0,
            account_id TEXT NOT NULL DEFAULT 'local', embedding BLOB);
        CREATE TABLE semantic(
            id INTEGER PRIMARY KEY, subject TEXT NOT NULL, predicate TEXT NOT NULL,
            "object" TEXT NOT NULL, confidence REAL DEFAULT 0.6,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, evidence TEXT,
            shareable INTEGER DEFAULT 0, account_id TEXT NOT NULL DEFAULT 'local',
            embedding BLOB);
        CREATE UNIQUE INDEX idx_semantic_spo ON semantic(subject, predicate, "object");
        """)
        conn.commit()
        conn.close()

        # 用 MemoryStore 打开老库：应补列 + 重建索引，不抛 no such column
        m = store(db)
        try:
            cols = {r["name"] for r in m._db.execute(
                "PRAGMA table_info(semantic)").fetchall()}
            assert {"persona_id", "team_id"} <= cols
            # 旧三列索引已 drop，新六列唯一索引（+persona+team+env）已建
            idx = {r["name"] for r in m._db.execute(
                "PRAGMA index_list(semantic)").fetchall()}
            assert "idx_semantic_spo" not in idx
            assert "idx_semantic_spo_persona_team_env" in idx
            # 迁移后能正常按 persona/team 维度写入（同 SPO 跨人格共存）
            m.add_fact("我", "喜欢", "同伴", persona_id="alpha", team_id="_default")
            m.add_fact("我", "喜欢", "同伴", persona_id="beta", team_id="team_a")
            bp = m.stats()["by_persona"]["semantic"]
            assert bp.get("alpha", 0) == 1 and bp.get("beta", 0) == 1
        finally:
            m.close()


# ---------------------------------------------------------------- 写入过滤
class TestWriteFilter:
    @pytest.mark.parametrize("text,kind", [
        ("我的身份证是 11010519900307123X", "id_card"),
        ("卡号 6222021234567890123", "bank_card"),
        ("手机号 13812345678", "phone"),
        ("邮箱 zhangsan@example.com", "email"),
        ("我的密码是 hunter2", "password"),
        ("验证码 889900", "secret"),
    ])
    def test_hard_filter_blocks_and_audits(self, text, kind):
        with store() as m:
            r = m.write_episode(session_id="s", user_text=text, reply_text="好的")
            assert r.status == "rejected"
            assert kind in r.reason
            # 绝不落库
            assert m.stats()["episodic"] == 0
            # 但必须留痕，能回答"为什么没记住"
            log = m.audit_log()
            assert log and log[0]["action"] == "reject"
            assert "sensitive_blocked" in log[0]["reason"]

    def test_persona_never_remember_is_enforced(self):
        class FakePersona:
            class memory_policy:                       # noqa: N801
                never_remember = ("客户名单、供应商名称",)

        m = store(persona=FakePersona())
        try:
            r = m.write_episode(session_id="s", user_text="客户名单里有这几个人",
                                reply_text="记下了")
            assert r.status == "rejected"
            assert "persona:客户名单" in r.reason
        finally:
            m.close()

    def test_filter_blocks_facts_too(self):
        with store() as m:
            r = m.add_fact("用户", "的手机号是", "13812345678")
            assert r.status == "rejected"
            assert m.stats()["semantic"] == 0

    def test_soft_sensitive_marked_not_blocked(self):
        """软敏感（位置类）不拦，但打标记，交给 retention_days.sensitive 清理。"""
        with store() as m:
            r = m.write_episode(session_id="s", user_text="我住在某某小区三号楼",
                                reply_text="知道了")
            assert r.status == "written"
            assert r.sensitive == ("address",)

    def test_normal_text_passes(self):
        with store() as m:
            r = m.write_episode(session_id="s", user_text="我喜欢深夜写代码",
                                reply_text="有意思")
            assert r.ok and r.row_id is not None
            assert m.audit_log()[0]["action"] == "write"


# ---------------------------------------------------------------- 置信度
class TestConfidence:
    def test_confidence_bump_rule(self):
        assert _bump_confidence(0.6, 0.6) == pytest.approx(0.8)   # 二次一致
        assert _bump_confidence(0.8, 1.0) == pytest.approx(1.0)   # 用户明确确认
        assert _bump_confidence(0.3, 0.6) == pytest.approx(0.6)   # 首次

    def test_low_confidence_fact_not_in_prompt(self):
        with store() as m:
            m.add_fact("用户", "可能喜欢", "跑步", confidence=0.3)
            res = m.recall("跑步")
            assert all("跑步" not in f.text for f in res.facts)

    def test_fact_upsert_raises_confidence(self):
        with store() as m:
            r1 = m.add_fact("用户", "在写", "数字人项目", confidence=0.6)
            r2 = m.add_fact("用户", "在写", "数字人项目", confidence=0.6)
            assert r1.status == "written" and r2.status == "updated"
            assert r2.row_id == r1.row_id
            res = m.recall("数字人项目")
            hit = [f for f in res.facts if "数字人项目" in f.text]
            assert hit and hit[0].confidence == pytest.approx(0.8)

    def test_audit_records_confirmation(self):
        with store() as m:
            m.add_fact("用户", "在写", "数字人项目")
            m.add_fact("用户", "在写", "数字人项目")
            actions = [a["action"] for a in m.audit_log()]
            assert "update" in actions


# ---------------------------------------------------------------- 检索
class TestRecallCrossSession:
    def test_second_session_remembers_first(self):
        """验收：第二次对话能提到第一次的事。"""
        with store() as m:
            m.write_episode(session_id="dlg-1", user_text="我最近在写一个数字人项目",
                            reply_text="有意思", ts=NOW_MS - 2 * HOUR)
            m.write_episode(session_id="dlg-2", user_text="今天天气不错",
                            reply_text="是啊", ts=NOW_MS - HOUR)
            res = m.recall("还记得我之前在做什么吗", profile="private")
            assert res.text
            assert "数字人项目" in res.text

    def test_recent_high_salience_does_not_need_word_overlap(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="完全无关的词汇组合甲乙丙",
                            reply_text="嗯", salience=0.9, ts=NOW_MS - HOUR)
            res = m.recall("zzz 毫不重叠", profile="private")
            assert any("甲乙丙" in e.text for e in res.episodes)

    def test_relational_row_is_rendered(self):
        with store() as m:
            m.set_relational(intimacy=0.3, open_questions=["还没聊完的事"])
            text = m.recall("随便聊聊").text
            assert "【你和对方的关系】" in text
            assert "还没聊完的事" in text

    def test_token_budget_truncates(self):
        with store() as m:
            for i in range(40):
                m.write_episode(session_id="s", user_text=f"第{i}件值得记住的事，细节很多" * 3,
                                reply_text="记下了", salience=0.9, ts=NOW_MS - HOUR)
            res = m.recall("记得", token_budget=60)
            assert res.truncated is True
            # 预算按 2 字符 ≈ 1 token 估，留 10% 余量
            assert len(res.text) <= 60 * 2 * 1.1

    def test_recall_is_fast_enough(self):
        with store() as m:
            for i in range(300):
                m.write_episode(session_id="s", user_text=f"事件{i}", reply_text="好",
                                ts=NOW_MS - HOUR)
            res = m.recall("事件 100")
            assert res.elapsed_ms < 150, f"检索 {res.elapsed_ms:.1f}ms，超出 150ms 预算"


# ---------------------------------------------------------------- 隔离
class TestIsolation:
    def test_public_cannot_see_private_memory(self):
        """第 3 道校验：public 模式下 shareable=0 的记忆根本取不出来。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="我的家庭细节", reply_text="嗯",
                            shareable=False, ts=NOW_MS - HOUR)
            assert "家庭细节" in m.recall("细节", profile="private").text
            assert "家庭细节" not in m.recall("细节", profile="public").text

    def test_public_sees_shareable_memory(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="我最近在学吉他", reply_text="不错",
                            shareable=True, ts=NOW_MS - HOUR)
            assert "吉他" in m.recall("吉他", profile="public").text

    def test_public_gets_no_relational_section(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="随便", reply_text="好",
                            shareable=True, ts=NOW_MS - HOUR)
            assert m.recall("随便", profile="public").relational == {}
            assert m.recall("随便", profile="private").relational


# ---------------------------------------------------------------- ③ 公开/直播隔离（四维度交汇）
class TestPublicIsolationMultiDim:
    """直播/公开场景的硬隔离：四维度（persona/team/shareable）交汇处的防线。

    核心红线：**public profile 下，无论传什么 persona_id/team_id，都只留
    shareable=true**——团队共享但非公开的私密记忆，永不进直播。
    """

    def test_public_ignores_persona_scope(self):
        """public 即使带上 persona_id，也读不到该人格的非公开私密记忆。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="Alpha的私密创伤",
                            reply_text="嗯", shareable=False,
                            persona_id="alpha", ts=NOW_MS - HOUR)
            r = m.recall("创伤", profile="public", persona_id="alpha")
            assert "创伤" not in r.text
            # private 下本人能读到（对照，证明记忆确实写进去了）
            assert "创伤" in m.recall("创伤", profile="private",
                                      persona_id="alpha").text

    def test_public_ignores_team_scope(self):
        """团队共享但 shareable=false 的记忆（组内可见、对外不播）public 读不到。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="衔尾蛇小队的秘密作战",
                            reply_text="嗯", shareable=False,
                            team_id="team_a", ts=NOW_MS - HOUR)
            # 团队成员 private 能读
            assert "秘密作战" in m.recall("作战", profile="private",
                                        team_id="team_a").text
            # public 带 team_id 也读不到（团队私密 ≠ 对全世界公开）
            r = m.recall("作战", profile="public", team_id="team_a")
            assert "秘密作战" not in r.text

    def test_public_sees_only_shareable_across_dims(self):
        """混合写私密/团队/全局三类，public 只留 shareable 那条。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="私密的事", reply_text="嗯",
                            shareable=False, persona_id="alpha", ts=NOW_MS - HOUR)
            m.write_episode(session_id="s", user_text="团队的事", reply_text="嗯",
                            shareable=False, team_id="team_a", ts=NOW_MS - HOUR)
            m.write_episode(session_id="s", user_text="可以公开的事", reply_text="嗯",
                            shareable=True, persona_id="alpha", ts=NOW_MS - HOUR)
            pub = m.recall("事", profile="public", persona_id="alpha",
                           team_id="team_a")
            assert "可以公开的事" in pub.text
            assert "私密的事" not in pub.text
            assert "团队的事" not in pub.text


# ---------------------------------------------------------------- ④ 检索边界（跨人格/跨团队）
class TestRecallBoundaryMultiDim:
    """多人格/团队维度的检索边界：私密不串人格、团队不串圈、全局人人可读。"""

    def test_private_memory_isolated_across_personas(self):
        """人格 A 的私密记忆，人格 B 检索不到（跨人格硬隔离）。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="Alpha独处的夜晚",
                            reply_text="嗯", shareable=False,
                            persona_id="alpha", ts=NOW_MS - HOUR)
            assert "独处的夜晚" in m.recall("夜晚", persona_id="alpha").text
            assert "独处的夜晚" not in m.recall("夜晚", persona_id="beta").text

    def test_team_memory_shared_within_team_only(self):
        """团队共享记忆：本团队成员可读，非成员读不到。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="小队的篝火夜谈",
                            reply_text="嗯", shareable=False,
                            team_id="team_a", ts=NOW_MS - HOUR)
            # 本团队（成员以 team_id 检索）
            assert "篝火夜谈" in m.recall("夜谈", team_id="team_a").text
            # 非本团队（别的团队）
            assert "篝火夜谈" not in m.recall("夜谈", team_id="other_team").text
            # 完全无团队归属的人格也读不到这条团队私密
            assert "篝火夜谈" not in m.recall("夜谈", persona_id="outsider").text

    def test_shareable_global_readable_by_any_persona(self):
        """shareable=true 的全局记忆，任何人格/团队都能读到（三路并集的全局路）。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="艾欧尼翁的常识",
                            reply_text="嗯", shareable=True,
                            persona_id="alpha", ts=NOW_MS - HOUR)
            for scope in ({"persona_id": "beta"}, {"persona_id": "gamma"},
                          {"team_id": "team_a"}, {}):
                assert "艾欧尼翁" in m.recall("常识", **scope).text

    def test_three_way_union_for_active_persona(self):
        """主导人格的三路并集：私密(本人)+团队共享(本团队)+全局 都能取到。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="Alpha的私事", reply_text="嗯",
                            shareable=False, persona_id="alpha", ts=NOW_MS - HOUR)
            m.write_episode(session_id="s", user_text="小队的共同经历", reply_text="嗯",
                            shareable=False, team_id="team_a", ts=NOW_MS - HOUR)
            m.write_episode(session_id="s", user_text="公开的世界知识", reply_text="嗯",
                            shareable=True, ts=NOW_MS - HOUR)
            r = m.recall("经历", persona_id="alpha", team_id="team_a", top_k=10)
            assert "私事" in r.text and "共同经历" in r.text and "世界知识" in r.text

    def test_no_scope_returns_all_private_legacy(self):
        """缺省 persona_id/team_id（None）= 不按维度收窄（旧行为，单机无感）。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="Alpha的记忆", reply_text="嗯",
                            shareable=False, persona_id="alpha", ts=NOW_MS - HOUR)
            m.write_episode(session_id="s", user_text="Beta的记忆", reply_text="嗯",
                            shareable=False, persona_id="beta", ts=NOW_MS - HOUR)
            # 不传任何 scope：两人都能读到（旧单机行为，不做人格收窄）
            r = m.recall("记忆", top_k=10)
            assert "Alpha的记忆" in r.text and "Beta的记忆" in r.text

    def test_other_persona_private_not_leaked_into_team(self):
        """人格 A 的私密记忆，即便 B 和 A 同团队，B 也读不到 A 的私密（非共享）。"""
        with store() as m:
            m.write_episode(session_id="s", user_text="Alpha没说出口的话",
                            reply_text="嗯", shareable=False,
                            persona_id="alpha", team_id="team_a", ts=NOW_MS - HOUR)
            # Beta同属 team_a，但这是Alpha的私密（persona_id 不匹配、shareable=false）
            r = m.recall("没说出口", persona_id="beta", team_id="team_a")
            assert "没说出口" not in r.text


# ---------------------------------------------------------------- 遗忘
class TestForgetting:
    def test_decay_reduces_salience_without_deleting(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="旧事", reply_text="嗯",
                            salience=0.5, ts=NOW_MS - HOUR)
            n = m.apply_decay(factor=0.5)
            assert n == 1
            # 不删：行还在，但 salience 已降
            assert m.stats()["episodic"] == 1

    def test_decayed_below_threshold_leaves_retrieval(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="会被遗忘的事", reply_text="嗯",
                            salience=0.15, ts=NOW_MS - 5 * HOUR)
            m.apply_decay(factor=0.1)          # 0.15 → 0.015 < 0.1
            res = m.recall("会被遗忘的事")
            assert all("会被遗忘" not in e.text for e in res.episodes)
            assert m.stats()["episodic"] == 1   # 只是不再可检索
            assert any(a["reason"] == "decay" for a in m.audit_log())

    def test_sensitive_expiry_deletes(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="我在某某小区住",
                            reply_text="嗯", ts=NOW_MS - 40 * 24 * HOUR)
            assert m.expire_sensitive(days=30) == 1
            assert m.stats()["episodic"] == 0
            assert any(a["reason"] == "sensitive_expired" for a in m.audit_log())

    def test_sensitive_not_expired_before_deadline(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="我在某某小区住",
                            reply_text="嗯", ts=NOW_MS - HOUR)
            assert m.expire_sensitive(days=30) == 0

    def test_capacity_archives_oldest_low_salience(self):
        with store() as m:
            m.write_episode(session_id="s", user_text="重要的一件大事",
                            reply_text="嗯", salience=0.9, ts=NOW_MS - HOUR)
            m.write_episode(session_id="s", user_text="不重要的小事",
                            reply_text="嗯", salience=0.2, ts=NOW_MS - 2 * HOUR)
            assert m.enforce_capacity(cap=1) == 1
            assert m.stats()["archived"] == 1
            assert "不重要的小事" not in m.recall("小事").text
            assert any(a["reason"] == "capacity_archive" for a in m.audit_log())

    def test_delete_leaves_audit_trail(self):
        with store() as m:
            r = m.write_episode(session_id="s", user_text="要删掉的事", reply_text="嗯")
            assert m.delete("episodic", r.row_id)
            assert m.stats()["episodic"] == 0
            entry = m.audit_log()[0]
            assert entry["action"] == "delete" and entry["actor"] == "user"

    def test_delete_rejects_unknown_table(self):
        with store() as m:
            with pytest.raises(ValueError):
                m.delete("memory_audit", 1)


# ---------------------------------------------------------------- 向量
class TestEmbed:
    def test_deterministic_across_calls(self):
        assert np.allclose(embed("数字人项目"), embed("数字人项目"))

    def test_unit_norm(self):
        assert np.linalg.norm(embed("一些中文内容")) == pytest.approx(1.0, abs=1e-5)

    def test_similar_text_closer_than_unrelated(self):
        a = embed("我最近在写数字人项目")
        b = embed("数字人项目的进展")
        c = embed("今天中午吃什么")
        assert float(a @ b) > float(a @ c)


# ---------------------------------------------------------------- embedding 后端
class TestEmbedBackend:
    """②真 embedding：后端可选（默认 crc32 兼容老库），维度是库级属性。"""

    def test_default_backend_is_crc32_256(self):
        with store() as m:
            assert m.embed_dim == 256
            assert type(m._embedder).__name__ == "Crc32Embedder"

    def test_backend_meta_persisted(self, tmp_path):
        db = str(tmp_path / "m.db")
        with MemoryStore(db, clock=lambda: NOW_MS) as m:
            assert m.embed_dim == 256
        # 重开同一库，维度仍读自 meta
        with MemoryStore(db, clock=lambda: NOW_MS) as m2:
            assert m2.embed_dim == 256

    def test_unknown_backend_falls_back_to_crc32(self):
        with MemoryStore(":memory:", clock=lambda: NOW_MS,
                         embed_backend="no-such-backend") as m:
            assert m.embed_dim == 256
            assert type(m._embedder).__name__ == "Crc32Embedder"

    def test_dim_mismatch_raises(self, tmp_path):
        """crc32 库（256 维）用 sentence 后端（512 维）开 → 报维度错，防点积崩。"""
        db = str(tmp_path / "m.db")
        with MemoryStore(db, clock=lambda: NOW_MS):  # 默认 crc32，写 meta=256
            pass
        with pytest.raises(ValueError, match="维度不匹配"):
            MemoryStore(db, clock=lambda: NOW_MS, embed_backend="sentence")

    def test_recall_works_with_backend(self):
        """默认后端下写入→召回端到端仍通（不依赖真模型）。"""
        with store() as m:
            m.write_episode(session_id="s1", user_text="我在写数字人项目",
                            reply_text="进展不错")
            m.add_fact("我", "喜欢", "编程", shareable=True)
            r = m.recall("数字人", top_k=3)
            assert len(r.episodes) >= 1 or len(r.facts) >= 1

    def test_sentence_backend_dim(self):
        """sentence 后端申报 512 维（不加载模型，只看维度契约）。"""
        from libs.memory import SentenceEmbedder
        assert SentenceEmbedder.dim == 512


# ---------------------------------------------------------------- 过滤器单元
class TestFilterUnit:
    def test_extra_keywords_exposed(self):
        f = SensitiveFilter(["身份证号、银行卡号、密码"])
        assert "身份证号、银行卡号、密码" in f.extra_keywords

    def test_no_persona_is_fine(self):
        assert SensitiveFilter.from_persona(None).check("普通一句话").blocked is False

    def test_default_budget_is_documented(self):
        assert DEFAULT_TOKEN_BUDGET == 400
