"""弹幕加权节流挑选器：直播式聊天室里"LLM 回不过来，每 N 秒挑一条"的决策核心。

为什么单独一个纯函数模块
------------------------
挑选逻辑是整个聊天室**最容易出体验问题**的地方（谁被翻牌、谁被冷落），
必须能离线单测、可复现，所以本模块：

* **零 I/O、零网络、零 LLM**：输入一帧弹幕快照 + 用户权重表，输出选中的那条；
* 时间用显式参数 ``now_ms`` 传入，测试里可以完全控制时钟；
* 所有可调项集中在 ``PickPolicy``，房间端从 config 读进来。

打分公式（越高越优先）
----------------------
    score = 基础优先级(身份权重 w) × 提问加成 × 长度加成 × 新鲜度衰减

* **身份权重 w**：来自 libs/fandom.FanProfile.weight（总督>提督>舰长>牌>关注>路人）；
* **提问加成**：带 ? / ？ / 吗 / 呢 等疑问特征的弹幕更像"在跟主播说话"，
  给 ×``question_bonus``——路人问问题也能压过潜水舰长，房间才不死；
* **长度加成**：过短（"666"）降权、适中不奖不罚、较长（认真说话）略升；
* **新鲜度**：弹幕在队列里每待 ``half_life_ms`` 分数减半——老弹幕要么早被挑走，
  要么慢慢沉底，不会永远不烂在队里。

硬性过滤（先于打分）
--------------------
* 同一用户 ``user_cooldown_ms`` 内已被翻过牌 → 其新弹幕本轮跳过（防一人霸屏）；
* 黑名单词 / 纯表情 / 超长弹幕直接丢弃（不进队列）；
* 队列满 ``max_pending`` 时丢**分数最低**的，而不是 FIFO——高贵弹幕不该被后来的"666"挤掉。
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 策略
DEFAULT_REPLY_INTERVAL_MS = 8_000     # 每 8 秒最多回一条（LLM+TTS 的真实节奏）
DEFAULT_USER_COOLDOWN_MS = 60_000     # 同一用户被翻牌后 60s 内不再翻


@dataclass(frozen=True)
class PickPolicy:
    reply_interval_ms: int = DEFAULT_REPLY_INTERVAL_MS
    user_cooldown_ms: int = DEFAULT_USER_COOLDOWN_MS
    question_bonus: float = 1.8       # 带疑问特征 ×1.8
    long_bonus: float = 1.3           # ≥long_min_chars 字 ×1.3
    long_min_chars: int = 15
    short_penalty: float = 0.4        # ≤short_max_chars 字 ×0.4（"666""来了"）
    short_max_chars: int = 4
    half_life_ms: int = 30_000        # 排队 30s 分数减半
    max_pending: int = 200            # 队列上限，溢出丢最低分
    max_chars: int = 80               # 超长弹幕直接拒收
    min_score: float = 0.05           # 低于此分不值得回（全是沉没老弹幕时宁可沉默）


# ---------------------------------------------------------------- 弹幕
@dataclass(frozen=True)
class Danmaku:
    user_id: str
    nickname: str
    text: str
    ts_ms: int
    title: str = ""                   # 展示头衔（总督/舰长/粉丝牌N级…），广播时透传

    def __post_init__(self):
        object.__setattr__(self, "text", (self.text or "").strip())


_QUESTION_RE = re.compile(r"[?？]|吗\b|呢\b|什么|怎么|为什么|哪|谁|多少|能不能|可以不可以|是不是|有没有")
_BLACKLIST_DEFAULT = ()             # 房间端可从 persona/config 注入


def is_question(text: str) -> bool:
    return bool(_QUESTION_RE.search(text or ""))


@dataclass
class _Scored:
    d: Danmaku
    score: float


# ---------------------------------------------------------------- 挑选器
class DanmakuPicker:
    """有状态挑选器：持队列、记上次回复/用户翻牌时刻。打分本身是无状态纯函数。"""

    def __init__(self, policy: PickPolicy | None = None,
                 blacklist: tuple[str, ...] = _BLACKLIST_DEFAULT) -> None:
        self.policy = policy or PickPolicy()
        self._blacklist = tuple(b.lower() for b in blacklist if b)
        self._pending: list[Danmaku] = []
        self._last_reply_ms = 0
        self._last_pick_by_user: dict[str, int] = {}

    # ------------------------------------------------------------ 入队
    def submit(self, d: Danmaku) -> bool:
        """收一条弹幕。返回是否入队（被拒：黑名单/空/超长/纯标点）。"""
        text = d.text
        if not text or len(text) > self.policy.max_chars:
            return False
        if not re.search(r"[一-鿿a-zA-Z0-9]", text):   # 纯表情/标点
            return False
        low = text.lower()
        if any(b in low for b in self._blacklist):
            return False
        self._pending.append(d)
        if len(self._pending) > self.policy.max_pending:
            now = d.ts_ms
            self._pending.sort(key=lambda x: self._score(x, 1.0, now), reverse=True)
            del self._pending[self.policy.max_pending:]
        return True

    # ------------------------------------------------------------ 挑选
    def pick(self, weights: dict[str, float], now_ms: int | None = None) -> Danmaku | None:
        """到了回复间隔就从队列挑一条；没到 / 没值得回的返回 None。

        ``weights``：user_id → 身份权重（FanProfile.weight），缺省按 1.0。
        选中后会：出队、记录翻牌时刻（节流+冷却的输入）。
        """
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        if now - self._last_reply_ms < self.policy.reply_interval_ms:
            return None

        best: _Scored | None = None
        for d in self._pending:
            if self._on_cooldown(d.user_id, now):
                continue
            s = self._score(d, weights.get(d.user_id, 1.0), now)
            if best is None or s > best.score:
                best = _Scored(d, s)

        if best is None or best.score < self.policy.min_score:
            return None
        self._pending.remove(best.d)
        self._last_reply_ms = now
        self._last_pick_by_user[best.d.user_id] = now
        return best.d

    def pending_count(self) -> int:
        return len(self._pending)

    # ------------------------------------------------------------ 内部
    def _on_cooldown(self, user_id: str, now: int) -> bool:
        last = self._last_pick_by_user.get(user_id, 0)
        return now - last < self.policy.user_cooldown_ms

    def _score(self, d: Danmaku, weight: float, now: int) -> float:
        """纯打分：身份 × 提问 × 长度 × 新鲜度。"""
        p = self.policy
        s = max(weight, 0.1)
        if is_question(d.text):
            s *= p.question_bonus
        n = len(d.text)
        if n <= p.short_max_chars:
            s *= p.short_penalty
        elif n >= p.long_min_chars:
            s *= p.long_bonus
        age = max(0, now - d.ts_ms)
        s *= math.pow(0.5, age / p.half_life_ms)
        return s


def make_picker(policy: PickPolicy | None = None,
                blacklist: tuple[str, ...] = ()) -> DanmakuPicker:
    return DanmakuPicker(policy, blacklist)
