"""讨论组实测：Alpha + Alpha谈「生命是什么」（真实库 + 真实 12 人格档案）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
import services.api.main as api_main

# 真实库 + 真实档案（不隔离——这是实测不是单测）
# 关键：不要给 _state 塞任何键——_load_state 开头 `if _state: return`，
# 塞了 config_path 反而让它提前 return。保持空，让首次请求触发真正的懒加载。
api_main._state.clear()

client = TestClient(api_main.app)

print("=" * 70)
print("讨论组实测：Alpha + Alpha · 「生命是什么」")
print("=" * 70)

# 1) 建组（幂等）
r = client.post("/group/create", json={
    "group_id": "life_talk", "name": "生命对谈",
    "members": ["alpha", "alpha"],
})
print(f"\n[建组] {r.status_code} → {r.json().get('name')} 成员={r.json().get('members')}")

# 2) 列表确认
r = client.get("/group/list")
print(f"[列表] 共 {r.json()['count']} 组：{list(r.json()['groups'])}")

# 3) 对话：随机 1 人
print("\n" + "-" * 70)
print("【第 1 轮】你问：生命是什么  →  随机 1 人回复")
print("-" * 70)
r = client.post("/group/chat", json={"group_id": "life_talk", "text": "生命是什么", "n": 1})
d = r.json()
print(f"抽到：{d['responders']}")
for rep in d["replies"]:
    if rep["ok"]:
        print(f"\n  [{rep['persona_id']}]（{rep['elapsed_ms']:.0f}ms）")
        print(f"  {rep['reply']}")
    else:
        print(f"\n  [{rep['persona_id']}] 失败: {rep.get('error')}")

# 4) 对话：指定另一人（看跨人格上下文——他应能看到前面的讨论）
other = "alpha" if d["responders"][0] == "alpha" else "alpha"
print("\n" + "-" * 70)
print(f"【第 2 轮】你接着问：那他呢？他刚才说的你怎么想  →  指定 {other}")
print("-" * 70)
r2 = client.post("/group/chat", json={
    "group_id": "life_talk", "text": "那他呢？他刚才说的你怎么想",
    "persona_id": other,
})
d2 = r2.json()
for rep in d2["replies"]:
    if rep["ok"]:
        print(f"\n  [{rep['persona_id']}]（{rep['elapsed_ms']:.0f}ms）")
        print(f"  {rep['reply']}")
    else:
        print(f"\n  [{rep['persona_id']}] 失败: {rep.get('error')}")

# 5) 组记忆落库确认
print("\n" + "-" * 70)
print("【组共享记忆】team_id=group:life_talk + persona_id=_default")
print("-" * 70)
mem = api_main._mem()
rr = mem.recall("生命", top_k=6, persona_id="_default", team_id="group:life_talk")
for it in rr.episodes[:6]:
    print(f"  [{it.salience:.2f}] {it.text[:90]}")
print(f"组共享 episodes 命中 {len(rr.episodes)} 条")

# 6) 隔离验证：组记忆不应出现在 IP 团队视角
print("\n【隔离验证】team_a 团队视角不应看到 group:life_talk 内容")
rr2 = mem.recall("生命是什么", top_k=6, persona_id="alpha", team_id="team_a")
leak = any("生命是什么" in it.text and "那他呢" not in it.text for it in rr2.episodes)
print(f"  team_a 视角命中 {len(rr2.episodes)} 条，组记忆泄漏={'是（BUG）' if leak else '否 ✓'}")

print("\n" + "=" * 70)
print("实测完成")
print("=" * 70)
