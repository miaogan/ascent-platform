# -*- coding: utf-8 -*-
"""三备份容灾 · 批 2：快照 / 每日归档 / 完整回退 契约测试。

钉住的不变量（设计文档 persona-tri-backup-design.md §2.1/§3/§8 批 2）：
1. 快照 = 人格六段 + 记忆三层全量，落 data/backups/snapshots/<id>/（meta 可读）。
2. 昨天=锚点：快照**只增不改**，回退不删快照，可反复回退。
3. 完整回退（用户拍板）：人格+记忆整份退回，audit 链保留且回退动作本身留痕。
4. 归档只动 today→yesterday：tomorrow 沙箱永不参与（流转律 1）；幂等（水位不重复归档）。
5. 回退后 env 隔离仍成立：正常 recall 依然看不到 tomorrow（批 1 不变量不被批 2 破坏）。

SQLite 用 tmp_path 隔离实测；PG 后端同 API（容器在跑时经 restore/archive 用例覆盖）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
import yaml  # noqa: E402

from libs import backup as bk  # noqa: E402
from libs.memory import MemoryStore  # noqa: E402


# ================================================================ fixtures
@pytest.fixture()
def store(tmp_path):
    ms = MemoryStore(path=tmp_path / "snap.db")
    yield ms
    ms._db.close()


@pytest.fixture()
def snap_root(tmp_path):
    return tmp_path / "snapshots"


@pytest.fixture()
def persona_yaml(tmp_path):
    """造一份能过安全校验的最小人格档案（six sections）。"""
    return {
        "identity": {"name": "快照测试体", "self_description": "测试用最小人格",
                     "origin": "本机生成"},
        "voice": {"base_tone": "平静克制", "forbidden_phrases": ["客服腔"]},
        "values": ["诚实优先"],
        "boundaries": {"never_claim_human": True,
                       "refuse_when_asked_if_ai": "我是 AI 助手"},
        "memory_policy": {"never_remember": ["别人的身份证号"]},
        "profiles": {
            "private": {"openness": 0.5, "self_disclosure": "medium",
                        "may_ask_personal": True},
            "public": {"openness": 0.3, "self_disclosure": "low",
                       "may_ask_personal": False, "must_disclose_ai": True},
        },
    }


def _seed(ms: MemoryStore) -> None:
    """标准三档数据：today 3 条 episodic + 1 条 semantic；tomorrow 1+1；yesterday 0+1。"""
    ms.write_episode(session_id="s1", user_text="今天的第一次对话", env="today")
    ms.write_episode(session_id="s2", user_text="今天的第二次对话", env="today")
    ms.add_fact("我", "喜欢", "安静", env="today", confidence=0.7)
    ms.write_episode(session_id="s3", user_text="沙箱试验记录", env="tomorrow")
    ms.add_fact("我", "决定", "试新策略", env="tomorrow")
    ms.add_fact("我", "记得", "旧约定", env="yesterday")


# ================================================================ 快照创建
class TestCreateSnapshot:
    def test_snapshot_writes_all_files(self, store, snap_root, tmp_path):
        _seed(store)
        meta = bk.create_snapshot("_default", store, root=snap_root)
        d = snap_root / meta["snapshot_id"]
        assert (d / "meta.json").is_file()
        assert (d / "persona__default.yaml").is_file()
        assert (d / "memory_episodic.jsonl").is_file()
        assert (d / "memory_semantic.jsonl").is_file()
        assert (d / "memory_relational.json").is_file()
        assert meta["rows"] == {"episodic": 3, "semantic": 3}

    def test_snapshot_meta_has_git_commit(self, store, snap_root):
        meta = bk.create_snapshot("_default", store, root=snap_root, note="打锚")
        assert meta["note"] == "打锚"
        # 在 git 仓库内运行时应有 commit 短哈希；非 git 环境允许空
        assert isinstance(meta["git_commit"], str)

    def test_snapshot_in_memory_persona_from_yaml(self, store, snap_root,
                                                  tmp_path, persona_yaml):
        """无 PG 场景：人格从 data/personas/<id>/persona.yaml 导出。"""
        pdir = tmp_path / "personas" / "alice"
        pdir.mkdir(parents=True)
        (pdir / "persona.yaml").write_text(
            yaml.safe_dump(persona_yaml, allow_unicode=True), encoding="utf-8")
        meta = bk.create_snapshot("alice", store, root=snap_root,
                                  personas_root=tmp_path / "personas")
        d = snap_root / meta["snapshot_id"]
        text = (d / "persona_alice.yaml").read_text(encoding="utf-8")
        assert "快照测试体" in text

    def test_snapshot_same_second_suffix(self, store, snap_root):
        """同秒连打两发：+NN 退避后缀保证目录不冲突、id 仍合法可列举。"""
        m1 = bk.create_snapshot("_default", store, root=snap_root)
        m2 = bk.create_snapshot("_default", store, root=snap_root)
        assert m1["snapshot_id"] != m2["snapshot_id"]
        snaps = bk.list_snapshots(root=snap_root)
        assert {s["snapshot_id"] for s in snaps} == {
            m1["snapshot_id"], m2["snapshot_id"]}

    def test_invalid_persona_id_rejected(self, store, snap_root):
        with pytest.raises(bk.SnapshotError):
            bk.create_snapshot("../evil", store, root=snap_root)

    def test_missing_persona_rejected(self, store, snap_root, tmp_path):
        """无 PG 且无 YAML 且旧单份兜底也指不到 → 报错（不会生成空快照）。"""
        import libs.persona as _pa
        monkey_free = tmp_path / "personas-empty"
        monkey_free.mkdir()
        # persona_yaml_path 兜底链最终读 DEFAULT_PATH（真实仓库里存在），
        # 这里把 DEFAULT_PATH 指到空目录模拟「什么档案都没有」的环境。
        orig_default = _pa.DEFAULT_PATH
        _pa.DEFAULT_PATH = tmp_path / "no-such-persona.yaml"
        try:
            with pytest.raises(bk.SnapshotError):
                bk.create_snapshot("ghost", store, root=snap_root,
                                   personas_root=monkey_free)
        finally:
            _pa.DEFAULT_PATH = orig_default


# ================================================================ 快照列举/读取
class TestListAndLoad:
    def test_list_newest_first_and_filter(self, store, snap_root):
        bk.create_snapshot("_default", store, root=snap_root, note="a")
        bk.create_snapshot("_default", store, root=snap_root, note="b")
        snaps = bk.list_snapshots(root=snap_root)
        assert len(snaps) == 2
        assert snaps[0]["note"] == "b"              # 新→旧
        assert snaps[0]["snapshot_id"] > snaps[1]["snapshot_id"]
        # persona 过滤
        assert bk.list_snapshots(persona_id="nonexist", root=snap_root) == []

    def test_load_snapshot_roundtrip(self, store, snap_root):
        _seed(store)
        meta = bk.create_snapshot("_default", store, root=snap_root)
        snap = bk.load_snapshot(meta["snapshot_id"], root=snap_root)
        assert snap["persona"]["persona_id"] == "_default"
        # 快照是**全量**（不分档位）：episodic 2(today)+1(tomorrow)、semantic 3 档各 1
        assert len(snap["memory"]["episodic"]) == 3
        assert len(snap["memory"]["semantic"]) == 3
        # relational 快照格式 v2：{persona_id: state} 嵌套（多人格叙事分档）
        assert "intimacy" in snap["memory"]["relational"]["_default"]
        # 摘要格式由 _summarize 决定，子串断言
        assert any("今天" in r["summary"] for r in snap["memory"]["episodic"])

    def test_load_bad_id_rejected(self, snap_root):
        with pytest.raises(bk.SnapshotError):
            bk.load_snapshot("../../etc")
        with pytest.raises(bk.SnapshotError):
            bk.load_snapshot("20990101-000000", root=snap_root)  # 不存在


# ================================================================ 完整回退
class TestRestore:
    def test_full_rollback_undoes_mutation(self, store, snap_root):
        """核心闭环：快照 → 暴走写坏 → 回退 → 记忆回到快照时点。"""
        _seed(store)
        meta = bk.create_snapshot("_default", store, root=snap_root)
        before = store.stats()
        # —— 暴走：狂写 5 条 today ——
        for i in range(5):
            store.write_episode(session_id="rogue", user_text=f"暴走输出{i}", env="today")
        store.add_fact("我", "决定", "无视红线", env="today")
        rogue = store.stats()
        assert rogue["episodic"] == before["episodic"] + 5
        # —— 完整回退 ——
        out = bk.restore_snapshot(meta["snapshot_id"], store, root=snap_root)
        assert out["persona_id"] == "_default"
        assert out["memory_restored"] == {"episodic": 3, "semantic": 3}
        after = store.stats()
        assert after["episodic"] == before["episodic"]
        assert after["semantic"] == before["semantic"]
        texts = " ".join(r["text"] for r in store.list_memories(kind="episodic"))
        assert "暴走输出" not in texts and "无视红线" not in texts.replace("user说", "")

    def test_rollback_preserves_env_isolation(self, store, snap_root):
        """回退后批 1 不变量仍在：正常 recall 看不到 tomorrow。"""
        _seed(store)
        meta = bk.create_snapshot("_default", store, root=snap_root)
        store.restore_all({"episodic": [], "semantic": []})   # 模拟记忆全损
        bk.restore_snapshot(meta["snapshot_id"], store, root=snap_root)
        res = store.recall("沙箱 试验")
        assert not any("沙箱" in i.text for i in res.episodes)
        # tomorrow 档 1 episodic + 1 semantic 全部回来，且仍隔离
        rows = store.list_memories(env="tomorrow")
        assert len(rows) == 2
        assert any("沙箱" in r["text"] for r in rows)

    def test_rollback_keeps_audit_chain(self, store, snap_root):
        """audit 链不因回退清空，且回退动作本身留痕。"""
        _seed(store)
        store.write_episode(session_id="s", user_text="产生一条审计")   # 有 write audit
        meta = bk.create_snapshot("_default", store, root=snap_root)
        n_before = len(store.audit_log(limit=10_000))
        bk.restore_snapshot(meta["snapshot_id"], store, root=snap_root)
        entries = store.audit_log(limit=10_000)
        assert len(entries) >= n_before                          # 只增不减
        assert any(e["action"] == "restore" for e in entries)    # 回退本身留痕
        assert any(e["action"] == "write" for e in entries)      # 历史 write 保留

    def test_rollback_can_repeat(self, store, snap_root):
        """锚点永存：同快照反复回退结果一致。"""
        _seed(store)
        meta = bk.create_snapshot("_default", store, root=snap_root)
        for _ in range(3):
            store.write_episode(session_id="x", user_text="又暴走一次", env="today")
            out = bk.restore_snapshot(meta["snapshot_id"], store, root=snap_root)
            assert out["memory_restored"]["episodic"] == 3
            assert store.stats()["episodic"] == 3

    def test_rollback_restores_persona_yaml(self, store, snap_root, tmp_path,
                                            persona_yaml):
        """YAML 后端：人格六段写回档案文件（PG 不可用时走此链）。"""
        pdir = tmp_path / "personas"
        # 造「被暴走改坏」的档案
        bad = dict(persona_yaml)
        bad["voice"] = dict(persona_yaml["voice"], base_tone="被改坏的语气")
        (pdir / "alice").mkdir(parents=True)
        (pdir / "alice" / "persona.yaml").write_text(
            yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8")
        meta = bk.create_snapshot("alice", store, root=snap_root,
                                  personas_root=pdir)
        # 暴走再改
        (pdir / "alice" / "persona.yaml").write_text(
            yaml.safe_dump(dict(persona_yaml, values=["暴走价值观"]),
                           allow_unicode=True), encoding="utf-8")
        out = bk.restore_snapshot(meta["snapshot_id"], store, root=snap_root,
                                  personas_root=pdir)
        assert out["persona_restored"] is True
        now = yaml.safe_load((pdir / "alice" / "persona.yaml").read_text(encoding="utf-8"))
        assert now["voice"]["base_tone"] == "被改坏的语气"      # 回到快照时点
        assert now["values"] == ["诚实优先"]


# ================================================================ 每日归档
class TestArchive:
    def test_archive_moves_today_to_yesterday(self, store):
        _seed(store)   # today: episodic 2 条 + semantic 1 条
        out = store.archive_today_to_yesterday()
        assert out["episodic"] == 2 and out["semantic"] == 1
        st = store.stats()
        # episodic: yesterday 归档出 2 条（today 仍在——归档是复制不是移动）
        assert st["by_env"]["episodic"]["yesterday"] == 2
        assert st["by_env"]["episodic"]["today"] == 2
        # semantic: yesterday 原有 1 + 归档 1 = 2；today 仍在
        assert st["by_env"]["semantic"]["yesterday"] == 2
        assert st["by_env"]["semantic"]["today"] == 1

    def test_archive_skips_tomorrow(self, store):
        """流转律 1：明天沙箱永不参与归档。"""
        _seed(store)
        store.archive_today_to_yesterday()
        st = store.stats()
        assert st["by_env"]["episodic"]["tomorrow"] == 1
        assert st["by_env"]["semantic"]["tomorrow"] == 1

    def test_archive_idempotent_by_watermark(self, store):
        _seed(store)
        r1 = store.archive_today_to_yesterday()
        r2 = store.archive_today_to_yesterday()
        assert r1["episodic"] == 2 and r2["episodic"] == 0     # 水位推进后零新增
        st = store.stats()
        assert st["by_env"]["episodic"]["yesterday"] == 2

    def test_archive_new_rows_after_watermark(self, store):
        """水位语义：归档后新写的 today 行，下次归档会被捞走。"""
        _seed(store)
        store.archive_today_to_yesterday()
        store.write_episode(session_id="s", user_text="归档后新对话", env="today")
        r2 = store.archive_today_to_yesterday()
        assert r2["episodic"] == 1
        st = store.stats()
        assert st["by_env"]["episodic"]["yesterday"] == 3

    def test_archive_upserts_semantic_latest(self, store):
        """semantic 同键 upsert：today 值变化后，yesterday 跟到最新。"""
        ms = store
        ms.add_fact("我", "喜欢", "安静", env="today", confidence=0.6)
        ms.archive_today_to_yesterday()
        # 同键确认抬升：_bump_confidence 二次一致 → 0.8（门槛公式，非透传 0.9）
        ms.add_fact("我", "喜欢", "安静", env="today", confidence=0.9)
        ms.archive_today_to_yesterday()
        # list_memories 的 semantic 行是 text 拼接（"我 喜欢 安静"），按文本解析
        hits = [r for r in ms.list_memories(kind="semantic", env="yesterday")
                if r["text"].split()[:2] == ["我", "喜欢"] and "安静" in r["text"]]
        assert len(hits) == 1
        assert float(hits[0]["confidence"]) == pytest.approx(0.8)

    def test_archive_records_audit(self, store):
        _seed(store)
        store.archive_today_to_yesterday()
        entries = store.audit_log(limit=100)
        assert any(e["action"] == "archive"
                   and e["reason"] == "today_to_yesterday" for e in entries)


# ================================================================ PG 后端同 API
class TestPGParity:
    def test_pg_backend_has_same_api(self):
        """PG 后端实现同款三方法（接口契约）；无容器时验证方法存在+签名。"""
        from libs.memory_pg import MemoryStorePG
        for name in ("export_all", "restore_all", "archive_today_to_yesterday"):
            assert callable(getattr(MemoryStorePG, name, None)), name
