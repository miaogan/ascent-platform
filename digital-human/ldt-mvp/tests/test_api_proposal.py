"""提案路由的三个易错点：重建、404、列表别带 diff。

不启 TestClient 的原因：`services/api/main.py` 的 lifespan 会拉起心跳/驱动等一整套
运行时，为测三个纯函数付这个代价不值得。真正的 HTTP 契约（403/409）由人工 curl
验证过（见 docs/self-iteration-2026-11-21.md §11）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 必须先加载 main：router 的函数注解里有 ``api.ProposalCreateBody``，而 FastAPI 在
# 注册路由时会 eval 注解 → 触发 _app_ctx，main 未加载就抛 RuntimeError。
# 这不是代码问题，是 router 的设计前提（只能由 main 挂载后使用）。
import services.api.main  # noqa: E402,F401
from services.api.routers import proposal as rp  # noqa: E402


def _fake() -> dict:
    return {
        "proposal_id": "p-1", "persona_id": "johnny", "stance": "bold",
        "task": "改点东西", "worktree": "relative/wt", "diff": "+x\n-y\n",
        "files": ["ldt-mvp/a.py"], "added": 1, "removed": 1,
        "gate_ok": True, "gate_reasons": [], "intent_change": True,
        "intent_files": ["docs/architecture.md"],
        "risks": ["目标变更"], "review": {"verdict": "reject"},
        "tests": {"green": True, "summary": "1 passed", "tail": ""},
        "status": "ready", "created_ts": 1,
    }


class TestToProposal:
    def test_rebuilds_worktree_and_files(self):
        """从 JSON 重建必须带上 worktree 与 files——apply 少了它们就无从下手。"""
        p = rp._to_proposal(_fake())
        assert p.worktree.endswith("wt")
        assert p.files == ("ldt-mvp/a.py",)
        assert p.intent_change is True
        assert p.status == "ready"

    def test_missing_optional_fields_do_not_crash(self):
        p = rp._to_proposal({"proposal_id": "x"})
        assert p.status == "draft" and p.files == ()


class TestSummary:
    def test_summary_omits_diff(self):
        """列表不能带 diff：一笔 400 行 diff 乘以几十条会把响应撑到几 MB。"""
        s = rp._summary(_fake())
        assert "diff" not in s
        assert s["review_verdict"] == "reject"
        assert s["intent_change"] is True
        assert s["risk_count"] == 1


class TestLoad:
    def test_missing_raises_404(self, tmp_path, monkeypatch):
        import services.api.main as api_main
        monkeypatch.setattr(api_main, "ROOT", tmp_path)
        with pytest.raises(HTTPException) as ei:
            rp._load("不存在的提案")
        assert ei.value.status_code == 404


class TestToday:
    def test_returns_three_tier_shape(self, monkeypatch):
        """「今天」是聚合视图：四个分组一个都不能少，否则前端整块不渲染。"""
        import services.api.main as api_main

        monkeypatch.setattr(api_main, "require_role",
                            lambda *a, **k: ("local", "admin"))
        d = rp.proposal_today(None)
        assert set(d["code"]) == {"branch", "head", "dirty_files", "staged_files"}
        assert set(d["proposals"]) == {"ready", "applied_uncommitted"}
        assert set(d["snapshots"]) == {"count", "latest_ts"}
        assert set(d["runtime"]) == {"uptime_s", "autonomy_enabled"}
        assert isinstance(d["code"]["dirty_files"], int)
