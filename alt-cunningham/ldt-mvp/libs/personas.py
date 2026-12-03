"""多人格档案管理（丙路线：六人各一份同构档案）。

与 libs/persona.py 的关系
-------------------------
``persona.py`` 只负责「加载 + 校验单份 persona.yaml」，保持纯粹，本模块**不改它**。
本模块负责「多份档案」这一层薄壳。

存储后端
--------
优先从 PostgreSQL 加载（libs/persona_pg.py），PG 连不上时回退到 YAML 文件。

设计取舍
--------
* **飞升流水线一次塑造一个完整人格档案**——丙就是把这条流水线跑 N 遍、
  每遍指向一份独立档案，而不是发明「运行时多人格热切换引擎」。
* **同时只有一个主导意识**：激活指针记当前激活 id，Cortex/聊天用这一份
  编译 system prompt。切换 = 写指针 + 调用方失效 prompt 缓存（不做自动唤出）。
* **向后兼容**：PG 没数据时回退到 YAML 文件（如果存在），单机无感。
* **防路径穿越**：persona_id 只允许 ``[A-Za-z0-9_-]``。
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

from libs.persona import DEFAULT_PATH

# 多档案根目录（与单份 data/persona/ 平级，互不影响）
PERSONAS_DIR = Path(__file__).resolve().parents[1] / "data" / "personas"
_ACTIVE_FILE = "_active.txt"

# persona_id 合法字符：字母数字下划线连字符。既防路径穿越，也让目录名干净。
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 激活指针缺省值：没有激活指针时回退到旧单份人格（单机无感）
DEFAULT_ACTIVE = "_default"

# 是否启用 PostgreSQL 后端（默认启用，连不上自动回退 YAML）
_USE_PG = os.getenv("LDT_USE_PG", "1") != "0"

# PG 可用性探测缓存：PG 离线时每次探测都要等连接超时，不能每个请求都探。
# 端口预检与 TTL 缓存在 libs/pg_probe 里，所有 *_pg 模块共用同一份结果。
_PG_PROBE_TTL_OK_S = 30.0
_PG_PROBE_TTL_FAIL_S = 60.0
_pg_probe: tuple[bool, float] | None = None


def _tcp_reachable() -> bool:
    """PG 端口是否有 TCP 监听（共享探测缓存，最多耗时 2 × 0.3s）。"""
    from libs import pg_probe
    return pg_probe.tcp_reachable()


class PersonaIdError(ValueError):
    """persona_id 非法（含路径穿越企图 / 非法字符）。"""


def is_valid_id(persona_id: str) -> bool:
    """persona_id 是否是合法标识（不含路径分隔、长度受限）。"""
    return isinstance(persona_id, str) and bool(_ID_RE.match(persona_id))


def _check_id(persona_id: str) -> str:
    """校验并返回规范化 id；非法抛 PersonaIdError。"""
    if not is_valid_id(persona_id):
        raise PersonaIdError(
            f"非法 persona_id {persona_id!r}：只允许 [A-Za-z0-9_-]，1~64 字符")
    return persona_id


def personas_dir(root: Path | None = None) -> Path:
    """多档案根目录（可用 root 覆盖，便于测试隔离）。"""
    return Path(root) if root is not None else PERSONAS_DIR


# ================================================================ PostgreSQL 后端
def _pg_available(root: Path | None = None) -> bool:
    """PG 是否可用。测试时传 root 强制走 YAML。

    结果带短 TTL 缓存：PG 离线时一次探测要等连接超时，逐请求探测会把
    列表接口拖到秒级；成功缓存 30s，失败缓存 5s（便于恢复后自动切回）。
    """
    global _pg_probe
    if root is not None:
        return False  # 测试隔离：传 root 时强制不用 PG
    if not _USE_PG:
        return False
    now = time.monotonic()
    if _pg_probe is not None:
        ok, ts = _pg_probe
        ttl = _PG_PROBE_TTL_OK_S if ok else _PG_PROBE_TTL_FAIL_S
        if now - ts < ttl:
            return ok
    if not _tcp_reachable():
        ok = False
    else:
        try:
            from libs.persona_pg import _connect
            with _connect():
                ok = True
        except Exception:
            ok = False
    # 时间戳取探测「结束时」：冷探测本身要几百毫秒，用开始时间会让
    # 缓存 TTL 凭空少算这段时间，刚好在启动后就过期。
    _pg_probe = (ok, time.monotonic())
    return ok


def list_personas(root: Path | None = None) -> list[str]:
    """列出全部人格 id。优先 PG，回退 YAML。"""
    if _pg_available(root):
        from libs.persona_pg import list_personas_pg
        return list_personas_pg()

    # 回退：YAML 文件
    base = personas_dir(root)
    if not base.is_dir():
        return []
    out = [d.name for d in base.iterdir()
           if d.is_dir() and is_valid_id(d.name) and (d / "persona.yaml").is_file()]
    return sorted(out)


def persona_yaml_path(persona_id: str, root: Path | None = None) -> Path:
    """按 id 解析该人格的 persona.yaml 绝对路径，强制落在档案根目录内。

    即使 id 通过字符校验，仍用 resolve 二次确认没逃出 ``data/personas/``——
    防御符号链接等非常规穿越。
    """
    pid = _check_id(persona_id)
    base = personas_dir(root).resolve()
    candidate = (base / pid / "persona.yaml").resolve()
    if base != candidate.parent.parent and base not in candidate.parents:
        raise PersonaIdError(f"persona_id {pid!r} 解析路径越界: {candidate}")
    return candidate


def read_active(root: Path | None = None) -> str:
    """读当前激活人格 id。优先 PG，回退文件。"""
    if _pg_available(root):
        from libs.persona_pg import read_active_pg
        return read_active_pg()

    # 回退：文件
    f = personas_dir(root) / _ACTIVE_FILE
    try:
        text = f.read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_ACTIVE
    return text if is_valid_id(text) else DEFAULT_ACTIVE


def write_active(persona_id: str, root: Path | None = None) -> Path | None:
    """写入激活指针。优先 PG，回退文件。"""
    pid = _check_id(persona_id)

    if _pg_available(root):
        from libs.persona_pg import write_active_pg
        write_active_pg(pid)
        return None

    # 回退：文件
    base = personas_dir(root)
    base.mkdir(parents=True, exist_ok=True)
    f = base / _ACTIVE_FILE
    f.write_text(pid + "\n", encoding="utf-8")
    return f


def active_persona_path(root: Path | None = None) -> Path:
    """当前激活人格的 persona.yaml 路径。

    回退链：PG 激活 id → PG 加载 → 回退 YAML → 旧单份 DEFAULT_PATH。
    """
    active = read_active(root)
    if active != DEFAULT_ACTIVE:
        try:
            p = persona_yaml_path(active, root)
            if p.is_file():
                return p
        except PersonaIdError:
            pass
    return DEFAULT_PATH


# ================================================================ 团队（team）
TEAMS_FILE = "teams.json"
DEFAULT_TEAM = "_default"


class TeamError(ValueError):
    """团队操作非法（id 非法 / 团队不存在 / 成员重复归属）。"""


def _teams_path(root: Path | None = None) -> Path:
    return personas_dir(root) / TEAMS_FILE


def _load_teams(root: Path | None = None) -> dict[str, list[str]]:
    """读 teams.json → {team_id: [persona_id,...]}。缺失/损坏返回 {}（无团队）。"""
    import json
    f = _teams_path(root)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, list[str]] = {}
    for tid, members in data.items():
        if is_valid_id(tid) and isinstance(members, list):
            out[tid] = [str(m) for m in members if is_valid_id(str(m))]
    return out


def _save_teams(teams: dict[str, list[str]], root: Path | None = None) -> Path:
    import json
    base = personas_dir(root)
    base.mkdir(parents=True, exist_ok=True)
    f = _teams_path(root)
    f.write_text(json.dumps(teams, ensure_ascii=False, indent=2, sort_keys=True),
                 encoding="utf-8")
    return f


def list_teams(root: Path | None = None) -> dict[str, list[str]]:
    """全部团队 → 成员清单。优先 PG，回退文件。"""
    if _pg_available(root):
        from libs.persona_pg import list_teams_pg
        return list_teams_pg()

    return dict(sorted(_load_teams(root).items()))


def team_members(team_id: str, root: Path | None = None) -> list[str]:
    """某团队的成员清单；团队不存在返回 []。"""
    if _pg_available(root):
        from libs.persona_pg import list_teams_pg
        return list_teams_pg().get(team_id, [])

    return list(_load_teams(root).get(team_id, []))


def team_of(persona_id: str, root: Path | None = None) -> str:
    """某人格所属团队 id；不属于任何团队返回 DEFAULT_TEAM。"""
    if _pg_available(root):
        from libs.persona_pg import team_of_pg
        return team_of_pg(persona_id)

    for tid, members in _load_teams(root).items():
        if persona_id in members:
            return tid
    return DEFAULT_TEAM


def create_team(team_id: str, root: Path | None = None) -> dict[str, list[str]]:
    """建空团队（幂等：已存在则原样返回）。"""
    if not is_valid_id(team_id):
        raise TeamError(f"非法 team_id {team_id!r}：只允许 [A-Za-z0-9_-]，1~64 字符")

    if _pg_available(root):
        from libs.persona_pg import create_team_pg
        return create_team_pg(team_id)

    teams = _load_teams(root)
    teams.setdefault(team_id, [])
    _save_teams(teams, root)
    return {team_id: teams[team_id]}


def assign_member(team_id: str, persona_id: str, root: Path | None = None) -> dict[str, Any]:
    """把人格加入团队。单团队约束：已属别团队则先移出再加入（一队为主）。

    人格档案须已存在（防指向空气）。团队不存在自动建（与 create_team 幂等对齐）。
    """
    if not is_valid_id(team_id):
        raise TeamError(f"非法 team_id {team_id!r}")
    if not is_valid_id(persona_id):
        raise TeamError(f"非法 persona_id {persona_id!r}")

    if _pg_available(root):
        from libs.persona_pg import assign_member_pg
        return assign_member_pg(team_id, persona_id)

    # 回退：文件
    if not persona_yaml_path(persona_id, root).is_file():
        raise TeamError(f"人格档案不存在: {persona_id}（先用 /persona 或 /ascend 塑造）")
    teams = _load_teams(root)
    teams.setdefault(team_id, [])
    moved_from = None
    for tid, members in teams.items():
        if persona_id in members and tid != team_id:
            members.remove(persona_id)
            moved_from = tid
    if persona_id not in teams[team_id]:
        teams[team_id].append(persona_id)
        teams[team_id].sort()
    _save_teams(teams, root)
    return {"team_id": team_id, "persona_id": persona_id,
            "moved_from": moved_from, "members": teams[team_id]}


def _delete_persona_files(persona_id: str, root: Path | None = None) -> None:
    """删掉人格在磁盘上的档案（YAML 副本 + 立绘目录）。

    两种布局都处理：单份 ``<id>.yaml``（旧）与目录 ``<id>/persona.yaml``（新版
    多人格布局，向导/飞升写的就是这个）。

    为什么 PG 模式也要调它：YAML 是「可 git revert 的兜底副本」，PG 行删了、
    副本留着，就成了「列表看不到、读接口却读得到」的幽灵档案——2026-11-21
    前端体检实测（DELETE 回 200，目录还在；再 GET 仍返回内容）。
    """
    path = persona_yaml_path(persona_id, root)
    if path.is_file():
        path.unlink()
    folder = path.parent          # <base>/<id>（persona_yaml_path 已含 id 目录）
    nested = folder / "persona.yaml"
    if nested.is_file():
        nested.unlink()
    for sub in ("art", "figure"):
        d = folder / sub
        if d.is_dir():
            for f in d.iterdir():
                if f.is_file():
                    f.unlink()
            try:
                d.rmdir()
            except OSError:
                pass
    if folder.is_dir():
        try:
            folder.rmdir()
        except OSError:
            pass


def delete_persona(persona_id: str, root: Path | None = None) -> None:
    """删除一个人格档案。PG 模式删 personas 行（team_members 外键级联移出团队）；
    文件回退模式删 persona.yaml + 从 teams.json 所有团队移出。

    **两种模式都要清磁盘副本**（见 ``_delete_persona_files``）。

    不删已写入的记忆（属历史资产）。调用方负责处理「删的是激活人格」的回退。
    """
    if not is_valid_id(persona_id):
        raise PersonaIdError(persona_id)

    if _pg_available(root):
        from libs.persona_pg import delete_persona_pg
        delete_persona_pg(persona_id)
        _delete_persona_files(persona_id, root)
        return

    # 回退：文件
    _delete_persona_files(persona_id, root)
    teams = _load_teams(root)
    changed = False
    for tid, members in teams.items():
        if persona_id in members:
            members.remove(persona_id)
            changed = True
    if changed:
        _save_teams(teams, root)


def remove_from_teams(persona_id: str, root: Path | None = None) -> list[str]:
    """把人格从所有团队移出，返回被移出的 team_id 列表（PG 优先，回退文件）。"""
    if _pg_available(root):
        from libs.persona_pg import remove_member_all_pg
        return remove_member_all_pg(persona_id)

    teams = _load_teams(root)
    left: list[str] = []
    for tid, members in teams.items():
        if persona_id in members:
            members.remove(persona_id)
            left.append(tid)
    if left:
        _save_teams(teams, root)
    return left
