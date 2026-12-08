"""直播投票：主播发起 → 观众投 → 实时计票 → 到点结算。

设计取舍（写代码前定死）
------------------------
* **纯内存、单活跃投票**：投票是直播的瞬时互动，没落库价值——播完就完。
  房间本身就单例，投票跟着单例走，一次只有一场进行中的投票（再发起=覆盖）。
* **一人一票、可改票**：记 ``user_id → choice_index``，重复投=改票（后投覆盖前投），
  不是刷票。观众改主意是常态，别让"改票"变成"投两票"。
* **零商业化**：纯互动，不涉及任何付费/打赏——观众用投票影响直播走向。
* **不参与翻牌**：投票走独立通道（WS ``vote`` 帧 / ``/room/vote`` API），
  不进弹幕挑选器、不占 LLM、不写记忆。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

MIN_OPTIONS = 2
MAX_OPTIONS = 6
DEFAULT_DURATION_S = 60
MAX_DURATION_S = 600


@dataclass
class Vote:
    """一场进行中的投票。"""
    vote_id: str
    question: str
    options: tuple[str, ...]
    created_ms: int
    duration_s: int
    creator: str = ""                       # 发起人（房管/主播昵称）
    # user_id → option_index。一人一票、改票覆盖。
    ballots: dict[str, int] = field(default_factory=dict)

    def deadline_ms(self) -> int:
        return self.created_ms + self.duration_s * 1000

    def is_open(self, now_ms: int) -> bool:
        return now_ms < self.deadline_ms()


class VoteManager:
    """管理房间当前投票：发起 / 投票 / 计票 / 结算。纯内存。"""

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self.current: Vote | None = None

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    # ------------------------------------------------------------ 生命周期
    def start(self, question: str, options: list[str] | tuple[str, ...],
              duration_s: int = DEFAULT_DURATION_S, creator: str = "") -> Vote:
        """发起投票。校验：问题非空、选项 2~6 个且非空去重、时长封顶。

        覆盖进行中的旧投票（直播节奏：新话题来了旧的自然作废）。
        """
        q = (question or "").strip()
        if not q:
            raise ValueError("投票问题不能为空")
        opts = []
        seen = set()
        for o in options:
            o = (o or "").strip()[:24]
            if o and o not in seen:
                seen.add(o)
                opts.append(o)
        if not (MIN_OPTIONS <= len(opts) <= MAX_OPTIONS):
            raise ValueError(f"选项需 {MIN_OPTIONS}~{MAX_OPTIONS} 个（去重后）")
        dur = max(5, min(int(duration_s), MAX_DURATION_S))
        v = Vote(vote_id=uuid.uuid4().hex[:10], question=q, options=tuple(opts),
                 created_ms=self._now_ms(), duration_s=dur, creator=creator)
        self.current = v
        return v

    def cast(self, user_id: str, option_index: int) -> tuple[bool, str]:
        """投/改一票。返回 (是否受理, 提示)。不受理不抛错（弹幕场景要软失败）。"""
        v = self.current
        if v is None:
            return False, "当前没有进行中的投票"
        if not v.is_open(self._now_ms()):
            return False, "投票已结束"
        if not (0 <= int(option_index) < len(v.options)):
            return False, f"选项超出范围（0~{len(v.options) - 1}）"
        v.ballots[str(user_id)] = int(option_index)
        return True, f"已投给「{v.options[option_index]}」"

    def tally(self) -> list[int]:
        """各选项得票数（按 options 顺序）。"""
        v = self.current
        if v is None:
            return []
        counts = [0] * len(v.options)
        for idx in v.ballots.values():
            if 0 <= idx < len(counts):
                counts[idx] += 1
        return counts

    def result(self, now_ms: int | None = None) -> dict | None:
        """结算快照：问题/选项/得票/总票数/是否进行中/领先项。无投票返回 None。"""
        v = self.current
        if v is None:
            return None
        now = self._now_ms() if now_ms is None else now_ms
        counts = self.tally()
        total = sum(counts)
        lead_idx = counts.index(max(counts)) if total else -1
        return {
            "vote_id": v.vote_id,
            "question": v.question,
            "options": list(v.options),
            "counts": counts,
            "total": total,
            "voters": len(v.ballots),
            "open": v.is_open(now),
            "remaining_s": max(0, (v.deadline_ms() - now) // 1000),
            "creator": v.creator,
            "leader_index": lead_idx,
            "leader": (v.options[lead_idx] if 0 <= lead_idx < len(v.options) else ""),
        }

    def close_if_due(self, now_ms: int | None = None) -> dict | None:
        """到点了就结算并清空（返回结果快照），没到点/没投票返回 None。"""
        v = self.current
        if v is None:
            return None
        now = self._now_ms() if now_ms is None else now_ms
        if v.is_open(now):
            return None
        snap = self.result(now)
        self.current = None
        return snap


def parse_choice_from_text(text: str, option_count: int) -> int | None:
    """从弹幕文本解析投票意向：数字序号（1 起）→ 选项 index（0 起）。

    观众习惯打 "1"/"2" 而不是 "0"/"1"。只认独立的 1~N 数字 token，
    不把"我1点睡"这种当成票（要求整句就是数字，或"选1"/"投2"这种明确口令）。
    解析不出返回 None（这条弹幕不是投票）。
    """
    t = (text or "").strip()
    if not t:
        return None
    # 纯数字："1" "2"
    if t.isdigit():
        n = int(t)
        return n - 1 if 1 <= n <= option_count else None
    # 明确口令："选2" "投3" "选 2" "vote 1"
    low = t.lower()
    for prefix in ("选", "投", "vote", "v"):
        if low.startswith(prefix):
            rest = low[len(prefix):].strip()
            if rest.isdigit():
                n = int(rest)
                return n - 1 if 1 <= n <= option_count else None
    return None
