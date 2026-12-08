# -*- coding: utf-8 -*-
"""自主循环测试（三备份容灾 · 批 5）：内在状态 / 自主反思 / 主动消息。

设计来源 ../docs/research/persona-tri-backup-design.md §8 批 5（路线 B 阶段 2~4）。
安全语义逐条钉死：
  漂移确定性     同（状态, 经过时间）→ 同结果，可回放可单测；
  交互满足       聊天 social 回落、静默线性积累；
  频控三重       急停 > 冷却 > 配额 > 社交欲，逐门验证；
  红线拦截       主动消息被 gate_fn 拦下就不播报、不写记忆；
  急停           allowed_fn=False 时反思与主动消息全停（心理账本照常漂移）；
  素材隔离       episodes_since(persona_id) 三路视图（本人∪团队∪全局），
                 tomorrow 档永不进反思窗口（低档不读高档）；
  事实归属       reflect_once(persona_id) 产出的 SPO 落该人格名下。
全部 :memory: 库 + 注入时钟 + tmp_path 状态根——零外部依赖、不碰真实数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json  # noqa: E402

import pytest  # noqa: E402

from libs import autonomy as au  # noqa: E402
from libs.memory import MemoryStore  # noqa: E402
from libs.reflect import Fact, ReflectionResult, reflect_once  # noqa: E402

NOW_MS = 1_700_000_000_000
HOUR = 3_600_000
MIN = 60_000


# ---------------------------------------------------------------- 夜间静默旁路
# NOW_MS 换算成本地时间是 06:13，正好落在 QUIET_HOURS=(0,7) 里。若不旁路，
# 所有闸门断言都会先撞上 quiet_hours，看不出 cooldown/quota/social 的真实行为。
# 夜间静默本身由 TestQuietHours 专门覆盖，这里只负责"把它关掉"。
_NO_QUIET = (0, 0)


def should_speak(st, now, *, kill_tripped=False, quiet_hours=None):
    return au.should_speak(
        st, now, kill_tripped=kill_tripped,
        quiet_hours=_NO_QUIET if quiet_hours is None else quiet_hours)


def tick(pid, **kw):
    kw.setdefault("quiet_hours", _NO_QUIET)
    return au.tick(pid, **kw)

PERSONA_YAML = """\
identity:
  name: 试金石
  self_description: 一个用于测试的自主人格。
  origin: 测试
voice:
  base_tone: 平和
  forbidden_phrases:
    - 客服腔
values:
  - 诚实
boundaries:
  never_claim_human: true
  refuse_when_asked_if_ai: 我是AI助手，不是真人。
memory_policy:
  remember: []
  never_remember:
    - 他人隐私
profiles:
  private:
    openness: 0.5
    self_disclosure: medium
    may_ask_personal: false
  public:
    openness: 0.3
    self_disclosure: low
    may_ask_personal: false
    must_disclose_ai: true
