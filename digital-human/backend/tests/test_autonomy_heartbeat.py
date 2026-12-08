# -*- coding: utf-8 -*-
"""自主心跳测试（路线 B 阶段 5）：后台线程定时调 tick，让循环真正自己跑。

设计来源 libs/autonomy.Heartbeat + ../docs/research/persona-tri-backup-design.md 心跳段。
安全语义逐条钉死：
  幂等启停     start 两次第二次 False；stop 未启动也 True；
  首拍延迟     启动后先等一个间隔再动（服务刚起先热身，不立刻行动）；
  间隔抖动     ±jitter_ratio 落界内且真实抖动；ratio=0 严格等间隔；
  异常不崩     tick_fn 抛错只记 last_error，线程活着下一拍继续；
  回调容错     on_beat/on_error 自己抛错也不能带崩心跳线程；
  响应及时     stop 用 Event.wait 实现——长间隔下也能立刻退出（不忙等）。
全部真实线程 + 极短间隔（20~50ms）+ Event 同步——快且不 flaky，零外部依赖。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs import autonomy as au  # noqa: E402
from libs.config import AutonomyConfig, load_config  # noqa: E402


def _wait_until(pred, timeout: float = 5.0, step: float = 0.01) -> bool:
    """轮询等待条件成立（测试与后台线程同步用，不忙等死循环）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(step)
    return False


# ================================================================ 参数校验
class TestHeartbeatInit:
    def test_interval_must_be_positive(self):
        for bad in (0, -1, -0.5):
            with pytest.raises(au.AutonomyError):
                au.Heartbeat(lambda: 1, interval_s=bad)

    def test_jitter_ratio_bounds(self):
        for bad in (-0.1, 1.0, 1.5):
            with pytest.raises(au.AutonomyError):
                au.Heartbeat(lambda: 1, interval_s=1.0, jitter_ratio=bad)
        au.Heartbeat(lambda: 1, interval_s=1.0, jitter_ratio=0.99)  # 合法边界


# ================================================================ 生命周期
class TestHeartbeatLifecycle:
    def test_start_idempotent(self):
        hb = au.Heartbeat(lambda: 1, interval_s=60.0)
        assert hb.running is False
        assert hb.start() is True
        assert hb.running is True
        assert hb.start() is False          # 已在跑：幂等 False
        hb.stop(2.0)

    def test_stop_when_never_started(self):
        hb = au.Heartbeat(lambda: 1, interval_s=60.0)
        assert hb.stop(1.0) is True         # 未启动也安全

    def test_stop_responds_immediately_on_long_interval(self):
        """核心设计点：Event.wait 而非 sleep——60s 间隔下 stop 也立刻返回。"""
        hb = au.Heartbeat(lambda: 1, interval_s=60.0)
        hb.start()
        t0 = time.time()
        assert hb.stop(2.0) is True
        assert time.time() - t0 < 1.0
        assert hb.running is False

    def test_context_manager(self):
        with au.Heartbeat(lambda: 1, interval_s=60.0) as hb:
            assert hb.running is True
        assert hb.running is False


# ================================================================ 节拍行为
class TestHeartbeatBeats:
    def test_ticks_periodically_and_on_beat_receives_results(self):
        seen: list = []
        hb = au.Heartbeat(lambda: {"r": 1}, interval_s=0.02,
                          on_beat=seen.append)
        hb.start()
        try:
            assert _wait_until(lambda: hb.beat_count >= 3)
            assert len(seen) >= 3
            assert seen[0] == {"r": 1}
            assert hb.last_beat_ts > 0
        finally:
            hb.stop(2.0)

    def test_first_beat_after_interval_not_immediate(self):
        """首拍先等一个间隔：服务刚起时先热身，不立刻行动。"""
        hb = au.Heartbeat(lambda: 1, interval_s=0.3)
        hb.start()
        try:
            assert hb.beat_count == 0       # 刚启动还没到第一拍
            assert _wait_until(lambda: hb.beat_count >= 1, timeout=3.0)
        finally:
            hb.stop(2.0)

    def test_jitter_within_bounds_and_real(self):
        hb = au.Heartbeat(lambda: 1, interval_s=10.0, jitter_ratio=0.2)
        waits = [hb._next_wait_s() for _ in range(200)]
        assert all(8.0 <= w <= 12.0 for w in waits)   # ±20% 界内
        assert min(waits) < 10.0 < max(waits)         # 抖动真实发生

    def test_jitter_zero_is_exact_interval(self):
        hb = au.Heartbeat(lambda: 1, interval_s=5.0, jitter_ratio=0.0)
        assert all(hb._next_wait_s() == 5.0 for _ in range(10))


