"""合入前快照：让每一次 apply 都能退回去。

为什么单独做一层，而不是靠 git
------------------------------
合入用的是 ``git apply``，改动只停在**工作区**（不自动 commit）。这时候想撤销有两条路：
``git checkout -- <files>`` 或者 ``git stash``——但两者都会连**用户自己的未提交改动**
一起冲掉。实测场景里这很致命：你手上正改着别的文件，AI 合入一笔，你发现不对想退，
``git checkout`` 会把你的活也带走。

所以这里在 apply **之前**把目标文件原样拷一份到 ``data/backups/before/<snap_id>/``。
回滚就是把那几个文件按原样放回去——只动这笔提案碰过的文件，别人的改动一根毛都不碰。

为什么还记 HEAD
--------------
文件副本是回滚的**依据**，HEAD 是**对照物**：回滚时如果 HEAD 已经变了（中间有人提交过），
说明基线漂移了，要把这件事告诉人，而不是闷头覆盖。宁可多问一句。
"""
from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
SNAP_DIR = ROOT / "data" / "backups" / "before"


@dataclass
class Snapshot:
    snap_id: str
    ts: int
    proposal_id: str
    persona_id: str
    files: tuple[str, ...]              # 仓库相对路径
    head: str                           # 打快照时的 HEAD commit
    note: str = ""
    # 每个文件在快照目录里的副本名（避免同名冲突，用序号前缀）
    copies: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"snap_id": self.snap_id, "ts": self.ts,
                "proposal_id": self.proposal_id, "persona_id": self.persona_id,
                "files": list(self.files), "head": self.head, "note": self.note,
                "copies": dict(self.copies)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Snapshot":
        return cls(snap_id=d["snap_id"], ts=int(d.get("ts") or 0),
                   proposal_id=d.get("proposal_id", ""),
                   persona_id=d.get("persona_id", ""),
                   files=tuple(d.get("files") or ()),
                   head=d.get("head", ""), note=d.get("note", ""),
                   copies=dict(d.get("copies") or {}))


def _head(repo: Path = REPO) -> str:
    import subprocess
    p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo),
                       capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else ""


def _safe_rel(rel: str) -> str:
    s = (rel or "").replace("\\", "/").lstrip("/")
    if ".." in s.split("/"):
        raise ValueError(f"非法路径: {rel}")
    return s


def prune(keep: int = 30, max_age_days: int = 30) -> int:
    """清理旧快照，返回删除数量。

    规则刻意保守：**最近 keep 个永远保留**，只有"既超出 keep、又超过 max_age_days"
    的才删。宁可多占几百 KB，也不能把用户可能还要退的那个落点清掉——
    回滚点的价值不在磁盘，在"出事那一刻它还在"。

    在 ``take()`` 末尾静默调用；失败不影响快照本身（清理是整理，不是业务）。
    """
    snaps = list_all(1000)
    if len(snaps) <= keep:
        return 0
    cutoff = int(time.time() * 1000) - max_age_days * 86400_000
    removed = 0
    for s in snaps[keep:]:
        if s.ts >= cutoff:
            continue
        shutil.rmtree(SNAP_DIR / s.snap_id, ignore_errors=True)
        removed += 1
    return removed


def take(proposal_id: str, persona_id: str, files: list[str],
         note: str = "", repo: Path = REPO) -> Snapshot:
    """把 ``files`` 的当前内容拷进快照目录，返回快照对象（已落盘）。

    只要有一个文件读不到就整体失败——**半个快照比没有快照更危险**：
    回滚时你会以为全恢复了，其实只恢复了一半。
    """
    snap_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{proposal_id[-6:]}"
    d = SNAP_DIR / snap_id
    d.mkdir(parents=True, exist_ok=True)
    copies: dict[str, str] = {}
    rels: list[str] = []
    for i, rel in enumerate(files, 1):
        r = _safe_rel(rel)
        src = repo / r
        if not src.is_file():
            # 目标还不存在（新建文件场景）→ 记空，回滚时删除即可
            copies[r] = ""
            rels.append(r)
            continue
        name = f"{i:02d}_{src.name}"
        shutil.copy2(src, d / name)
        copies[r] = name
        rels.append(r)
    snap = Snapshot(snap_id=snap_id, ts=int(time.time() * 1000),
                    proposal_id=proposal_id, persona_id=persona_id,
                    files=tuple(rels), head=_head(repo), note=note, copies=copies)
    (d / "snap.json").write_text(
        json.dumps(snap.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        prune()                                            # 顺手清理，失败不影响本次快照
    except Exception:                                      # noqa: BLE001
        pass
    return snap


def list_all(limit: int = 50) -> list[Snapshot]:
    """最近的快照在前。坏文件跳过，不影响列表。"""
    if not SNAP_DIR.is_dir():
        return []
    out: list[Snapshot] = []
    for f in SNAP_DIR.glob("*/snap.json"):
        try:
            out.append(Snapshot.from_dict(json.loads(f.read_text(encoding="utf-8"))))
        except Exception:                                  # noqa: BLE001
            continue
    out.sort(key=lambda s: s.ts, reverse=True)
    return out[:limit]


def find(snap_id: str) -> Snapshot | None:
    f = SNAP_DIR / snap_id / "snap.json"
    if not f.is_file():
        return None
    try:
        return Snapshot.from_dict(json.loads(f.read_text(encoding="utf-8")))
    except Exception:                                      # noqa: BLE001
        return None


def restore(snap: Snapshot, repo: Path = REPO) -> tuple[bool, str]:
    """把文件恢复到快照时的内容。返回 (成功, 说明)。

    恢复前检查 HEAD 是否漂移：中间有人提交过，说明基线变了，**仍然恢复**
    但明确告知——让人自己判断要不要留这笔回滚。
    """
    d = SNAP_DIR / snap.snap_id
    if not d.is_dir():
        return False, f"快照目录不存在: {d}"
    head_now = _head(repo)
    drift = bool(snap.head and head_now and snap.head != head_now)

    restored, removed, failed = [], [], []
    for rel in snap.files:
        name = snap.copies.get(rel, "")
        dst = repo / _safe_rel(rel)
        try:
            if not name:
                # 快照时文件还不存在 → 回滚意味着删掉它
                if dst.is_file():
                    dst.unlink()
                    removed.append(rel)
                continue
            src = d / name
            if not src.is_file():
                failed.append(f"{rel}（快照副本缺失 {name}）")
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            restored.append(rel)
        except Exception as e:                             # noqa: BLE001
            failed.append(f"{rel}: {e}")

    if failed:
        return False, "部分恢复失败：" + "; ".join(failed[:3])

    # 关键一步：合入用的是 ``git apply --3way``，改动**已经进了 index**。
    # 只还原工作区文件会留下 staged 的改动，`git status` 显示 MM，下次 commit
    # 会把"已经回滚掉"的东西又提交进去——回滚等于白做（实测踩到）。
    # mixed reset 只退 index、不碰工作区，正好。
    try:
        import subprocess
        subprocess.run(["git", "reset", "-q", "HEAD", "--", *[_safe_rel(f) for f in snap.files]],
                       cwd=str(repo), capture_output=True)
    except Exception:                                      # noqa: BLE001
        pass                                               # 不是 git 仓库时忽略

    msg = f"已恢复 {len(restored)} 个文件"
    if removed:
        msg += f"，删除 {len(removed)} 个（快照时不存在）"
    if drift:
        msg += (f"。注意：HEAD 已从 {snap.head[:8]} 变成 {head_now[:8]}，"
                f"中间有人提交过，请确认这次恢复是否符合预期")
    return True, msg
