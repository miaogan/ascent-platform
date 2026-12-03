#!/usr/bin/env python3
"""测试 PostgreSQL 记忆后端"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from libs.memory_pg import MemoryStorePG

print("=== 1. 创建 MemoryStorePG ===")
mem = MemoryStorePG()
print(f"✓ 连接成功，向量维度: {mem.embed_dim}")

print("\n=== 2. 写事件记忆 ===")
result = mem.write_episode(
    session_id="test-session",
    summary="用户问了关于生命的意义",
    detail="这是一个测试记忆",
    emotion="neutral",
    salience=0.8,
    persona_id="alpha",
    team_id="team_a",
)
print(f"✓ 写入成功: row_id={result.row_id}")

print("\n=== 3. 写语义记忆 ===")
result = mem.add_fact(
    "Alpha", "喜欢", "哲学讨论",
    confidence=0.9,
    persona_id="alpha",
    team_id="team_a",
)
print(f"✓ 写入成功: row_id={result.row_id}")

print("\n=== 4. 检索记忆 ===")
recall = mem.recall("生命的意义", persona_id="alpha", team_id="team_a")
print(f"✓ episodes: {len(recall.episodes)}")
print(f"✓ facts: {len(recall.facts)}")
if recall.episodes:
    print(f"  第一条: {recall.episodes[0].text}")
if recall.facts:
    print(f"  第一条: {recall.facts[0].text}")

print("\n=== 5. 关闭 ===")
mem.close()
print("✓ 连接已关闭")

print("\n✅ 全部通过！")
