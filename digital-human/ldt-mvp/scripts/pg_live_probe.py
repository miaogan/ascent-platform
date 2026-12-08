# -*- coding: utf-8 -*-
"""PG 容器实测：批 4/批 5 修复项在真实 PostgreSQL 上跑一遍。

覆盖（只写测试专用标记行，跑完清理）：
1. 批 4：MemoryStorePG.write_episode 形参对齐——按业务层真实调用方式
   （user_text/reply_text + persona/team/env/shareable kwargs）写，不再 TypeError。
2. 批 5：episodes_since(persona_id=...) 三路视图 + 恒排 env='tomorrow'：
   - 私密（本人 persona_id）✓
   - 团队共享（team_id=真实团队、persona_id=_default）✓
   - 全局 shareable=TRUE ✓
   - 他人私密 ✗、tomorrow 档（无论归属）✗
3. team_of 走 PG team_members 表（不再回退 teams.json）。

用法：python scripts/pg_live_probe.py   （需要 PG 容器在跑；跑完自动清理测试行）
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["LDT_USE_PG"] = "1"  # 强制走 PG

from libs import memory_pg  # noqa: E402
from libs.personas import team_of  # noqa: E402

MARK = "pgtest-20261025"          # 测试行标记，跑完按 session_id/team_id 清理
TEAM = "pgtest-team"
ALPHA = "pgtest-alpha"            # 测试人格（团队 pgtest-team 成员）
BETA = "pgtest-beta"              # 测试人格（无团队、有一条全局 shareable）
NOW = int(time.time() * 1000)
MIN = 60_000

store = memory_pg.MemoryStorePG()
print(f"backend = {type(store).__name__}")

results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond), extra))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  ({extra})" if extra else ""))


def cleanup():
    """清理全部测试行（幂等）。"""
    with store._lock, store._cur() as cur:
        cur.execute("DELETE FROM episodic WHERE session_id LIKE %s", (MARK + "%",))
        cur.execute("DELETE FROM team_members WHERE team_id=%s OR persona_id LIKE %s",
                    (TEAM, "pgtest-%"))
        cur.execute("DELETE FROM teams WHERE team_id=%s", (TEAM,))
        cur.execute("DELETE FROM personas WHERE persona_id LIKE %s", ("pgtest-%",))
        store._conn.commit()


print("\n== 0. 准备：清理旧测试行 ==")
cleanup()
print("  已清理（幂等）")

print("\n== 1. team_of 走 PG team_members 表 ==")
# 真实团队成员验证（不动数据）：alpha∈team_a、tester2∈smoketest2
with store._lock, store._cur() as cur:
    cur.execute("SELECT team_id, persona_id FROM team_members ORDER BY team_id, persona_id")
    real_pairs = [dict(r) for r in cur.fetchall()]
for pair in real_pairs:
    rp, rt = str(pair["persona_id"]), str(pair["team_id"])
    check(f"team_of(真实成员 {rp}) 命中 {rt}", team_of(rp) == rt, f"= {team_of(rp)!r}")
check("team_of(未登记) 回退 _default", team_of(BETA) == "_default", f"= {team_of(BETA)!r}")

# 测试团队行：personas 外键要求成员先落 personas 表——插最小测试人格，清理时删
with store._lock, store._cur() as cur:
    cur.execute(
        "INSERT INTO personas (persona_id, identity, voice, values, boundaries)"
        " VALUES (%s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb)"
        " ON CONFLICT (persona_id) DO NOTHING",
        (ALPHA, '{"name":"PG实测临时人格"}', '{}', '[]', '{}'))
    cur.execute("INSERT INTO teams (team_id, name) VALUES (%s, %s)"
                " ON CONFLICT (team_id) DO NOTHING",
                (TEAM, "PG实测临时团"))
    cur.execute("INSERT INTO team_members (team_id, persona_id) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                (TEAM, ALPHA))
    store._conn.commit()
got = team_of(ALPHA)
check("team_of(测试成员) 命中测试团队", got == TEAM, f"= {got!r}, 期望 {TEAM!r}")

print("\n== 2. 批 4：write_episode 形参对齐（业务层真实调用方式） ==")
r = store.write_episode(session_id=f"{MARK}-private", user_text="今天聊聊PG实测的私密话",
                        reply_text="好", persona_id=ALPHA, team_id=TEAM, ts=NOW - 2 * MIN)
check("私密行写入（不 TypeError）", r.status == "written", str(r))

r = store.write_episode(session_id=f"{MARK}-team", user_text="团队共享经历：一起去实测PG",
                        reply_text="记下了", persona_id="_default", team_id=TEAM, ts=NOW - MIN)
check("团队共享行写入（persona_id=_default 语义 A）", r.status == "written", str(r))

r = store.write_episode(session_id=f"{MARK}-global", user_text="这条对全世界公开",
                        reply_text="好", persona_id=BETA, team_id="_default",
                        shareable=True, ts=NOW - 30_000)
check("全局 shareable 行写入", r.status == "written", str(r))

r = store.write_episode(session_id=f"{MARK}-other", user_text="别人家的私密",
                        reply_text="好", persona_id=BETA, team_id="_default", ts=NOW - 30_000)
check("他人私密行写入", r.status == "written", str(r))

r = store.write_episode(session_id=f"{MARK}-tomorrow-team", user_text="明天沙箱团队试验",
                        reply_text="好", persona_id="_default", team_id=TEAM, env="tomorrow",
                        ts=NOW - 30_000)
check("tomorrow 团队行写入", r.status == "written", str(r))

r = store.write_episode(session_id=f"{MARK}-tomorrow-private", user_text="明天沙箱私密试验",
                        reply_text="好", persona_id=ALPHA, team_id=TEAM, env="tomorrow",
                        ts=NOW - 30_000)
check("tomorrow 私密行写入", r.status == "written", str(r))

print("\n== 3. 批 5：episodes_since 三路视图 + 恒排 tomorrow ==")
rows = store.episodes_since(NOW, hours=1, limit=50, persona_id=ALPHA)
summs = [str(row["summary"]) for row in rows]
check("本人私密行可见", any("私密话" in s for s in summs), f"{len(rows)} 行")
check("团队共享行可见（team_id 匹配 + persona_id=_default）",
      any("团队共享经历" in s for s in summs))
check("他人私密行不可见", not any("别人家的私密" in s for s in summs))
check("全局 shareable 行可见", any("对全世界公开" in s for s in summs))
check("tomorrow 团队行恒不可见（哪怕团队匹配）",
      not any("明天沙箱团队试验" in s for s in summs))
check("tomorrow 私密行恒不可见（哪怕本人）",
      not any("明天沙箱私密试验" in s for s in summs))

rows_b = store.episodes_since(NOW, hours=1, limit=50, persona_id=BETA)
summs_b = [str(row["summary"]) for row in rows_b]
check("BETA 视角：本人私密可见", any("别人家的私密" in s for s in summs_b))
check("BETA 视角：ALPHA 私密不可见", not any("私密话" in s for s in summs_b))
check("BETA 视角：团队行不可见（BETA 不在团队）",
      not any("团队共享经历" in s for s in summs_b))
check("BETA 视角：全局 shareable 可见", any("对全世界公开" in s for s in summs_b))

rows_default = store.episodes_since(NOW, hours=1, limit=50)  # 不带 persona_id：旧行为全量
summs_d = [str(row["summary"]) for row in rows_default]
check("不带 persona_id：tomorrow 行也排除（旧行为已含过滤）",
      not any("明天沙箱" in s for s in summs_d))
check("不带 persona_id：全部 today 测试行可见",
      all(any(k in s for s in summs_d) for k in ("私密话", "团队共享经历", "对全世界公开", "别人家的私密")))

print("\n== 4. recall 主路 env 隔离（顺手验证） ==")
result = store.recall("PG实测", persona_id=ALPHA, team_id=TEAM)
texts = [i.text for i in result.episodes]
tomorrow_leaked = [t for t in texts if "明天沙箱" in t]
check("recall 主路不带出 tomorrow 档", not tomorrow_leaked, f"{len(texts)} 条")

print("\n== 5. 清理 ==")
cleanup()
with store._lock, store._cur() as cur:
    cur.execute("SELECT count(*) AS n FROM episodic WHERE session_id LIKE %s", (MARK + "%",))
    left = int(cur.fetchone()["n"])
check("测试行清理干净", left == 0, f"残留 {left}")

failed = [name for name, ok, _ in results if not ok]
print(f"\n===== 结果：{len(results) - len(failed)}/{len(results)} PASS =====")
if failed:
    print("失败项：", failed)
    sys.exit(1)
print("PG 路径实测全部通过 ✓")
