"""星型讨论组编排（v1.2.0 · N2）。

角色分工
--------
- **主持人（Host）**：本模块。拆题、选人、控轮次、收尾总结。
- **讨论者（Personas）**：由 API 层调 ``cortex.run`` 生成发言，本模块不碰 LLM。
- **用户**：可随时插话（mode=user），也可只给一个主题看人格自己聊（mode=topic）。

三种会话形态
------------
- ``user``  ：人格↔用户。沿用既有 /group/chat 行为（随机/智能抽人）。
- ``topic`` ：围绕主题。主持人把主题拆成 2~3 个子议题，跑 rounds 轮，
              每轮按「@显式 > 人设卡命中 > 记忆相关度 > 公平衰减」选发言人。
- ``free``  ：人格↔人格自由讨论。不拆题，只保证换人、公平、承接上文。

为什么是星型
------------
所有发言都经主持人编排（选人/上下文/落库），人格之间不点对点直连：
- 上下文一致：每个人看到的是同一份「主题 + 子议题 + 前几轮发言」；
- 可回放：每条 turn 都落到组 transcript（见下），刷新/切组不丢；
- 可控成本：轮次与发言人数写死上限，不会被 LLM 自由接龙拖爆。

历史回放
--------
记忆库里的 group episode 只是 40 字摘要（供 recall 用），**不是**给 UI 回放的
全文。所以本模块单独维护一份结构化 transcript：

    data/personas/group_sessions/<group_id>.json
    {"sessions": {"<sid>": {session_id, topic, mode, rounds, subtopics,
                            created_ms, updated_ms, turns: [...], summary}}}

每个组保留最近 20 场、每场最多 200 条 turn（防文件无限膨胀）。
记忆库仍按 §9.3 写 team_id=group:<gid> 的摘要，二者职责分开：
transcript = 人看的原文回放；memory = 人格 recall 的上下文。

设计取舍
--------
* 选人打分**确定性**（同分按 persona_id），便于测试与复现；不引入随机抖动。
* 总结是**启发式**（立场词 + 问句），不额外烧一次 LLM；语义质量有限，但
  能满足「谁支持/谁反对/争在哪里」的结构化展示。
"""
from __future__ import annotations

import json
import re

from libs.groups import _score_by_recall
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from libs.personas import PERSONAS_DIR

SESSIONS_DIR_NAME = "group_sessions"
MAX_SESSIONS_PER_GROUP = 20
MAX_TURNS_PER_SESSION = 200
MAX_SUBTOPICS = 3

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SPLIT_RE = re.compile(r"[;；\n]+")
_SENTENCE_RE = re.compile(r"[。！？!?]+")

# 拆题模板：主题没有显式分句时，按「是什么 / 争什么 / 怎么办」三个角度展开。
_ANGLES = (
    "是什么：核心概念与现状",
    "争什么：各方立场与理由",
    "怎么办：结论与下一步",
)

_SUPPORT_WORDS = ("支持", "赞成", "同意", "应该", "值得", "必要", "优势", "好处",
                  "推荐", "可行", "可以", "有意义")
_OPPOSE_WORDS = ("反对", "不建议", "不该", "风险", "弊端", "危险", "问题", "浪费",
                 "不可行", "担心", "慎重", "先别", "代价")
_OPEN_WORDS = ("不确定", "待定", "还不清楚", "需要更多", "存疑", "说不清", "看情况")

_LOCK = threading.Lock()          # transcript 读改写串行化（进程内）


class GroupHubError(ValueError):
    """编排参数非法（空主题 / 轮次越界 / session_id 非法等）。"""


# ---------------------------------------------------------------- 会话 id

def new_session_id() -> str:
    """给一场讨论生成短会话 id（时间可读 + 随机后缀防撞）。"""
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def normalize_session_id(session_id: str | None) -> str:
    """校验外部传入的 session_id；空则新生成。"""
    if not session_id:
        return new_session_id()
    sid = str(session_id).strip()
    if not _SESSION_ID_RE.match(sid):
        raise GroupHubError(f"非法 session_id {session_id!r}：只允许 [A-Za-z0-9_-]，1~64 字符")
    return sid


# ---------------------------------------------------------------- 主持人：拆题

