"""讨论组实测：智能选人 + 智能接话（真实库 + 真实 12 人格档案）。"""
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
print("讨论组实测：智能选人 + 智能接话")
print("=" * 70)

# 1) 建组（幂等）：Alpha + Alpha
r = client.post("/group/create", json={
    "group_id": "life_talk", "name": "生命对谈",
    "members": ["alpha", "alpha"],
})
print(f"\n[建组] {r.status_code} → {r.json().get('name')} 成员={r.json().get('members')}")

# 2) 智能选人验证：「生命是什么」应优先选Alpha（设定上更相关）
print("\n" + "-" * 70)
print("【智能选人验证】问「生命是什么」→ 应优先选Alpha")
print("-" * 70)
alpha_hits = 0
alpha_hits = 0
for i in range(10):
    r = client.post("/group/chat", json={
        "group_id": "life_talk", "text": "生命是什么", "smart": True, "n": 1})
    d = r.json()
    pid = d["responders"][0]
    if pid == "alpha":
        alpha_hits += 1
    else:
        alpha_hits += 1
    print(f"  第{i+1:2d}次：{pid}")
print(f"\n统计：Alpha {alpha_hits}/10，Alpha {alpha_hits}/10")
print(f"智能选人{'✓ 生效（Alpha显著偏多）' if alpha_hits >= 6 else '✗ 未生效（接近随机）'}")

# 3) 智能接话验证：问题悬而未决时，应有人接话
print("\n" + "-" * 70)
print("【智能接话验证】问「生命是什么？」→ 可能触发接话")
print("-" * 70)
r = client.post("/group/chat", json={
    "group_id": "life_talk", "text": "生命是什么？", "smart": True, "n": 1})
d = r.json()
print(f"首轮回复：{d['responders']}")
for rep in d["replies"]:
    if rep["ok"]:
        marker = " [接话]" if rep.get("is_chain") else ""
        print(f"\n  [{rep['persona_id']}]{marker}（{rep['elapsed_ms']:.0f}ms）")
        print(f"  {rep['reply'][:120]}...")
if d.get("chain_reply"):
    print(f"\n  ✓ 智能接话触发：{d['chain_reply']['persona_id']} 接话了")
else:
    print("\n  （本轮未触发接话——回复已足够完整或无人可接）")

# 4) 纯随机对照：smart=False 时不触发接话
print("\n" + "-" * 70)
print("【纯随机对照】smart=False → 不触发智能接话")
print("-" * 70)
r = client.post("/group/chat", json={
    "group_id": "life_talk", "text": "死亡是什么？", "smart": False, "n": 1})
d = r.json()
print(f"responders={d['responders']} smart={d['smart']} chain_reply={d.get('chain_reply')}")
print("✓ smart=False 时 chain_reply 为 None" if d.get("chain_reply") is None else "✗ 异常")

# 5) 组记忆落库确认
print("\n" + "-" * 70)
print("【组共享记忆】team_id=group:life_talk + persona_id=_default")
print("-" * 70)
mem = api_main._mem()
rr = mem.recall("生命", top_k=6, persona_id="_default", team_id="group:life_talk")
for it in rr.episodes[:6]:
    print(f"  [{it.salience:.2f}] {it.text[:90]}")
print(f"组共享 episodes 命中 {len(rr.episodes)} 条")

print("\n" + "=" * 70)
print("实测完成")
print("=" * 70)
