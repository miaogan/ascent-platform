"""讨论组（group）：跨 IP 多人格临时会话圈。

与 libs/personas.py 的 team 区别
-------------------------------
- **team**（teams.json）= IP/剧情层面的长期归属（衔尾蛇/赛博朋克），单团队归属，
  代表「这伙人在原作里有共同经历」。
- **group**（groups.json）= 用户临时拉的「讨论组」，跨 IP 随意组合，
  一个人格可同时在多个讨论组里。比如「Alpha+Alpha+Beta」凑一桌谈存在主义。

记忆模型
--------
讨论组的共享记忆 = 复用 memory 的 team_id 维度，把 group_id 当 team_id 写：
- 组内对话/沉淀：``team_id=group:<gid>`` + ``persona_id=_default`` + shareable=false
- 这样 recall(scope=某人格, team_id=group:gid) 自动取「人格私密 ∪ 组共享 ∪ 全局」，
  与既有三路检索/隔离语义完全对齐（语义 A）。
- 加 ``group:`` 前缀避免与 IP 团队 id 撞名（团队表和讨论组表物理隔离）。

数据文件
--------
``data/personas/groups.json``：
    {"<group_id>": {"name": "...", "members": ["v", "alpha", ...], "created_ms": 123}}

智能选人（2026-10-24 新增）
--------------------------
- 纯随机（``random.sample``）保留为默认模式，适合闲聊。
- ``smart_pick_responders`` 用记忆相关度打分：对每个候选人，
  以用户输入为 query 调 ``mem.recall(..., persona_id=pid, team_id=group:gid)``，
  取 episodes+facts 的 score 总和作为「该人格和这个话题的亲近度」。
- 加随机扰动（±jitter）后排序，保留讨论组的意外感——不是纯 top-k。
- 智能接话：一轮回复后判断「该不该有人接」（被点名/有争议/问题悬而未决），
  从剩余成员里智能选一个追加回复。

设计取舍
--------
* **可跨 IP**：成员只是 persona_id 引用，校验档案存在即可，不管原属哪个 IP 团队。
* **多组归属**：一个人格可同时属多个讨论组（与 team 的单归属不同——team 表归属，
  group 表会话）。
* **不碰 teams.json**：两个文件、两套语义，互不影响。
* **防路径穿越/校验**：group_id 与 persona_id 同一套字符规则。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from libs.personas import PERSONAS_DIR, is_valid_id, persona_yaml_path

GROUPS_FILE = "groups.json"
# group_id 落记忆时加此前缀当 team_id 用，避免与 IP 团队撞名。
MEMORY_TEAM_PREFIX = "group:"

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MIN_MEMBERS = 1           # 至少 1 个（单人讨论组=私聊的另一种形态）
MAX_MEMBERS = 12          # 一个组最多 12 人（抽 N 个回复时上限 N<=members）


class GroupError(ValueError):
    """讨论组操作非法（id 非法 / 组不存在 / 成员非法等）。"""


def _groups_path(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else PERSONAS_DIR
    return base / GROUPS_FILE


def _load_groups(root: Path | None = None) -> dict[str, dict[str, Any]]:
    """读 groups.json → {group_id: {name, members, created_ms}}。缺失/损坏返回 {}。"""
    f = _groups_path(root)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for gid, g in data.items():
        if not is_valid_id(gid) or not isinstance(g, dict):
            continue
        members = [m for m in (g.get("members") or []) if is_valid_id(str(m))]
        out[gid] = {
            "name": str(g.get("name") or gid),
            "members": members,
            "created_ms": int(g.get("created_ms") or 0),
        }
    return out


def _save_groups(groups: dict[str, dict[str, Any]], root: Path | None = None) -> Path:
    base = Path(root) if root is not None else PERSONAS_DIR
    base.mkdir(parents=True, exist_ok=True)
    f = _groups_path(root)
    f.write_text(json.dumps(groups, ensure_ascii=False, indent=2, sort_keys=True),
                 encoding="utf-8")
    return f


def memory_team_id(group_id: str) -> str:
    """讨论组在记忆库里的 team_id 形式：group:<gid>。"""
    return f"{MEMORY_TEAM_PREFIX}{group_id}"


def list_groups(root: Path | None = None) -> dict[str, dict[str, Any]]:
    """全部讨论组 → {group_id: {name, members, created_ms}}，按 group_id 排序。"""
    return dict(sorted(_load_groups(root).items()))


def get_group(group_id: str, root: Path | None = None) -> dict[str, Any] | None:
    """取一个讨论组；不存在返回 None。"""
    return _load_groups(root).get(group_id)


def group_members(group_id: str, root: Path | None = None) -> list[str]:
    """某组成员清单；组不存在返回 []。"""
    g = get_group(group_id, root)
    return list(g["members"]) if g else []


def _check_group_id(group_id: str) -> str:
    if not is_valid_id(group_id):
        raise GroupError(f"非法 group_id {group_id!r}：只允许 [A-Za-z0-9_-]，1~64 字符")
    return group_id


def _check_member(persona_id: str, root: Path | None = None) -> str:
    """成员须已建档案（防指向空气）。

    ⚠️ 不能用「persona.yaml 存不存在」来判定：人格事实源早已迁到 PostgreSQL，
    六主角只有 PG 一份、没有 YAML 文件——那样会把他们全部误判成"没档案"，
    加不进讨论组。只有显式给了 personas_root（测试隔离）才按文件判定。
    """
    if not is_valid_id(persona_id):
        raise GroupError(f"非法 persona_id {persona_id!r}")
    if root is not None:
        if not persona_yaml_path(persona_id, root).is_file():
            raise GroupError(f"人格档案不存在: {persona_id}（先塑造再加入讨论组）")
        return persona_id
    from libs import personas as _ps
    if persona_id not in _ps.list_personas():
        raise GroupError(f"人格档案不存在: {persona_id}（先塑造再加入讨论组）")
    return persona_id


def create_group(group_id: str, name: str | None = None,
                 members: list[str] | None = None,
                 root: Path | None = None) -> dict[str, Any]:
    """建讨论组（幂等：已存在则合并成员，不覆盖名字除非传了新名字）。

    初始成员逐个校验档案存在。一个人格可同时属多个讨论组（与 team 单归属不同）。
    """
    gid = _check_group_id(group_id)
    groups = _load_groups(root)
    g = groups.setdefault(gid, {"name": name or gid, "members": [], "created_ms": 0})
    if name:
        g["name"] = name
    if not g["created_ms"]:
        g["created_ms"] = int(time.time() * 1000)
    added = []
    for pid in (members or []):
        _check_member(pid, root)
        if pid not in g["members"]:
            if len(g["members"]) >= MAX_MEMBERS:
                raise GroupError(f"组 {gid} 成员已达上限 {MAX_MEMBERS}")
            g["members"].append(pid)
            added.append(pid)
    g["members"].sort()
    _save_groups(groups, root)
    return {"group_id": gid, "name": g["name"], "members": g["members"],
            "added": added, "created_ms": g["created_ms"]}


def join_group(group_id: str, persona_id: str, root: Path | None = None) -> dict[str, Any]:
    """把人格拉进讨论组（幂等）。人格档案须已存在。"""
    gid = _check_group_id(group_id)
    pid = _check_member(persona_id, root)
    groups = _load_groups(root)
    if gid not in groups:
        raise GroupError(f"讨论组不存在: {gid}（先 create_group）")
    g = groups[gid]
    if pid not in g["members"]:
        if len(g["members"]) >= MAX_MEMBERS:
            raise GroupError(f"组 {gid} 成员已达上限 {MAX_MEMBERS}")
        g["members"].append(pid)
        g["members"].sort()
        _save_groups(groups, root)
    return {"group_id": gid, "persona_id": pid, "members": g["members"]}


def leave_group(group_id: str, persona_id: str, root: Path | None = None) -> dict[str, Any]:
    """把人格移出讨论组（幂等）。移空不删组（组记忆仍在记忆里）。"""
    gid = _check_group_id(group_id)
    groups = _load_groups(root)
    if gid not in groups:
        raise GroupError(f"讨论组不存在: {gid}")
    g = groups[gid]
    removed = persona_id in g["members"]
    if removed:
        g["members"].remove(persona_id)
        _save_groups(groups, root)
    return {"group_id": gid, "persona_id": persona_id, "removed": removed,
            "members": g["members"]}


def delete_group(group_id: str, root: Path | None = None) -> dict[str, Any]:
    """删除讨论组（只删登记表，不删已写入的组记忆——记忆在 memory.db 里）。"""
    gid = _check_group_id(group_id)
    groups = _load_groups(root)
    if gid not in groups:
        raise GroupError(f"讨论组不存在: {gid}")
    g = groups.pop(gid)
    _save_groups(groups, root)
    return {"group_id": gid, "deleted": True, "had_members": g["members"]}


# ---------------------------------------------------------------- 智能选人

def _score_by_recall(text: str, persona_id: str, mem, team_id: str) -> float:
    """用记忆相关度给候选人打分：对某人格 recall 用户输入，取命中条目的 score 总和。

    分越高 = 该人格的私密记忆里和这个话题越相关，越适合接话。
    全部 miss 时返回 0.0（此时智能选人就退化成纯随机）。

    打分策略：
    - **只看人格私密记忆**（team_id=None，persona_id=pid）：不同人格对同一话题的
      私密经历/知识不同，这是**区分度的唯一来源**。
    - 组共享记忆（team_id=group:gid）对所有人一样，无法区分谁更适合，
      反而会在反复对话后稀释私密记忆的区分度——故不计入。
    """
    try:
        # 私密视角：team_id=None（只看该人格自己的私密记忆，区分度来源）
        r = mem.recall(text, persona_id=persona_id, team_id=None)
    except Exception:                     # noqa: BLE001
        return 0.0

    def _sum_scores(r) -> float:
        return sum(it.score for it in r.episodes) + sum(it.score for it in r.facts)

    return _sum_scores(r)


def smart_pick_responders(text: str, members: list[str], n: int,
                          mem, team_id: str, jitter: float = 0.1) -> list[str]:
    """智能选人：记忆相关度打分 + 随机扰动，取 top n。

    1. 对每个候选人调 ``_score_by_recall`` 取相关度分。
    2. 加 ±jitter 的随机扰动（保留讨论组的意外感——不是纯 top-k）。
       jitter 默认 0.1：够让低分者偶尔爆冷，但不至于淹没真实的相关度差异。
    3. 按扰动后分数降序取前 n 个。

    全部候选人分数为 0 时退化成 ``random.sample``（纯随机）。
    """
    import random
    n = max(1, min(int(n), len(members)))
    scored = []
    for pid in members:
        s = _score_by_recall(text, pid, mem, team_id)
        jittered = s + random.uniform(-jitter, jitter)
        scored.append((pid, s, jittered))
    # 全 0 分：智能选人失效，退化成纯随机
    if all(s == 0.0 for _, s, _ in scored):
        return random.sample(members, n)
    scored.sort(key=lambda x: x[2], reverse=True)
    return [pid for pid, _, _ in scored[:n]]


# ---------------------------------------------------------------- 智能接话

def should_chain_reply(text: str, replies: list[dict[str, Any]],
                       remaining: list[str]) -> bool:
    """判断该不该有人接话。触发条件（任一命中）：
    1. 用户输入里 @ 了组里某成员（@名字 或 直接喊名字）。
    2. 已有回复里点了剩下某成员的名字（「xxx 你怎么看」式互动）。
    3. 问题悬而未决：用户输入以「吗/呢/？/?」结尾，且已有回复都没给出明确结论
       （回复长度 < 20 或含「不知道」「不确定」「没答案」等）。
    """
    if not remaining:
        return False
    text_lower = text.lower()
    # 条件 1：用户 @ 了组里某成员
    for pid in remaining:
        if f"@{pid.lower()}" in text_lower or pid.lower() in text_lower:
            return True
    # 条件 2：已有回复里点了剩下某成员的名字
    for r in replies:
        reply_text = (r.get("reply") or "").lower()
        for pid in remaining:
            if pid.lower() in reply_text:
                return True
    # 条件 3：问题悬而未决
    question_marks = ("吗", "呢", "？", "?")
    is_question = any(text.strip().endswith(m) for m in question_marks)
    if is_question:
        vague_words = ("不知道", "不确定", "没答案", "说不清", "难说", "看情况")
        all_vague = all(
            len((r.get("reply") or "").strip()) < 20
            or any(w in (r.get("reply") or "") for w in vague_words)
            for r in replies
        )
        if all_vague and replies:
            return True
    return False


def pick_chain_responder(text: str, replies: list[dict[str, Any]],
                         remaining: list[str], mem, team_id: str) -> str | None:
    """从剩余成员里智能选一个接话者。
    复用 ``smart_pick_responders`` 的逻辑，但 n=1 且从 remaining 里选。
    """
    if not remaining:
        return None
    picked = smart_pick_responders(text, remaining, 1, mem, team_id)
    return picked[0] if picked else None