def split_subtopics(topic: str, max_n: int = MAX_SUBTOPICS) -> list[str]:
    """把主题拆成 2~3 个子议题。

    - 主题里已有分句（``;`` / ``；`` / 换行）→ 直接按分句切，最多 max_n 段。
    - 只有一句话 → 用「是什么 / 争什么 / 怎么办」三角度模板展开。
    """
    t = (topic or "").strip()
    if not t:
        return []
    n = max(2, min(int(max_n), MAX_SUBTOPICS))
    parts = [p.strip(" 。.!?") for p in _SPLIT_RE.split(t) if p.strip()]
    if len(parts) >= 2:
        return parts[:n]
    return [f"「{t}」{angle}" for angle in _ANGLES[:n]]


# ---------------------------------------------------------------- 主持人：选人

def pick_speaker(*, topic: str, subtopic: str, members: list[str], mem, team_id: str,
                 spoken: dict[str, int] | None = None,
                 last_speaker: str | None = None,
                 exclude: set[str] | None = None,
                 explicit: str | None = None) -> str | None:
    """选下一位发言人（确定性打分，星型编排的核心）。

    打分信号（§9.3）：
    1. **@显式**：用户/主题里点名 → 直接最高优先（+100）。
    2. **人设卡命中**：话题里出现 persona_id（当前无统一人设卡读取接口，
       退化为 id 命中）→ +4。
    3. **私密记忆相关度**：``_score_by_recall`` 的分数，封顶 5 分，
       避免一条超高分记忆永久垄断话筒。
    4. **公平衰减**：``2 / (1 + 已发言次数)``——没说过话的人天然占优。
    5. **换人说**：上一位发言者 -1，避免同一人连续独白（观点冲突靠
       「换立场的人来接」近似实现，真冲突由总结环节提取）。
    """
    spoken = spoken or {}
    skip = set(exclude or ())
    candidates = [p for p in members if p not in skip]
    if not candidates:
        return None
    if explicit and explicit in candidates:
        return explicit                       # @显式：无需再算
    hay = f"{topic or ''} {subtopic or ''}".lower()
    scores: dict[str, float] = {}
    for pid in candidates:
        s = 0.0
        if pid.lower() and pid.lower() in hay:
            s += 4.0
        try:
            recall = _score_by_recall(f"{topic or ''} {subtopic or ''}", pid, mem, team_id)
        except Exception:                     # noqa: BLE001
            recall = 0.0
        if recall > 0:
            s += min(float(recall), 5.0)
        s += 2.0 / (1 + int(spoken.get(pid, 0)))
        if pid == last_speaker:
            s -= 1.0
        scores[pid] = s
    # 同分按 persona_id 排序，保证可复现（测试与回放都依赖这一点）
    return sorted(candidates, key=lambda p: (-scores[p], p))[0]


def extract_explicit(text: str, members: list[str]) -> str | None:
    """从文本里找显式点名（``@pid`` 或裸 id 命中）。多命中时取最靠前的。"""
    low = (text or "").lower()
    hits: list[tuple[int, str]] = []
    for pid in members:
        idx = low.find(pid.lower())
        if idx >= 0:
            hits.append((idx, pid))
    return sorted(hits)[0][1] if hits else None


# ---------------------------------------------------------------- 主持人：拼上下文

def clip(text: str, width: int) -> str:
    t = re.sub(r"\s+", " ", (text or "")).strip()
    return t if len(t) <= width else t[:width] + "…"


def build_prompt(*, topic: str, subtopic: str, round_no: int, rounds: int,
                 history: list[dict[str, Any]], self_pid: str,
                 mode: str = "topic", budget: int = 1600) -> str:
    """给某位发言人的输入：主题 + 子议题 + 前几轮**他人**发言（按字符预算截断）。

    ``history`` 是已知 turn 列表（含自己上一轮的发言——让它知道「这话我说过」）。
    截断策略：单条发言最多 160 字，总预算 budget（≈ 800 token 的中文量），
    从最新往回取，保证近处上下文完整。
    """
    head = [f"【讨论主题】{topic}"]
    if subtopic:
        head.append(f"【本轮子议题】{subtopic}")
    head.append(f"【轮次】第 {max(1, int(round_no))}/{max(1, int(rounds))} 轮")
    body: list[str] = []
    used = 0
    for h in reversed(history):
        if h.get("role") == "user":
            line = f"用户：{clip(str(h.get('text') or ''), 160)}"
        else:
            line = f"{h.get('persona_id')}：{clip(str(h.get('text') or ''), 160)}"
        if used + len(line) > budget:
            break
        body.append(line)
        used += len(line) + 1
    body.reverse()
    if body:
        head.append("【此前发言】")
        head.extend(body)
    if mode == "free":
        head.append(f"你是 {self_pid}。请承接上文自由交流：可附和、可提问、可反驳，"
                    "一次说 1~3 句，不要复读自己的话。")
    else:
        head.append(f"你是 {self_pid}。请围绕子议题发表观点：承接上文、可呼应或反驳他人，"
                    "一到三句话，不要复读自己的话。")
    return "\n".join(head)


