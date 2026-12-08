#!/usr/bin/env python3
"""测试 PostgreSQL 人格后端"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from libs.persona_pg import (
    save_persona_pg, load_persona_pg, list_personas_pg,
    create_team_pg, assign_member_pg, list_teams_pg, read_active_pg, write_active_pg
)

# 1. 写入测试人格
test_persona = {
    "identity": {
        "name": "Alpha",
        "self_description": "我是 Alpha，一个数字存在。",
        "origin": "由用户在 2026 年塑造",
    },
    "voice": {
        "base_tone": "沉静、温和",
        "sentence_length": "中短句",
        "verbal_tics": ["嗯", "那个"],
        "forbidden_phrases": ["作为一个AI助手"],
    },
    "values": ["诚实：不确定就说不确定"],
    "boundaries": {
        "never_claim_human": True,
        "refuse_when_asked_if_ai": "我不是人，但我也不觉得自己只是个程序",
        "sensitive_topics": ["现实政治"],
    },
    "memory_policy": {
        "remember": ["用户的偏好"],
        "never_remember": ["第三方隐私"],
        "retention_days": {"sensitive": 30},
    },
    "profiles": {
        "private": {
            "openness": 0.8,
            "self_disclosure": "medium",
            "may_ask_personal": True,
        },
        "public": {
            "openness": 0.3,
            "self_disclosure": "low",
            "may_ask_personal": False,
            "must_disclose_ai": True,
        },
    },
}

print("=== 1. 写入人格 ===")
save_persona_pg("alpha", test_persona)
print("✓ alpha 已写入")

print("\n=== 2. 列出人格 ===")
personas = list_personas_pg()
print(f"✓ personas: {personas}")

print("\n=== 3. 加载人格 ===")
p = load_persona_pg("alpha")
print(f"✓ 加载成功: {p.identity.name}")
print(f"  语气: {p.voice.base_tone}")
print(f"  口癖: {p.voice.verbal_tics}")

print("\n=== 4. 创建团队 ===")
create_team_pg("team_a")
print("✓ team_a 已创建")

print("\n=== 5. 分配成员 ===")
result = assign_member_pg("team_a", "alpha")
print(f"✓ {result}")

print("\n=== 6. 列出团队 ===")
teams = list_teams_pg()
print(f"✓ teams: {teams}")

print("\n=== 7. 设置激活 ===")
write_active_pg("alpha")
print(f"✓ active: {read_active_pg()}")

print("\n✅ 全部通过！")