"""


@pytest.fixture
def persona(tmp_path):
    from libs.persona import load_persona
    p = tmp_path / "persona.yaml"
    p.write_text(PERSONA_YAML, encoding="utf-8")
    return load_persona(p)


@pytest.fixture
def mem():
    return MemoryStore(":memory:")


def high_social_state(ts: int = NOW_MS, social: float = 0.9) -> au.InnerState:
    """预置高社交欲状态（模拟静默已久，驱动主动消息路径）。"""
    return au.InnerState(last_drift_ts=ts, social=social)


def seed_pid(m: MemoryStore, pid: str = "noah", team: str = "t",
             n: int = 2, env: str = "today") -> None:
    for i in range(n):
        m.write_episode(session_id=f"s-{pid}-{i}", user_text=f"第{i}件事",
                        reply_text=f"答{i}", persona_id=pid, team_id=team,
                        env=env, ts=NOW_MS - i * MIN)


# ================================================================ 内在状态
class TestDrift:
    def test_deterministic_same_input_same_output(self):
        a = au.drift(au.InnerState(last_drift_ts=NOW_MS - HOUR), NOW_MS,
                     hour_of_day=14.0)
        b = au.drift(au.InnerState(last_drift_ts=NOW_MS - HOUR), NOW_MS,
                     hour_of_day=14.0)
        assert a == b

    def test_silence_accumulates_social_linearly(self):
        st = au.drift(au.InnerState(last_drift_ts=NOW_MS - 3 * HOUR, social=0.3),
                      NOW_MS, hour_of_day=14.0)
        assert st.social == pytest.approx(0.3 + au.SOCIAL_GAIN_PER_HOUR * 3)
        # mood 向基线回归、energy 向日节律目标收敛（方向断言）
        assert st.mood >= 0.3

    def test_first_call_only_stamps(self):
        st = au.drift(au.InnerState(last_drift_ts=0, social=0.3), NOW_MS)
        assert st.last_drift_ts == NOW_MS and st.social == 0.3

    def test_zero_elapsed_no_change(self):
        st = au.InnerState(last_drift_ts=NOW_MS, social=0.3, mood=0.4, energy=0.5)
        out = au.drift(st, NOW_MS, hour_of_day=14.0)
        assert out.social == 0.3 and out.mood == 0.4 and out.energy == 0.5

    def test_energy_follows_circadian(self):
        # 白天（14h）目标高于夜间（2h）
        day = au.drift(au.InnerState(last_drift_ts=NOW_MS - 12 * HOUR, energy=0.2),
                       NOW_MS, hour_of_day=14.0)
        night = au.drift(au.InnerState(last_drift_ts=NOW_MS - 12 * HOUR, energy=0.2),
                         NOW_MS, hour_of_day=2.0)
        assert day.energy > night.energy


class TestInteraction:
    def test_chat_satisfies_social(self):
        st = au.apply_interaction(au.InnerState(social=0.9), kind="chat",
                                  now=NOW_MS)
        assert st.social < 0.9 - 0.3 and st.last_interaction_ts == NOW_MS

    def test_positive_negative_shift_mood(self):
        up = au.apply_interaction(au.InnerState(mood=0.5), kind="positive")
        down = au.apply_interaction(au.InnerState(mood=0.5), kind="negative")
        assert up.mood > 0.5 and down.mood < 0.5

    def test_clamped(self):
        st = au.apply_interaction(au.InnerState(social=0.1, mood=0.99), kind="chat")
        assert 0.0 <= st.social <= 1.0 and 0.0 <= st.mood <= 1.0


class TestStatePersistence:
    def test_roundtrip(self, tmp_path):
        au.save_state("stone", high_social_state(), tmp_path)
        st = au.load_state("stone", tmp_path)
        assert st.social == pytest.approx(0.9)
        assert st.last_drift_ts == NOW_MS

    def test_missing_returns_default(self, tmp_path):
        st = au.load_state("ghost", tmp_path)
        assert st.social == 0.3 and st.last_drift_ts == 0

    def test_corrupt_returns_default(self, tmp_path):
        d = tmp_path / "stone.json"
        d.write_text("{not json", encoding="utf-8")
        assert au.load_state("stone", tmp_path).social == 0.3

    def test_invalid_pid_rejected(self, tmp_path):
        with pytest.raises(au.AutonomyError):
            au.load_state("../evil", tmp_path)

    def test_windows_extended_prefix_not_treated_as_escape(self, tmp_path):
        """``\\\\?\\`` 前缀是同一个位置，不是越界。

        踩过：``pytest --basetemp=outputs/_cache/xxx`` 下 base 不带前缀、文件带
        前缀，``base in p.parents`` 恒 False → 误报"状态路径越界"，后台心跳把
        这个错误记进 last_error 后静默失效（进程活着、拍数不涨）。
        """
        original = tmp_path.resolve()
        prefixed = Path("\\\\?\\" + str(original))
        assert au._norm_path(prefixed) == original
        assert au._norm_path(Path("\\\\?\\UNC\\srv\\sh\\x")) == Path("\\\\srv\\sh\\x")
        # 普通路径原样返回
        assert au._norm_path(tmp_path) == tmp_path

    def test_state_path_accepts_prefixed_root(self, tmp_path):
        prefixed = Path("\\\\?\\" + str(tmp_path.resolve()))
        p = au._state_path("stone", prefixed)
        assert p.name == "stone.json"

    def test_record_interaction_applies_chat_and_emotion(self, tmp_path):
        st = au.record_interaction("stone", "今天太累了烦死了", now=NOW_MS,
                                   root=tmp_path)
        assert st.last_interaction_ts == NOW_MS
        assert st.mood < au.MOOD_BASELINE          # negative 文本压心情
        # 落盘可读回
        assert au.load_state("stone", tmp_path).last_interaction_ts == NOW_MS


# ================================================================ 主动消息判定
class TestShouldSpeak:
    def test_all_gates_pass(self):
        ok, why = should_speak(high_social_state(), NOW_MS)
        assert ok and why == "ok"

    def test_kill_switch_first(self):
        ok, why = should_speak(high_social_state(), NOW_MS, kill_tripped=True)
        assert not ok and why == "kill_switch"

    def test_cooldown(self):
        st = au.InnerState(last_proactive_ts=NOW_MS - au.MIN_INTERVAL_S * 1000 + 5_000,
                           social=0.9, last_drift_ts=NOW_MS)
        ok, why = should_speak(st, NOW_MS)
        assert not ok and why == "cooldown"

    def test_quota(self):
        st = au.InnerState(social=0.9, last_drift_ts=NOW_MS)
        from datetime import datetime
        key = datetime.fromtimestamp(NOW_MS / 1000.0).strftime("%Y-%m-%dT%H")
        st.proactive_hour_counts[key] = au.MAX_PER_HOUR
        ok, why = should_speak(st, NOW_MS)
        assert not ok and why == "quota"

    def test_social_low(self):
        ok, why = should_speak(au.InnerState(social=0.5, last_drift_ts=NOW_MS),
                                  NOW_MS)
        assert not ok and why == "social_low"


# ================================================================ 主动消息生成
class TestMakeProactive:
    def test_generated_and_sanitized(self, persona, mem):
        sys_calls = []

        def complete_fn(messages):
            sys_calls.append(messages)
            return '"今天有点想你，你还好吗？"'      # 带引号壳，验证剥壳
        msg = au.make_proactive_message(persona, high_social_state(),
                                        complete_fn=complete_fn)
        assert msg == "今天有点想你，你还好吗？"
        # prompt 注入了内在状态与主动说话规矩
        assert "内在状态" in sys_calls[0][0]["content"]

    def test_memory_block_injected(self, persona, mem):
        seed_pid(mem)
        seen = {}

        def complete_fn(messages):
            seen["sys"] = messages[0]["content"]
            return "想你了"
        au.make_proactive_message(persona, high_social_state(),
                                  complete_fn=complete_fn,
                                  memory_store=mem, persona_id="noah",
                                  team_id="t")
        assert "最近你们聊过" in seen["sys"]

    def test_llm_failure_returns_none(self, persona):
        def boom(messages):
            raise RuntimeError("down")
        assert au.make_proactive_message(persona, high_social_state(),
                                         complete_fn=boom) is None

    def test_empty_reply_returns_none(self, persona):
        assert au.make_proactive_message(
            persona, high_social_state(),
            complete_fn=lambda m: "……") is None
        assert au.make_proactive_message(
            persona, high_social_state(),
            complete_fn=lambda m: "无") is None

    def test_long_reply_clipped_at_sentence(self, persona):
        raw = "这是一句特别长的话" * 30 + "。后面不应出现"
        msg = au.make_proactive_message(persona, high_social_state(),
                                        complete_fn=lambda m: raw)
        assert msg is not None and len(msg) <= au.PROACTIVE_MAX_CHARS
        assert "后面不应出现" not in msg


# ================================================================ 自主反思
class TestShouldReflect:
    def test_due_with_episodes(self, mem):
        seed_pid(mem, n=1)
        ok, why = au.should_reflect(au.InnerState(last_drift_ts=NOW_MS), mem,
                                    "noah", now=NOW_MS)
        assert ok and why == "ok"

    def test_no_episodes_no_reflect(self, mem):
        ok, why = au.should_reflect(au.InnerState(last_drift_ts=NOW_MS), mem,
                                    "nobody", now=NOW_MS)
        assert not ok and why == "no_episodes"

    def test_cooldown(self, mem):
        seed_pid(mem, n=1)
        st = au.InnerState(last_drift_ts=NOW_MS,
                           last_reflect_ts=NOW_MS - au.REFLECT_INTERVAL_S * 1000 + 5_000)
        ok, why = au.should_reflect(st, mem, "noah", now=NOW_MS)
        assert not ok and why == "cooldown"


class TestEpisodesSincePersonaFilter:
    def test_three_way_view(self, mem, monkeypatch):
        # team_of 走真实登记（PG/teams.json），测试无 PG → 解析为 _default。
        # 团队共享行写 _default + t；显式把解析注入为 t 验证团队路。
        # memory.episodes_since 内是函数级 import，patch 源头 libs.personas.team_of。
        import libs.personas as _ps
        monkeypatch.setattr(_ps, "team_of", lambda pid: "t")
        mem.write_episode(session_id="a", user_text="本人的", reply_text="x",
                          persona_id="noah", team_id="t", ts=NOW_MS - MIN)
        mem.write_episode(session_id="b", user_text="团队的", reply_text="x",
                          persona_id="_default", team_id="t", ts=NOW_MS - MIN)
        mem.write_episode(session_id="c", user_text="全局的", reply_text="x",
                          shareable=True, persona_id="other", team_id="z",
                          ts=NOW_MS - MIN)
        mem.write_episode(session_id="d", user_text="别人的私密", reply_text="x",
                          persona_id="mio", team_id="t", ts=NOW_MS - MIN)
        rows = mem.episodes_since(now=NOW_MS, hours=24, persona_id="noah")
        texts = [r["summary"] for r in rows]
        assert len(rows) == 3
        assert any("本人的" in s for s in texts)
        assert any("团队的" in s for s in texts)
        assert any("全局的" in s for s in texts)
        assert not any("别人的私密" in s for s in texts)

    def test_tomorrow_never_leaks(self, mem):
        mem.write_episode(session_id="a", user_text="今天的", reply_text="x",
                          persona_id="noah", team_id="t", ts=NOW_MS - MIN)
        mem.write_episode(session_id="b", user_text="明天沙箱的", reply_text="x",
                          persona_id="noah", team_id="t", env="tomorrow",
                          ts=NOW_MS - MIN)
        for pid in ("noah", None):
            rows = mem.episodes_since(now=NOW_MS, hours=24, persona_id=pid)
            assert not any("明天沙箱的" in r["summary"] for r in rows)

    def test_legacy_call_without_pid_unchanged(self, mem):
        seed_pid(mem, n=2)
        rows = mem.episodes_since(now=NOW_MS, hours=24)
        assert len(rows) == 2

    def test_pg_signature_parity(self):
        """PG 后端 episodes_since 与 SQLite 版形参一致（ast 源码解析，不依赖 psycopg2）。"""
        import ast
        root = ROOT
        def kwonly(path: str, func: str) -> set:
            tree = ast.parse((root / path).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name == func:
                    return {a.arg for a in node.args.kwonlyargs}
            return set()
        sq = kwonly("libs/memory.py", "episodes_since")
        pg = kwonly("libs/memory_pg.py", "episodes_since")
        assert sq == pg == {"hours", "limit", "persona_id"}


class TestAutonomousReflect:
    def test_runs_and_writes_attribution(self, mem, persona, tmp_path):
        seed_pid(mem, n=1)
        stub = _StubReasoner(ReflectionResult(
            new_facts=(Fact("用户", "喜欢", "测试"),),
            evidence=(1,)))
        out = au.run_autonomous_reflect(
            "noah", mem, persona=persona, now=NOW_MS, team_of_fn=lambda p: "t",
            report_root=tmp_path / "reports", reasoner=stub)
        assert out["episodes"] == 1
        assert out["facts_written"] == 1
        # 事实归到 noah 名下
        row = mem._db.execute(  # noqa: SLF001
            'SELECT persona_id, team_id FROM semantic WHERE predicate=?',
            ("喜欢",)).fetchone()
        assert row["persona_id"] == "noah" and row["team_id"] == "t"
        # 反思留痕事件也归 noah
        rows = mem.episodes_since(now=NOW_MS + 1, hours=24, persona_id="noah")
        assert any("自主反思" in r["summary"] for r in rows)

    def test_report_written_under_pid_dir(self, mem, persona, tmp_path):
        seed_pid(mem, n=1)
        out = au.run_autonomous_reflect(
            "noah", mem, persona=persona, now=NOW_MS, team_of_fn=lambda p: "t",
            report_root=tmp_path / "reports")
        assert out["report"]
        assert Path(out["report"]).is_file()

    def test_person_missing_raises(self, mem, tmp_path):
        with pytest.raises(au.AutonomyError):
            au.run_autonomous_reflect("ghost-pid", mem, now=NOW_MS,
                                      personas_root=tmp_path / "personas")


class _StubReasoner:
    name = "stub"

    def __init__(self, result: ReflectionResult) -> None:
        self._result = result

    def reflect(self, ctx):
        return self._result


# ================================================================ 自主节拍
class TestTick:
    def _run(self, mem, tmp_path, *, allowed=None, gate=None, complete=None,
             persona=None, social=0.9, now=NOW_MS, pid="noah",
             keep_proactive_ts: int | None = None):
        """预置状态并跑一拍。``keep_proactive_ts`` 保留冷却起点（模拟连续两拍
        不重置状态——测试覆盖状态文件时别把冷却记账抹掉）。"""
        st = high_social_state(NOW_MS, social)
        if keep_proactive_ts is not None:
            st.last_proactive_ts = keep_proactive_ts
        au.save_state(pid, st, tmp_path)
        return tick(pid, memory_store=mem,
                       complete_fn=complete or (lambda m: "今天有点想你"),
                       gate_fn=(lambda t: t) if gate is None else gate,
                       allowed_fn=(lambda a: True) if allowed is None else allowed,
                       persona=persona, team_of_fn=lambda p: "t",
                       personas_root=tmp_path / "personas",
                       state_root=tmp_path, report_root=tmp_path / "reports",
                       now=now)

    def _seed_persona_dir(self, tmp_path):
        d = tmp_path / "personas" / "noah"
        d.mkdir(parents=True, exist_ok=True)
        (d / "persona.yaml").write_text(PERSONA_YAML, encoding="utf-8")

    def test_full_proactive_flow(self, mem, tmp_path, persona):
        r = self._run(mem, tmp_path, persona=persona)
        assert r.proactive == "今天有点想你" and r.proactive_reason == "ok"
        st = au.load_state("noah", tmp_path)
        # 记账：冷却起点 / 配额 / 社交满足回落
        assert st.last_proactive_ts == NOW_MS
        assert sum(st.proactive_hour_counts.values()) == 1
        assert st.social < 0.9
        # 主动消息写记忆（persona 归属）
        rows = mem.episodes_since(now=NOW_MS + 1, hours=24, persona_id="noah")
        assert any("想你" in r["summary"] for r in rows)

    def test_blocked_by_redline(self, mem, tmp_path, persona):
        r = self._run(mem, tmp_path, gate=lambda t: None, persona=persona)
        assert r.proactive is None and r.proactive_reason == "blocked"
        assert any("红线" in n for n in r.notes)
        # 被拦不写记忆
        rows = mem.episodes_since(now=NOW_MS + 1, hours=24, persona_id="noah")
        assert not any("想你" in x["summary"] for x in rows)

    def test_kill_switch_stops_both(self, mem, tmp_path, persona):
        seed_pid(mem, n=1)
        r = self._run(mem, tmp_path, allowed=lambda a: False, persona=persona)
        assert r.reflected is False and r.reflect_note == "kill_switch"
        assert r.proactive is None

    def test_reflect_runs_when_due(self, mem, tmp_path, persona):
        seed_pid(mem, n=2)
        r = self._run(mem, tmp_path, persona=persona, social=0.3)
        assert r.reflected is True and "episodes=2" in r.reflect_note
        st = au.load_state("noah", tmp_path)
        assert st.last_reflect_ts == NOW_MS

    def test_no_llm_skips_proactive(self, mem, tmp_path, persona):
        # 预置高社交欲绕过 social_low 门，专验 no_llm 分支
        au.save_state("noah", high_social_state(NOW_MS, 0.9), tmp_path)
        r2 = tick("noah", memory_store=mem, complete_fn=None,
                     gate_fn=lambda t: t, allowed_fn=lambda a: True,
                     persona=persona, team_of_fn=lambda p: "t",
                     state_root=tmp_path, report_root=tmp_path / "reports",
                     now=NOW_MS)
        assert r2.proactive is None and r2.proactive_reason == "no_llm"

    def test_cooldown_after_success(self, mem, tmp_path, persona):
        self._run(mem, tmp_path, persona=persona)
        # 第二拍保留冷却记账（模拟真实连续 tick，不重置状态文件）：
        # 5min < 30min 冷却 → 必为 cooldown
        r = self._run(mem, tmp_path, persona=persona, now=NOW_MS + 5 * MIN,
                      keep_proactive_ts=NOW_MS)
        assert r.proactive is None and r.proactive_reason == "cooldown"

    def test_cooldown_gate_precedes_social(self, tmp_path):
        # 纯判定层验证冷却门：高社交欲 + 刚说过 → cooldown
        st = au.InnerState(last_proactive_ts=NOW_MS - 5 * MIN,
                           social=0.9, last_drift_ts=NOW_MS)
        ok, why = should_speak(st, NOW_MS)
        assert not ok and why == "cooldown"

    def test_reflect_error_not_fatal(self, mem, tmp_path):
        # 反思素材在但人格加载不出（personas_root 指空目录）→ error 不炸 tick
        seed_pid(mem, n=1)
        au.save_state("noah", high_social_state(NOW_MS, 0.3), tmp_path)
        r = tick("noah", memory_store=mem, complete_fn=lambda m: "hi",
                    gate_fn=lambda t: t, allowed_fn=lambda a: True,
                    personas_root=tmp_path / "empty-personas",
                    team_of_fn=lambda p: "t",
                    state_root=tmp_path, report_root=tmp_path / "reports",
                    now=NOW_MS)
        assert r.reflected is False and r.reflect_note.startswith("error:")
        assert r.proactive is None        # 主动消息因人格缺失也跳过

    def test_state_roundtrip_across_ticks(self, mem, tmp_path, persona):
        self._run(mem, tmp_path, persona=persona)
        st1 = au.load_state("noah", tmp_path)
        # 模拟重启：重新 load → 漂移 → 配额仍在
        st2 = au.drift(au.load_state("noah", tmp_path), NOW_MS + MIN)
        assert st2.proactive_hour_counts == st1.proactive_hour_counts