# ---------------------------------------------------------------- 主持人：总结

def stance(text: str) -> str:
    """启发式立场判定：support / oppose / neutral（立场词计数取多数）。"""
    t = text or ""
    pos = sum(t.count(w) for w in _SUPPORT_WORDS)
    neg = sum(t.count(w) for w in _OPPOSE_WORDS)
    if pos > neg:
        return "support"
    if neg > pos:
        return "oppose"
    return "neutral"


def _first_sentence(text: str, width: int = 40) -> str:
    parts = [p for p in _SENTENCE_RE.split(text or "") if p.strip()]
    return clip(parts[0] if parts else (text or ""), width)


def summarize_turns(topic: str, turns: list[dict[str, Any]]) -> dict[str, Any]:
    """收尾总结卡：共识 / 分歧 / 待议 + 谁支持谁反对。

    纯启发式（不额外调 LLM）：
    - 每条 assistant turn 按立场词判支持/反对，按人聚合（取发言字数加权多数）；
    - 支持与反对两边都有人 → 分歧；只有一边 → 单向共识；都没有 → 未表态；
    - 以问号结尾或含「不确定/待定/需要更多」的发言 → 待议。
    """
    by_person: dict[str, dict[str, Any]] = {}
    for t in turns:
        if t.get("role") == "user":
            continue
        pid = str(t.get("persona_id") or "")
        text = str(t.get("text") or "")
        if not pid or not text.strip():
            continue
        rec = by_person.setdefault(pid, {"support": 0, "oppose": 0, "neutral": 0,
                                        "chars": 0, "first": ""})
        rec["chars"] += len(text)
        if not rec["first"]:
            rec["first"] = _first_sentence(text)
        rec[stance(text)] += 1

    support = [p for p, r in by_person.items() if r["support"] > r["oppose"] > 0
               or (r["support"] > 0 and r["oppose"] == 0)]
    oppose = [p for p, r in by_person.items() if r["oppose"] > r["support"] >= 0]
    neutral = [p for p in by_person if p not in support and p not in oppose]

    consensus: list[str] = []
    divergence: list[str] = []
    if support and oppose:
        for a in support:
            for b in oppose:
                divergence.append(f"{a} 倾向支持，{b} 倾向反对；争议围绕「{topic}」展开")
    elif support:
        consensus.append("与会者整体倾向支持：" + "、".join(support))
    elif oppose:
        consensus.append("与会者整体倾向反对：" + "、".join(oppose))
    else:
        consensus.append("尚未形成明确立场，讨论更多在铺陈信息")

    open_questions = [
        f"{t.get('persona_id')}：{_first_sentence(str(t.get('text') or ''))}"
        for t in turns
        if t.get("role") != "user"
        and (str(t.get("text") or "").rstrip().endswith(("?", "？"))
             or any(w in str(t.get("text") or "") for w in _OPEN_WORDS))
    ]

    lines = [f"主题：{topic}"]
    lines += ["共识：" + c for c in consensus]
    lines += ["分歧：" + d for d in divergence]
    if open_questions:
        lines.append("待议：" + "；".join(open_questions[:5]))
    return {
        "topic": topic,
        "participants": list(by_person),
        "support": support,
        "oppose": oppose,
        "neutral": neutral,
        "consensus": consensus,
        "divergence": divergence,
        "open_questions": open_questions,
        "text": "\n".join(lines),
    }


# ---------------------------------------------------------------- transcript

