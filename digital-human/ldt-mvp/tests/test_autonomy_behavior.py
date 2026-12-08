"""自主行为的两个真实缺陷：复读与深夜搭话。

这两个问题不是靠读代码发现的，是 2026-11-21 用 24 小时**时间快进模拟**
（`scripts/simulate_autonomy.py`）跑出来的：

修之前
------
    [11-21 13:10] （把笛子轻轻转了半圈，看着它）今天风挺舒服的……你那边呢？
    [11-21 17:30] （把笛子轻轻转了半圈，看着它）今天风挺舒服的……你那边呢？
    [11-21 21:50] （把笛子轻轻转了半圈）今天风挺舒服的……你那边呢？
    [11-22 02:10] （把笛子轻轻转了半圈）今天风挺舒服的……你那边呢？

5 条里 4 条几乎逐字相同（difflib 相似度 1.0 / 0.93 / 0.93），共 10 对重复；
而且 02:10、06:40 在**凌晨**主动搭话。频控本身是健康的（间隔 ≥30min、
每小时 ≤3、一天 5 次），所以这不是"话痨"，是"复读 + 不看时间"。

修完
----
  1. `InnerState.recent_proactive` 记住最近 3 条，注入 prompt 明说"别重复"；
  2. `QUIET_HOURS = (0, 7)` 夜间不主动开口（用户来找它照样回）。

同一段模拟重跑：重复 0 对、时段变成 07/13/17/21 时、`quiet_hours` 拦下 42 拍。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs import autonomy as au  # noqa: E402
from libs.memory import MemoryStore  # noqa: E402

# 本地 12:13（白天），用于验证"白天该能开口"
NOON_MS = 1_700_021_600_000
NIGHT_MS = 1_700_000_000_000        # 本地 06:13，落在夜间静默里


class _Persona:
    def build_system_prompt(self, mode: str = "private") -> str:
        return "你是测试人格。"


@pytest.fixture()
def mem():
    return MemoryStore(":memory:")


def _hot_state() -> au.InnerState:
    return au.InnerState(energy=0.8, mood=0.6, social=0.95, last_drift_ts=NOON_MS)


class TestQuietHours:
    def test_night_blocks_even_with_full_social(self):
        ok, why = au.should_speak(_hot_state(), NIGHT_MS)
        assert not ok and why == "quiet_hours"

    def test_noon_allows(self):
        st = _hot_state()
        st.last_drift_ts = NOON_MS
        ok, why = au.should_speak(st, NOON_MS)
        assert ok and why == "ok"

    def test_can_be_disabled(self):
        ok, why = au.should_speak(_hot_state(), NIGHT_MS, quiet_hours=(0, 0))
        assert ok, why

    def test_custom_window_wraps_midnight(self):
        """lo > hi 表示跨零点（如 23→6）：凌晨 2 点该拦、中午不该拦。"""
        night2 = 1_699_984_820_000          # 本地 02:00
        st = _hot_state()
        ok, why = au.should_speak(st, night2, quiet_hours=(23, 6))
        assert not ok and why == "quiet_hours"
        ok, why = au.should_speak(st, NOON_MS, quiet_hours=(23, 6))
        assert ok, why

    def test_kill_switch_still_wins(self):
        """急停优先级高于夜间静默——原因要如实报 kill_switch。"""
        ok, why = au.should_speak(_hot_state(), NIGHT_MS, kill_tripped=True)
        assert not ok and why == "kill_switch"


class TestAntiRepetition:
    def test_prompt_lists_recent_lines_and_forbids_repeat(self):
        st = _hot_state()
        st.recent_proactive = ["今天风挺舒服的", "你吃过饭了吗"]
        sys_p, _ = au.build_proactive_prompt(_Persona(), st)
        assert "今天风挺舒服的" in sys_p
        assert "你吃过饭了吗" in sys_p
        assert "不要重复" in sys_p

    def test_prompt_clean_when_no_history(self):
        sys_p, _ = au.build_proactive_prompt(_Persona(), _hot_state())
        assert "不要重复" not in sys_p

    def test_only_last_three_are_injected(self):
        # 用带标记的假句子：中文单字（"一"）会撞上 prompt 里"一句话"之类的字眼
        st = _hot_state()
        st.recent_proactive = ["<<A>>", "<<B>>", "<<C>>", "<<D>>"]
        sys_p, _ = au.build_proactive_prompt(_Persona(), st)
        assert "<<B>>" in sys_p and "<<C>>" in sys_p and "<<D>>" in sys_p
        assert "<<A>>" not in sys_p

    def test_tick_records_and_caps_history(self, mem, tmp_path):
        pid = "noah"
        for i in range(4):
            # 只重置社交欲（绕过 social_low），**不能整体覆盖状态**——
            # 那会把上一拍刚记下的 recent_proactive 一起冲掉（本测试第一版就栽在这）。
            st = au.load_state(pid, tmp_path)
            st.social = 0.95
            st.last_drift_ts = NOON_MS + i * au.MIN_INTERVAL_S * 1000
            au.save_state(pid, st, tmp_path)
            r = au.tick(pid, memory_store=mem, complete_fn=lambda m, i=i: f"第{i}句",
                        persona=_Persona(), team_of_fn=lambda p: "t",
                        state_root=tmp_path, now=NOON_MS + i * au.MIN_INTERVAL_S * 1000,
                        quiet_hours=(0, 0))
            assert r.proactive == f"第{i}句", r.proactive_reason
        saved = au.load_state(pid, tmp_path)
        assert saved.recent_proactive == ["第1句", "第2句", "第3句"]

    def test_old_state_file_has_empty_history(self):
        """旧档案没有 recent_proactive 字段，必须能正常读（无迁移脚本）。"""
        st = au.InnerState.from_dict({"energy": 0.5, "social": 0.8})
        assert st.recent_proactive == []

    def test_history_survives_roundtrip(self):
        st = _hot_state()
        st.recent_proactive = ["甲", "乙"]
        again = au.InnerState.from_dict(st.to_dict())
        assert again.recent_proactive == ["甲", "乙"]
