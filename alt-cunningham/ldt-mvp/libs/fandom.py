"""观众粉丝体系：B站大航海式用户等级 + 亲密度，供直播式聊天室加权挑选弹幕。

设计来源：用户在"鲸鱼娘多人聊天"讨论里拍板——"根据用户属性排优先级，已关注、
有粉丝牌、舰长、提督、总督，参考b站"。本模块只负责**画像存储与权重计算**，
挑弹幕的节流策略在 services/api 侧的挑选器里（纯函数，不依赖网络）。

等级语义（对齐B站）
-------------------
* **关注 followed**：路人 → 已关注，最基础的一层；
* **粉丝牌 medal_level 1~30**：靠互动累积亲密度升级（B站粉丝勋章）；
* **大航海 guard**：0 无 / 3 舰长 / 2 提督 / 1 总督（数值照抄B站 guard_level，
  注意**越小越高贵**，权重映射时已处理，调用方不用关心方向）。

权重只给**建议值**，挑选器还会乘提问加成、freshness、冷却惩罚——所以这里
返回的是"这个用户开口的基础优先级"，不决定最终选中。

持久化与隐私
------------
* SQLite 单表 ``fan_profile``，与 memory.db 同目录不同文件（fandom.db）——
  粉丝画像属于"系统配置"而非"记忆"，不进三层记忆、不受遗忘衰减；
* 不存弹幕原文，只存计数与最近互动时间；昵称可改，user_id 由房间端颁发；
* 无任何网络/LLM 依赖，纯 sqlite3 + 标准库，测试用 ":memory:" 即可。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "memory" / "fandom.db"

# 大航海等级（B站 guard_level 语义：数值越小越高贵）
GUARD_NONE = 0
GUARD_ZONGDU = 1    # 总督
GUARD_TIDU = 2      # 提督
GUARD_JIANZHANG = 3  # 舰长

GUARD_NAMES = {GUARD_NONE: "", GUARD_ZONGDU: "总督", GUARD_TIDU: "提督", GUARD_JIANZHANG: "舰长"}
MEDAL_MAX = 30          # 粉丝牌上限（B站当前 30 级）
MEDAL_PER_LEVEL = 100   # 每 100 亲密度升 1 级粉丝牌（简化；B站是非线性的，够用即可）

# 基础优先级权重：大航海 >> 粉丝牌 >> 关注 >> 路人
# 取 1.0 为路人基准，保证挑选器里"带问号的活跃路人"仍有机会压过"潜水的低等级粉丝"
_BASE_FOLLOW = 2.0
_BASE_GUARD = {GUARD_NONE: 0.0, GUARD_JIANZHANG: 30.0, GUARD_TIDU: 60.0, GUARD_ZONGDU: 100.0}

# 亲密度增量（B站每日有上限，这里做单日软上限防刷）
GAIN_DANMAKU = 2        # 每条弹幕
GAIN_PICKED = 10        # 弹幕被主播选中回复
GAIN_GIFT = 1           # 礼物每单位（虚拟，留给未来接入）
GAIN_CHECKIN = 5        # 每日首次进房打卡（D 功能）
DAILY_GAIN_CAP = 200    # 每日亲密度上限

_SCHEMA = """
CREATE TABLE IF NOT EXISTS fan_profile (
    user_id        TEXT PRIMARY KEY,
    nickname       TEXT NOT NULL,
    followed       INTEGER DEFAULT 0,
    medal_level    INTEGER DEFAULT 0,
    guard          INTEGER DEFAULT 0,
    intimacy       INTEGER DEFAULT 0,
    intimacy_day   TEXT    DEFAULT '',       -- 当日亲密度计数的日期键（YYYY-MM-DD）
    intimacy_today INTEGER DEFAULT 0,        -- 当日已获得的亲密度
    danmaku_count  INTEGER DEFAULT 0,
    picked_count   INTEGER DEFAULT 0,
    first_seen     INTEGER NOT NULL,
    last_seen      INTEGER NOT NULL,
    last_checkin   TEXT    DEFAULT ''        -- 每日打卡（D）：当日日期键 YYYY-MM-DD，''=今日未打卡
);
"""


@dataclass(frozen=True)
class FanProfile:
    """一个观众的画像快照。``weight`` 是弹幕被选中回复的基础优先级。"""

    user_id: str
    nickname: str
    followed: bool
    medal_level: int
    guard: int
    intimacy: int
    danmaku_count: int
    picked_count: int
    first_seen: int   # 毫秒
    last_seen: int    # 毫秒
    last_checkin: str = ""   # 每日打卡（D）：当日日期键，''=今日未打卡

    @property
    def guard_name(self) -> str:
        return GUARD_NAMES.get(self.guard, "")

    @property
    def title(self) -> str:
        """对外展示头衔：总督 > 提督 > 舰长 > 粉丝牌N级 > 已关注 > 路人。"""
        if self.guard_name:
            return self.guard_name
        if self.medal_level > 0:
            return f"粉丝牌{self.medal_level}级"
        if self.followed:
            return "已关注"
        return "路人"

    @property
    def weight(self) -> float:
        """基础优先级权重（≥1.0）。只反映身份，不含提问加成/新鲜度。"""
        w = 1.0
        if self.followed:
            w += _BASE_FOLLOW
        # 粉丝牌：线性略凸，30 级约 +24（仍低于舰长起步的 +30）
        if self.medal_level > 0:
            w += min(self.medal_level, MEDAL_MAX) * 0.8
        w += _BASE_GUARD.get(self.guard, 0.0)
        return w


class FandomStore:
    """粉丝画像的 SQLite 存储。线程安全（单连接 + 锁，量级远低于 memory.db）。"""

    def __init__(self, db_path: str | Path = DEFAULT_DB) -> None:
        self._path = str(db_path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        with self._conn:
            self._conn.executescript(_SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """老库补列：last_checkin（D 打卡）。CREATE TABLE IF NOT EXISTS 不会给
        已存在的表加列，所以对老库单独 ALTER（幂等）。"""
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(fan_profile)")}
        if "last_checkin" not in cols:
            self._conn.execute(
                "ALTER TABLE fan_profile ADD COLUMN last_checkin TEXT DEFAULT ''")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------------------------------------------------------------- 读写
    def ensure_user(self, user_id: str, nickname: str = "") -> FanProfile:
        """拿到用户画像；不存在则以"路人"建档。昵称非空时顺带刷新。"""
        now = int(time.time() * 1000)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM fan_profile WHERE user_id=?", (user_id,)
            ).fetchone()
            if row is None:
                nick = nickname.strip() or f"观众{user_id[:6]}"
                self._conn.execute(
                    "INSERT INTO fan_profile(user_id,nickname,first_seen,last_seen)"
                    " VALUES(?,?,?,?)",
                    (user_id, nick, now, now),
                )
            else:
                if nickname.strip() and nickname.strip() != row[1]:
                    self._conn.execute(
                        "UPDATE fan_profile SET nickname=?, last_seen=? WHERE user_id=?",
                        (nickname.strip(), now, user_id),
                    )
                else:
                    self._conn.execute(
                        "UPDATE fan_profile SET last_seen=? WHERE user_id=?",
                        (now, user_id),
                    )
        return self.get(user_id)

    def get(self, user_id: str) -> FanProfile:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM fan_profile WHERE user_id=?", (user_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"未知用户: {user_id}")
        return self._row_to_profile(row)

    def set_status(self, user_id: str, *, followed: bool | None = None,
                   medal_level: int | None = None, guard: int | None = None) -> FanProfile:
        """管理员/接入侧设置身份字段（关注、粉丝牌等级、大航海）。只改给的字段。"""
        self.ensure_user(user_id)
        sets, params = [], []
        if followed is not None:
            sets.append("followed=?")
            params.append(1 if followed else 0)
        if medal_level is not None:
            sets.append("medal_level=?")
            params.append(max(0, min(int(medal_level), MEDAL_MAX)))
        if guard is not None:
            sets.append("guard=?")
            params.append(int(guard) if int(guard) in _BASE_GUARD else GUARD_NONE)
        if sets:
            params.append(user_id)
            with self._lock, self._conn:
                self._conn.execute(
                    f"UPDATE fan_profile SET {','.join(sets)} WHERE user_id=?", params
                )
        return self.get(user_id)

    # ---------------------------------------------------------------- 亲密度
    def add_intimacy(self, user_id: str, points: int, *, kind: str = "danmaku") -> FanProfile:
        """加亲密度（带单日上限），并按阈值自动升粉丝牌等级。同时记互动计数。"""
        self.ensure_user(user_id)
        day = time.strftime("%Y-%m-%d")
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT intimacy, intimacy_day, intimacy_today FROM fan_profile WHERE user_id=?",
                (user_id,),
            ).fetchone()
            intimacy, day_key, today = row
            if day_key != day:      # 跨天清零当日计数
                day_key, today = day, 0
            grant = max(0, min(points, DAILY_GAIN_CAP - today))   # 当日已达上限则不再给
            intimacy += grant
            today += grant
            medal = min(intimacy // MEDAL_PER_LEVEL, MEDAL_MAX)
            count_col = "picked_count" if kind == "picked" else "danmaku_count"
            self._conn.execute(
                f"UPDATE fan_profile SET intimacy=?, intimacy_day=?, intimacy_today=?,"
                f" medal_level=MAX(medal_level,?), {count_col}={count_col}+1 WHERE user_id=?",
                (intimacy, day_key, today, medal, user_id),
            )
        return self.get(user_id)

    # ---------------------------------------------------------------- 每日打卡（D）
    def checkin(self, user_id: str, *, day: str | None = None) -> tuple[bool, int]:
        """每日首次打卡：今日还没打过 → 加 GAIN_CHECKIN 亲密度并记当日日期键。

        返回 (是否本次真的打了卡, 实际给的亲密度)。今天打过就不再给（幂等）。
        亲密度仍受 DAILY_GAIN_CAP 单日软上限约束（打卡不能绕过防刷）。
        """
        self.ensure_user(user_id)
        day = day or time.strftime("%Y-%m-%d")
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT last_checkin, intimacy, intimacy_day, intimacy_today"
                " FROM fan_profile WHERE user_id=?", (user_id,),
            ).fetchone()
            last_ck, intimacy, day_key, today = row
            if last_ck == day:
                return False, 0                       # 今天已打过
            if day_key != day:                        # 跨天清零当日计数
                day_key, today = day, 0
            grant = max(0, min(GAIN_CHECKIN, DAILY_GAIN_CAP - today))
            intimacy += grant
            today += grant
            medal = min(intimacy // MEDAL_PER_LEVEL, MEDAL_MAX)
            self._conn.execute(
                "UPDATE fan_profile SET last_checkin=?, intimacy=?, intimacy_day=?,"
                " intimacy_today=?, medal_level=MAX(medal_level,?) WHERE user_id=?",
                (day, intimacy, day_key, today, medal, user_id),
            )
        return True, grant

    # ---------------------------------------------------------------- 查询
    def top_fans(self, limit: int = 20) -> list[FanProfile]:
        """亲密榜（房管/主播查看用）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM fan_profile ORDER BY intimacy DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_profile(r) for r in rows]

    @staticmethod
    def _row_to_profile(row) -> FanProfile:
        # last_checkin 是后加的列（下标 12），老库 SELECT * 可能没有 → 兜底 ''
        return FanProfile(
            user_id=row[0], nickname=row[1], followed=bool(row[2]),
            medal_level=row[3], guard=row[4], intimacy=row[5],
            danmaku_count=row[8], picked_count=row[9],
            first_seen=row[10], last_seen=row[11],
            last_checkin=(row[12] if len(row) > 12 else ""),
        )


def make_store(db_path: str | Path = DEFAULT_DB) -> FandomStore:
    return FandomStore(db_path)