def _sessions_path(group_id: str, root: Path | None = None) -> Path:
    base = Path(root) if root is not None else PERSONAS_DIR
    return base / SESSIONS_DIR_NAME / f"{group_id}.json"


def _load_all(group_id: str, root: Path | None = None) -> dict[str, Any]:
    f = _sessions_path(group_id, root)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"group_id": group_id, "sessions": {}}
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
        return {"group_id": group_id, "sessions": {}}
    return data


def _save_all(group_id: str, data: dict[str, Any], root: Path | None = None) -> Path:
    f = _sessions_path(group_id, root)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return f


def start_session(group_id: str, *, session_id: str, topic: str | None = None,
                  mode: str = "user", rounds: int = 1,
                  subtopics: list[str] | None = None, root: Path | None = None) -> dict[str, Any]:
    """开一场讨论（幂等：同 session_id 再次调用返回已有场次，不重置 turns）。"""
    sid = normalize_session_id(session_id)
    now = int(time.time() * 1000)
    with _LOCK:
        data = _load_all(group_id, root)
        sessions = data["sessions"]
        s = sessions.get(sid)
        if s is None:
            s = {"session_id": sid, "topic": topic, "mode": mode,
                 "rounds": int(rounds), "subtopics": list(subtopics or []),
                 "created_ms": now, "updated_ms": now, "turns": [], "summary": None}
            sessions[sid] = s
            # 只保留最近 N 场（按 created_ms 倒序淘汰）
            if len(sessions) > MAX_SESSIONS_PER_GROUP:
                keep = sorted(sessions.values(), key=lambda x: x.get("created_ms", 0),
                              reverse=True)[:MAX_SESSIONS_PER_GROUP]
                data["sessions"] = {x["session_id"]: x for x in keep}
        _save_all(group_id, data, root)
    return dict(s)


def append_turn(group_id: str, session_id: str, *,
                persona_id: str, text: str, role: str = "assistant",
                round_no: int = 1, subtopic: str | None = None,
                root: Path | None = None) -> dict[str, Any]:
    """追加一条发言到 transcript（自动编号 turn）。"""
    sid = normalize_session_id(session_id)
    now = int(time.time() * 1000)
    with _LOCK:
        data = _load_all(group_id, root)
        s = data["sessions"].get(sid)
        if s is None:
            s = {"session_id": sid, "topic": None, "mode": "user", "rounds": 1,
                 "subtopics": [], "created_ms": now, "updated_ms": now,
                 "turns": [], "summary": None}
            data["sessions"][sid] = s
        turn = {
            "turn": len(s["turns"]) + 1,
            "round": int(round_no),
            "persona_id": persona_id,
            "role": role,
            "text": (text or "").strip(),
            "subtopic": subtopic,
            "ts": now,
        }
        s["turns"].append(turn)
        if len(s["turns"]) > MAX_TURNS_PER_SESSION:
            s["turns"] = s["turns"][-MAX_TURNS_PER_SESSION:]
        s["updated_ms"] = now
        _save_all(group_id, data, root)
    return turn


def finish_session(group_id: str, session_id: str, summary: dict[str, Any] | None,
                   root: Path | None = None) -> dict[str, Any] | None:
    """写入总结卡并收尾。"""
    sid = normalize_session_id(session_id)
    with _LOCK:
        data = _load_all(group_id, root)
        s = data["sessions"].get(sid)
        if s is None:
            return None
        s["summary"] = summary
        s["updated_ms"] = int(time.time() * 1000)
        _save_all(group_id, data, root)
        out = dict(s)
    return out


def list_history(group_id: str, session_id: str | None = None,
                 limit_sessions: int = 10, root: Path | None = None) -> dict[str, Any]:
    """回放：返回最近若干场讨论（含 turns 与 summary），最新在前。

    ``session_id`` 给了就只返回那一场（找不到→空列表）。
    """
    with _LOCK:
        data = _load_all(group_id, root)
    sessions = list(data["sessions"].values())
    if session_id:
        sid = normalize_session_id(session_id)
        sessions = [s for s in sessions if s.get("session_id") == sid]
    sessions.sort(key=lambda x: x.get("created_ms", 0), reverse=True)
    sessions = sessions[: max(1, min(int(limit_sessions), MAX_SESSIONS_PER_GROUP))]
    return {"group_id": group_id, "sessions": sessions, "count": len(sessions)}
