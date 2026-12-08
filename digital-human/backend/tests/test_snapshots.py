"""合入前快照与回滚：只动这笔提案碰过的文件。

为什么必须单独测
----------------
回滚是**唯一一个做错就补不回来**的操作。如果它把别人的未提交改动也冲掉了，
代价不是"这次改坏了"，而是"用户手上的活儿没了"。所以要钉住三件事：

1. 往返：take → 改文件 → restore，内容必须逐字节回到快照时；
2. 只动目标文件：没进快照的文件一个字节都不能变；
3. 新建文件场景：快照时不存在 → 回滚意味着删掉它（而不是留下一个凭空出现的文件）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs import snapshots  # noqa: E402


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """把快照根指到临时目录，避免测试污染真实 data/backups。"""
    monkeypatch.setattr(snapshots, "SNAP_DIR", tmp_path / "snaps")
    d = tmp_path / "repo"
    (d / "backend" / "libs").mkdir(parents=True)
    (d / "backend" / "other.py").write_text("别人的活儿\n", encoding="utf-8")
    return d


class TestRoundTrip:
    def test_restore_brings_content_back(self, repo):
        f = repo / "backend" / "libs" / "a.py"
        f.write_text("原始内容\n第二行\n", encoding="utf-8")
        snap = snapshots.take("p-1", "alt", ["backend/libs/a.py"], repo=repo)
        f.write_text("被改坏了\n", encoding="utf-8")

        ok, msg = snapshots.restore(snap, repo=repo)
        assert ok, msg
        assert f.read_text(encoding="utf-8") == "原始内容\n第二行\n"

    def test_does_not_touch_other_files(self, repo):
        """回滚只动快照里的文件——别人未提交的改动必须原样保留。"""
        f = repo / "backend" / "libs" / "a.py"
        f.write_text("a\n", encoding="utf-8")
        other = repo / "backend" / "other.py"
        snap = snapshots.take("p-2", "alt", ["backend/libs/a.py"], repo=repo)
        f.write_text("a 改坏了\n", encoding="utf-8")
        other.write_text("别人的活儿被我改了一点\n", encoding="utf-8")

        ok, _ = snapshots.restore(snap, repo=repo)
        assert ok
        assert other.read_text(encoding="utf-8") == "别人的活儿被我改了一点\n"


class TestNewFile:
    def test_new_file_removed_on_restore(self, repo):
        """快照时文件还不存在 → 回滚要把它删掉，不能留下凭空出现的文件。"""
        rel = "backend/libs/new.py"
        snap = snapshots.take("p-3", "johnny", [rel], repo=repo)
        (repo / rel).write_text("新建的\n", encoding="utf-8")

        ok, msg = snapshots.restore(snap, repo=repo)
        assert ok, msg
        assert not (repo / rel).exists()
        assert "删除" in msg


class TestRegistry:
    def test_find_and_list(self, repo):
        f = repo / "backend" / "libs" / "a.py"
        f.write_text("x\n", encoding="utf-8")
        s1 = snapshots.take("p-a", "alt", ["backend/libs/a.py"], repo=repo)
        s2 = snapshots.take("p-b", "johnny", ["backend/libs/a.py"], repo=repo)

        assert snapshots.find(s1.snap_id) is not None
        ids = {s.snap_id for s in snapshots.list_all()}
        assert {s1.snap_id, s2.snap_id} <= ids

    def test_missing_snapshot_returns_none(self, repo):
        assert snapshots.find("不存在的快照") is None


class TestFailurePaths:
    def test_missing_copy_reports_failure(self, repo, monkeypatch):
        """快照副本被删了要如实报失败，不能假装恢复成功。"""
        f = repo / "backend" / "libs" / "a.py"
        f.write_text("x\n", encoding="utf-8")
        snap = snapshots.take("p-f", "alt", ["backend/libs/a.py"], repo=repo)
        name = snap.copies["backend/libs/a.py"]
        (snapshots.SNAP_DIR / snap.snap_id / name).unlink()

        ok, msg = snapshots.restore(snap, repo=repo)
        assert not ok and "副本缺失" in msg

    def test_path_traversal_rejected(self, repo):
        with pytest.raises(ValueError):
            snapshots.take("p-t", "alt", ["../../etc/passwd"], repo=repo)


class TestGitIndexReset:
    """合入走 git apply --3way，改动会进 index。回滚必须把 index 也退回去。

    否则 `git status` 是 MM：工作区恢复了，但 index 里还 staged 着那份改动，
    下次 commit 会把"已经回滚掉"的东西又提交进去——回滚等于白做。
    """

    def test_restore_unstages_the_file(self, tmp_path, monkeypatch):
        import subprocess

        monkeypatch.setattr(snapshots, "SNAP_DIR", tmp_path / "snaps")
        repo = tmp_path / "r"
        (repo / "backend" / "libs").mkdir(parents=True)
        f = repo / "backend" / "libs" / "a.py"
        f.write_text("orig\n", encoding="utf-8")

        def git(*args: str):
            return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                                  cwd=str(repo), capture_output=True, text=True)

        git("init", "-q")
        git("add", ".")
        p = git("commit", "-qm", "init")
        if p.returncode != 0:                              # 环境没有 git 就跳过
            pytest.skip(f"git 不可用: {p.stderr[:80]}")

        snap = snapshots.take("p-git", "alt", ["backend/libs/a.py"], repo=repo)
        f.write_text("changed\n", encoding="utf-8")        # 模拟 apply
        git("add", "backend/libs/a.py")                    # apply --3way 会 stage

        ok, msg = snapshots.restore(snap, repo=repo)
        assert ok, msg
        assert f.read_text(encoding="utf-8") == "orig\n"
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(repo),
                            capture_output=True, text=True).stdout.strip()
        assert st == "", f"回滚后索引应干净，实际: {st!r}"
