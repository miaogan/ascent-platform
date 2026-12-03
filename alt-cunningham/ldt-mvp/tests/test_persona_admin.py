"""管理 CLI 测试（P6）。

验收线（persona-core-design.md §10 的 P6，§8.1 的三问）：
    1. 它为什么变成现在这样？   → audit / why 能看到 write·update·delete·reject 与 actor
    2. 能不能退回上周的它？     → snapshot create / restore 让 persona + memory 一起回滚
    3. 它记住了什么我不知道的？ → memory list --since 7d 按时间列出全量记忆

不加载任何模型、不起任何服务：只需要一个 SQLite 库和一些临时文件。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs.memory import MemoryStore  # noqa: E402
from scripts import persona_admin as pa  # noqa: E402

CONFIG = str(ROOT / "configs" / "default.yaml")
NOW_MS = 1_000_000_000_000
HOUR = 3_600_000
DAY = 86_400_000


def store(path, clock=lambda: NOW_MS / 1000.0) -> MemoryStore:
    return MemoryStore(path, clock=clock)


def seed(m: MemoryStore) -> None:
    m.write_episode(session_id="s1", user_text="喜欢青色", reply_text="记住了",
                    salience=0.7, shareable=True, ts=NOW_MS - DAY)
    m.write_episode(session_id="s1", user_text="聊了天气", reply_text="是啊",
                    salience=0.4, ts=NOW_MS - 10 * DAY)
    m.write_episode(session_id="s1", user_text="我的手机号 13800138000", reply_text="好",
                    salience=0.5, ts=NOW_MS)
    m.add_fact("阿明", "喜欢", "青色", evidence="ep:1", ts=NOW_MS - DAY)
    m.add_fact("阿明", "住", "杭州", ts=NOW_MS - 1 * DAY)


# ---------------------------------------------------------------- 解析
class TestParseSince:
    def test_none_is_none(self):
        assert pa.parse_since(None, NOW_MS) is None

    @pytest.mark.parametrize("spec,delta", [
        ("7d", 7 * DAY), ("12h", 12 * HOUR), ("30m", 30 * 60_000), ("2w", 14 * DAY),
    ])
    def test_relative_suffixes(self, spec, delta):
        assert pa.parse_since(spec, NOW_MS) == NOW_MS - delta

    def test_epoch_passthrough(self):
        assert pa.parse_since("1700000000000", NOW_MS) == 1700000000000

    def test_small_plain_number_is_hours(self):
        assert pa.parse_since("5", NOW_MS) == NOW_MS - 5 * HOUR

    def test_bad_suffix_raises(self):
        with pytest.raises(ValueError):
            pa.parse_since("7x", NOW_MS)


class TestFmtTs:
    def test_zero_is_dash(self):
        assert pa.fmt_ts(0) == "-" and pa.fmt_ts(None) == "-"

    def test_formats_known_ms(self):
        # 只校验形状，不写死时区（本地时区不同会差几小时）
        import re
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", pa.fmt_ts(NOW_MS))


# ---------------------------------------------------------------- 查询
class TestListMemories:
    def test_kind_filter(self):
        with store(":memory:") as m:
            seed(m)
            ep = m.list_memories(kind="episodic")
            sem = m.list_memories(kind="semantic")
        assert all(r["kind"] == "episodic" for r in ep)
        assert all(r["kind"] == "semantic" for r in sem)
        assert len(sem) == 2

    def test_since_window_excludes_old(self):
        with store(":memory:") as m:
            seed(m)
            recent = m.list_memories(since=pa.parse_since("7d", NOW_MS))
        # 10 天前那条天气对话应被排除
        assert all("天气" not in r["text"] for r in recent)

    def test_profile_filter(self):
        with store(":memory:") as m:
            m.write_episode(session_id="a", user_text="私事", profile="private",
                            reply_text="嗯", ts=NOW_MS)
            m.write_episode(session_id="b", user_text="公开事", profile="public",
                            reply_text="嗯", ts=NOW_MS)
            pri = m.list_memories(kind="episodic", profile="private")
        assert [r["profile"] for r in pri] == ["private"]

    def test_archived_included_on_flag(self):
        with store(":memory:") as m:
            m.write_episode(session_id="a", user_text="旧事", reply_text="嗯", ts=NOW_MS)
            m.enforce_capacity(cap=0)
            assert m.list_memories(kind="episodic") == []
            assert len(m.list_memories(kind="episodic", include_archived=True)) == 1

    def test_newest_first_and_limit(self):
        with store(":memory:") as m:
            seed(m)
            rows = m.list_memories(kind="all", limit=2)
        assert len(rows) == 2
        assert rows[0]["ts"] >= rows[1]["ts"]

    def test_admin_sees_private_even_if_not_shareable(self):
        """管理列表不过滤 shareable——管理员有权看到全部（与 recall 相反）。"""
        with store(":memory:") as m:
            m.write_episode(session_id="a", user_text="秘密偏好", reply_text="嗯",
                            shareable=False, ts=NOW_MS)
            rows = m.list_memories(kind="episodic")
        assert len(rows) == 1 and rows[0]["shareable"] is False


class TestGetMemory:
    def test_episodic_detail(self):
        with store(":memory:") as m:
            seed(m)
            row = m.get_memory("episodic", 1)
        assert row is not None and "summary" in row

    def test_missing_returns_none(self):
        with store(":memory:") as m:
            assert m.get_memory("episodic", 999) is None

    def test_bad_kind_raises(self):
        with store(":memory:") as m:
            with pytest.raises(ValueError):
                m.get_memory("relational", 1)


class TestDeleteAudit:
    def test_delete_leaves_audit(self):
        with store(":memory:") as m:
            seed(m)
            assert m.delete("episodic", 1, actor="user") is True
            assert m.delete("episodic", 1, actor="user") is False     # 已不存在
            log = m.audit_log()
        dels = [r for r in log if r["action"] == "delete" and r["actor"] == "user"]
        assert len(dels) == 1 and dels[0]["reason"] == "user_request"


# ---------------------------------------------------------------- 快照 / 回滚
class TestSnapshot:
    def test_create_writes_manifest_and_files(self, tmp_path):
        db = tmp_path / "memory.db"
        persona = tmp_path / "persona.yaml"
        persona.write_text("name: 它\n", encoding="utf-8")
        with store(str(db)) as m:
            m.write_episode(session_id="s", user_text="x", reply_text="y", ts=NOW_MS)
        d = pa.create_snapshot(memory_path=str(db), persona_path=str(persona),
                               snap_dir=tmp_path / "snaps", label="base", now_ms=NOW_MS)
        assert (d / "manifest.json").exists()
        assert (d / "memory.db").exists() and (d / "persona.yaml").exists()
        meta = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        assert meta["label"] == "base" and set(meta["files"]) == {"memory.db", "persona.yaml"}

    def test_list_snapshots_sorted(self, tmp_path):
        pa.create_snapshot(memory_path=str(tmp_path / "m.db"), persona_path="x",
                           snap_dir=tmp_path / "s", label="a", now_ms=NOW_MS)
        pa.create_snapshot(memory_path=str(tmp_path / "m.db"), persona_path="x",
                           snap_dir=tmp_path / "s", label="b", now_ms=NOW_MS + HOUR)
        rows = pa.list_snapshots(tmp_path / "s")
        assert len(rows) == 2 and rows[0]["label"] == "b"     # 新的在前

    def test_restore_roundtrip(self, tmp_path):
        db = tmp_path / "memory.db"
        persona = tmp_path / "persona.yaml"
        persona.write_text("name: 原\n", encoding="utf-8")
        with store(str(db)) as m:
            m.write_episode(session_id="s", user_text="原事", reply_text="y", ts=NOW_MS)
        pa.create_snapshot(memory_path=str(db), persona_path=str(persona),
                           snap_dir=tmp_path / "s", label="base", now_ms=NOW_MS)

        # 现场被改坏：多一条 + persona 被改
        with store(str(db)) as m:
            m.write_episode(session_id="s2", user_text="新事", reply_text="y", ts=NOW_MS + HOUR)
        persona.write_text("name: 改坏了\n", encoding="utf-8")

        name = pa.list_snapshots(tmp_path / "s")[0]["name"]
        restored = pa.restore_snapshot(name, snap_dir=tmp_path / "s",
                                       memory_path=str(db), persona_path=str(persona))
        assert set(restored) == {"memory.db", "persona.yaml"}
        with store(str(db)) as m:
            assert len(m.list_memories(kind="episodic")) == 1
        assert persona.read_text(encoding="utf-8") == "name: 原\n"

    def test_restore_only_memory(self, tmp_path):
        db = tmp_path / "memory.db"
        persona = tmp_path / "persona.yaml"
        persona.write_text("name: 原\n", encoding="utf-8")
        with store(str(db)) as m:
            m.write_episode(session_id="s", user_text="原事", reply_text="y", ts=NOW_MS)
        pa.create_snapshot(memory_path=str(db), persona_path=str(persona),
                           snap_dir=tmp_path / "s", now_ms=NOW_MS)
        persona.write_text("name: 改坏了\n", encoding="utf-8")
        name = pa.list_snapshots(tmp_path / "s")[0]["name"]
        restored = pa.restore_snapshot(name, snap_dir=tmp_path / "s", memory_path=str(db),
                                       persona_path=str(persona), only="memory")
        assert restored == ["memory.db"]
        assert persona.read_text(encoding="utf-8") == "name: 改坏了\n"   # persona 未动

    def test_restore_unknown_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            pa.restore_snapshot("nope", snap_dir=tmp_path / "s",
                                memory_path=str(tmp_path / "m.db"), persona_path="x")

    def test_create_with_missing_files_is_empty_manifest(self, tmp_path):
        d = pa.create_snapshot(memory_path=str(tmp_path / "none.db"),
                               persona_path=str(tmp_path / "none.yaml"),
                               snap_dir=tmp_path / "s", now_ms=NOW_MS)
        meta = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        assert meta["files"] == {}


# ---------------------------------------------------------------- CLI 端到端
class TestCli:
    def _mkdb(self, tmp_path) -> str:
        db = str(tmp_path / "memory.db")
        with store(db) as m:
            seed(m)
        return db

    def test_stats_json(self, tmp_path, capsys):
        db = self._mkdb(tmp_path)
        assert pa.main(["--config", CONFIG, "--memory", db, "stats", "--json"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["episodic"] == 2 and out["rejected_writes"] == 1

    def test_memory_list_json_since(self, tmp_path, capsys):
        db = self._mkdb(tmp_path)
        # 数据锚在固定 NOW_MS（2001），所以用绝对毫秒窗口而不是相对 "7d"：
        # 取 3 天前的下界 → 保留 1 天前的两条，排除 10 天前那条
        cutoff = str(NOW_MS - 3 * DAY)
        rc = pa.main(["--config", CONFIG, "--memory", db, "memory", "list",
                      "--since", cutoff, "--json"])
        assert rc == 0
        rows = json.loads(capsys.readouterr().out)
        assert rows and all("天气" not in r["text"] for r in rows)

    def test_delete_requires_yes(self, tmp_path, capsys):
        db = self._mkdb(tmp_path)
        assert pa.main(["--config", CONFIG, "--memory", db,
                        "memory", "delete", "episodic", "1"]) == 2
        assert "加上 --yes" in capsys.readouterr().out
        assert pa.main(["--config", CONFIG, "--memory", db,
                        "memory", "delete", "episodic", "1", "--yes"]) == 0

    def test_audit_shows_reject_actor_filter(self, tmp_path, capsys):
        db = self._mkdb(tmp_path)
        assert pa.main(["--config", CONFIG, "--memory", db, "audit", "--json"]) == 0
        rows = json.loads(capsys.readouterr().out)
        assert any(r["action"] == "reject" and r["actor"] == "filter" for r in rows)

    def test_why_runs(self, tmp_path, capsys):
        db = self._mkdb(tmp_path)
        assert pa.main(["--config", CONFIG, "--memory", db, "why"]) == 0
        assert "为什么变成现在这样" in capsys.readouterr().out

    def test_report_show_missing_returns_1(self, tmp_path, capsys):
        empty = tmp_path / "reports"
        rc = pa.main(["--config", CONFIG, "--report-dir", str(empty),
                      "report", "show", "latest"])
        assert rc == 1

    def test_snapshot_cli_roundtrip(self, tmp_path, capsys):
        db = self._mkdb(tmp_path)
        persona = tmp_path / "persona.yaml"
        persona.write_text("name: 它\n", encoding="utf-8")
        snaps = str(tmp_path / "snaps")
        base = ["--config", CONFIG, "--memory", db, "--persona", str(persona),
                "--snapshot-dir", snaps]
        assert pa.main(base + ["snapshot", "create", "--label", "base"]) == 0
        assert pa.main(base + ["snapshot", "list"]) == 0
        name = pa.list_snapshots(Path(snaps))[0]["name"]
        # 回滚需要 --yes
        assert pa.main(base + ["snapshot", "restore", name]) == 2
        assert pa.main(base + ["snapshot", "restore", name, "--yes"]) == 0
        assert "已从快照" in capsys.readouterr().out
