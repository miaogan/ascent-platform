"""人格快照 / 完整回退引擎（三备份容灾 · 批 2）。

设计文档 ../docs/research/persona-tri-backup-design.md §2.1/§4：
  昨天（yesterday）= 人格设定 + 记忆 + 价值观基线的**完整只读快照**；
  暴走 = 完整回退（人格+记忆整份退回昨天锚点，不做细粒度，用户 2026-10-24 拍板）。

存储形态为什么是文件而不是 PG 快照表
------------------------------------
* 双后端一致：SQLite / PG 记忆都能导出成同一份 JSONL，回退到任一后端。
* 容器炸了快照还在：PG 卷损毁时 data/backups/ 仍可拿走重灌。
* 人可读可 diff：出事后肉眼能看出"她多了什么记忆"。
persona.yaml 走 git 版本化的原设计保留：快照目录额外存一份即时副本，
使"回退"不依赖 git 工作区干净（运行中的 data/ 往往有未提交改动）。

快照布局（一锚点一目录，目录名即快照 id）：
    data/backups/snapshots/20261024-213000/
        meta.json               快照元信息（时间/git commit/行数）
        persona_<pid>.yaml      人格六段快照（从 PG/YAML 现导出）
        memory_episodic.jsonl   事件记忆全量（不含 embedding，文本为事实源）
        memory_semantic.jsonl   事实记忆全量
        memory_relational.json  关系记忆（intimacy/trust/自我叙事）

流转律（§3）：快照只写不读改——昨天档永不反向写入，快照目录同理只增不改。
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from libs.personas import is_valid_id

# 快照根目录（data/backups/，gitignore——快照含用户对话内容，不入 git）
BACKUPS_DIR = Path(__file__).resolve().parents[1] / "data" / "backups"
SNAPSHOTS_DIR = BACKUPS_DIR / "snapshots"

# 目录名即快照 id：本地时间戳，字典序=时间序，回退指定 id 一目了然。
# 可选 +NN 同秒退避后缀（连续打锚时不冲突）。
_TS_FMT = "%Y%m%d-%H%M%S"
_TS_RE = re.compile(r"^\d{8}-\d{6}(\+\d{2})?$")


class SnapshotError(ValueError):
    """快照/回退操作非法（id 不存在 / 目录越界 / 导出失败）。"""


def _snapshot_dir(snapshot_id: str, root: Path | None = None) -> Path:
    """解析快照目录并强制落在快照根内（防路径穿越，与 personas 同款防御）。"""
    if not _TS_RE.match(snapshot_id or ""):
        raise SnapshotError(f"非法快照 id {snapshot_id!r}：应为 YYYYMMDD-HHMMSS")
    base = (root or SNAPSHOTS_DIR).resolve()
    cand = (base / snapshot_id).resolve()
    if base not in cand.parents:
        raise SnapshotError(f"快照路径越界: {cand}")
    return cand


def git_commit(root: Path | None = None) -> str:
    """当前 git commit 短哈希（记录进 meta.json，对照 persona.yaml 的 git 历史）。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root or Path(__file__).resolve().parents[1]),
            capture_output=True, text=True, timeout=5, check=True)
        return out.stdout.strip()
    except Exception:                                      # noqa: BLE001
        return ""                                          # 非 git 环境（现场部署）允许空