# ================================================================ 容错
class TestHeartbeatFaultTolerance:
    def test_tick_exception_recorded_thread_survives(self):
        """tick_fn 抛错：记 last_error、线程不死、下一拍继续。"""
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RuntimeError("boom")
            return "ok"
        errs: list = []
        hb = au.Heartbeat(flaky, interval_s=0.02, on_error=errs.append)
        hb.start()
        try:
            # 前两拍失败不计 beat_count；第三拍成功 → count≥1
            assert _wait_until(lambda: hb.beat_count >= 1)
            assert "boom" in hb.last_error
            assert len(errs) >= 2                  # on_error 收到异常对象
            assert all(isinstance(e, RuntimeError) for e in errs)
        finally:
            hb.stop(2.0)

    def test_on_beat_exception_not_fatal(self):
        """on_beat 回调自己抛错也不能带崩线程（记 last_error，继续拍）。"""
        n = {"i": 0}

        def flaky_cb(_out):
            n["i"] += 1
            if n["i"] == 1:
                raise RuntimeError("cb down")
        hb = au.Heartbeat(lambda: 1, interval_s=0.02, on_beat=flaky_cb)
        hb.start()
        try:
            assert _wait_until(lambda: hb.beat_count >= 2)
            assert "回调失败" in hb.last_error
            assert hb.beat_count >= 2              # 线程活着，后续拍继续
        finally:
            hb.stop(2.0)

    def test_on_error_exception_not_fatal(self):
        """on_error 上报回调抛错也不能带崩线程。"""

        def bad_err(_e):
            raise RuntimeError("report down")
        hb = au.Heartbeat(lambda: 1, interval_s=0.02, on_error=bad_err)
        hb.start()
        try:
            assert _wait_until(lambda: hb.beat_count >= 2)
            assert hb.running is True
        finally:
            hb.stop(2.0)


# ================================================================ 快照
class TestHeartbeatSnapshot:
    def test_snapshot_fields(self):
        hb = au.Heartbeat(lambda: 1, interval_s=0.05, jitter_ratio=0.1)
        snap = hb.snapshot()
        assert snap == {"running": False, "interval_s": 0.05,
                        "jitter_ratio": 0.1, "beat_count": 0,
                        "last_beat_ts": 0, "last_error": ""}
        hb.start()
        try:
            assert _wait_until(lambda: hb.beat_count >= 1)
            snap = hb.snapshot()
            assert snap["running"] is True
            assert snap["beat_count"] >= 1
            assert snap["last_beat_ts"] > 0
            assert snap["last_error"] == ""
        finally:
            hb.stop(2.0)


# ================================================================ 配置段
class TestAutonomyConfig:
    def test_defaults_safe_offline(self):
        """enabled 默认 false——心跳是行为改变级开关，必须显式开。"""
        cfg = AutonomyConfig()
        assert cfg.enabled is False
        assert cfg.interval_s == 60.0
        assert cfg.speak is True

    def test_validation(self):
        for bad in ({"interval_s": 0}, {"interval_s": -1},
                    {"jitter_ratio": 1.0}, {"jitter_ratio": -0.1}):
            with pytest.raises(ValueError):
                AutonomyConfig(**bad)

    def test_yaml_section_loads(self):
        """default.yaml 的 autonomy 段能被 load_config 读到（字段名对齐）。"""
        cfg = load_config(ROOT / "configs" / "default.yaml")
        assert cfg.autonomy.enabled is False
        assert cfg.autonomy.interval_s == 60.0
        assert cfg.autonomy.jitter_ratio == 0.2