# ================================================================ 快照（打锚点）
def create_snapshot(persona_id: str, memory_store: Any,
                    root: Path | None = None, *, note: str = "",
                    personas_root: Path | None = None) -> dict[str, Any]:
    """给一个人格打快照（= 把今天的她固化成可回退的锚点）。

    人格六段：优先 PG / 回退 YAML / 再回退旧单份（与运行时加载链一致）——
    保证「能跑起来的那份」就是被快照的那份。
    记忆：memory_store.export_all() 全量三层（episodic/semantic/relational）。
    幂等性：不幂等——每次调用生成新时间戳目录（锚点历史本就该越攒越多）。
    """
    pid = str(persona_id)
    if not is_valid_id(pid):
        raise SnapshotError(f"非法 persona_id {pid!r}")

    persona_yaml_text = _export_persona_yaml(pid, personas_root=personas_root)
    mem = memory_store.export_all()
    n_epi, n_sem = len(mem.get("episodic") or []), len(mem.get("semantic") or [])

    ts_id = time.strftime(_TS_FMT)
    base = (root or SNAPSHOTS_DIR).resolve()
    base.mkdir(parents=True, exist_ok=True)
    snap_dir = base / ts_id
    if snap_dir.exists():                       # 同秒冲突：退避到不冲突的后缀
        for i in range(1, 100):
            snap_dir = base / f"{ts_id}+{i:02d}"
            if not snap_dir.exists():
                break
        else:
            raise SnapshotError("快照目录冲突，请稍后重试")

    snap_dir.mkdir(parents=False)
    (snap_dir / f"persona_{pid}.yaml").write_text(persona_yaml_text, encoding="utf-8")
    (snap_dir / "memory_episodic.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in mem.get("episodic") or []),
        encoding="utf-8")
    (snap_dir / "memory_semantic.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in mem.get("semantic") or []),
        encoding="utf-8")
    (snap_dir / "memory_relational.json").write_text(
        json.dumps(mem.get("relational") or {}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    meta = {"snapshot_id": snap_dir.name, "persona_id": pid,
            "created_at": int(time.time() * 1000),
            "git_commit": git_commit(), "note": note,
            "rows": {"episodic": n_epi, "semantic": n_sem}}
    (snap_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def list_snapshots(persona_id: str | None = None,
                   root: Path | None = None) -> list[dict[str, Any]]:
    """列快照（新→旧）。传 persona_id 只列该人格的锚点。"""
    base = (root or SNAPSHOTS_DIR).resolve()
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(base.iterdir(), reverse=True):
        if not (d.is_dir() and _TS_RE.match(d.name)):
            continue
        meta_path = d / "meta.json"
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if persona_id and meta.get("persona_id") != persona_id:
            continue
        out.append(meta)
    return out


def load_snapshot(snapshot_id: str, root: Path | None = None) -> dict[str, Any]:
    """读回一份快照 → {persona: {pid, yaml}, memory: {episodic[], semantic[], relational}}。

    JSONL 空文件/缺失宽容处理：老快照缺 relational 文件按空处理。
    """
    snap_dir = _snapshot_dir(snapshot_id, root)
    meta_path = snap_dir / "meta.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SnapshotError(f"快照元信息损坏: {snapshot_id}（{e}）") from e
    pid = str(meta.get("persona_id") or "")

    pfiles = sorted(snap_dir.glob("persona_*.yaml"))
    if not pfiles:
        raise SnapshotError(f"快照缺 persona yaml: {snapshot_id}")
    persona_text = pfiles[0].read_text(encoding="utf-8")

    def _read_jsonl(name: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        f = snap_dir / name
        if not f.is_file():
            return rows
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows

    rel_path = snap_dir / "memory_relational.json"
    relational: dict[str, Any] = {}
    if rel_path.is_file():
        try:
            relational = json.loads(rel_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            relational = {}

    return {"meta": meta, "persona": {"persona_id": pid, "yaml": persona_text},
            "memory": {"episodic": _read_jsonl("memory_episodic.jsonl"),
                       "semantic": _read_jsonl("memory_semantic.jsonl"),
                       "relational": relational}}


# ================================================================ 完整回退
def restore_snapshot(snapshot_id: str, memory_store: Any,
                     root: Path | None = None, *,
                     personas_root: Path | None = None) -> dict[str, Any]:
    """完整回退（用户拍板：人格+记忆整份退回，不做细粒度）。

    1. 记忆：memory_store.restore_all() 整库直插（审计链保留，回退本身进 audit）。
    2. 人格：把快照里的 persona_<pid>.yaml 写回激活档案——PG 后端经 save_persona_pg
       解析落库；YAML 后端直接覆盖 data/personas/<pid>/persona.yaml。
    回退动作**不删快照**——锚点永存，可反复回退。
    """
    snap = load_snapshot(snapshot_id, root)
    pid = snap["persona"]["persona_id"]
    if not pid:
        raise SnapshotError(f"快照元信息缺 persona_id: {snapshot_id}")

    rows = memory_store.restore_all(snap["memory"])
    persona_ok = _restore_persona(pid, snap["persona"]["yaml"],
                                  personas_root=personas_root)

    return {"snapshot_id": snapshot_id, "persona_id": pid,
            "memory_restored": rows, "persona_restored": persona_ok}


# ================================================================ 内部
def _export_persona_yaml(persona_id: str,
                         personas_root: Path | None = None) -> str:
    """导出人格六段原文。链路：PG personas 行 → YAML 档案 → 旧单份。

    ``personas_root`` 供测试注入隔离档案目录（None=真实 data/personas/）。
    """
    from libs import personas as _ps
    from libs.persona import DEFAULT_PATH

    if _ps._pg_available(personas_root):
        try:
            from libs.persona_pg import _connect
            with _connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT identity, voice, values, boundaries, memory_policy, profiles"
                    " FROM personas WHERE persona_id = %s", (persona_id,))
                row = cur.fetchone()
            if row:
                import yaml
                return yaml.safe_dump(
                    {"identity": row["identity"], "voice": row["voice"],
                     "values": row["values"], "boundaries": row["boundaries"],
                     "memory_policy": row["memory_policy"], "profiles": row["profiles"]},
                    allow_unicode=True, sort_keys=False)
        except Exception:                              # noqa: BLE001
            pass                                       # PG 抖动 → 继续 YAML 链

    try:
        p = _ps.persona_yaml_path(persona_id, personas_root)
        if p.is_file():
            return p.read_text(encoding="utf-8")
    except Exception:                                  # noqa: BLE001
        pass
    # 兜底：旧单份人格（_default 无多档案时仍可打快照）
    if DEFAULT_PATH.is_file():
        return DEFAULT_PATH.read_text(encoding="utf-8")
    raise SnapshotError(f"人格档案不存在，无法快照: {persona_id}")


def _restore_persona(persona_id: str, yaml_text: str,
                     personas_root: Path | None = None) -> bool:
    """把快照里的人格六段写回档案。返回是否成功（失败不阻塞记忆回退）。"""
    import yaml

    try:
        data = yaml.safe_load(yaml_text) or {}
    except yaml.YAMLError:
        return False
    if not isinstance(data, dict) or "identity" not in data:
        return False

    # 先过一次安全校验（和运行时加载同一条链），挡住损坏快照污染人格
    from libs.persona import PersonaError
    try:
        from libs.persona import _build_persona
        _build_persona(data, f"snapshot:{persona_id}")
    except PersonaError:
        return False

    from libs import personas as _ps

    if _ps._pg_available(personas_root):
        try:
            from libs.persona_pg import save_persona_pg
            save_persona_pg(persona_id, data)
            return True
        except Exception:                              # noqa: BLE001
            return False
    try:
        p = _ps.persona_yaml_path(persona_id, personas_root)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml_text, encoding="utf-8")
        return True
    except Exception:                                  # noqa: BLE001
        return False
