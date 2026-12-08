"""r110 JD 岗位对位：零 AI 关键词证据、缺口来源、召对预设与用户隔离。

fixture 自带（不建共享 helper）：画像只补本文件关心的字段；路由走 `client`（带登录 Cookie），
库是 tmp_db。断言重点不是「匹配得像不像」，而是**证据可复核、缺口来源不被混淆、没有能力分**。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.core import repository
from app.schemas import Evidence, JdMatchRequest, Profile, ProfileSkill
from app.services import jd_match


def _profile() -> Profile:
    return Profile(
        id="prof-jd-1",
        resume_id="res-jd-1",
        updated_at="2026-11-16T00:00:00+00:00",
        skills=[
            ProfileSkill(
                name="Python 后端服务",
                source_quote="负责 Python 服务",
                source_quotes=[
                    Evidence(
                        quote="负责 Python 服务",
                        resume_id="res-jd-1",
                        captured_at="t1",
                    ),
                    Evidence(
                        quote="优化 Python 接口",
                        resume_id="res-jd-1",
                        captured_at="t2",
                    ),
                ],
            )
        ],
        tech_stack=["Python"],
        years_experience=3.0,
        target_role="后端工程师",
    )


JD = (
    "招聘后端工程师。\n"
    "职责：设计 Python 后端服务，维护 Redis 缓存与消息队列。\n"
    "要求：熟悉 Kubernetes 运维、Docker 基础，有事务与锁经验；了解 React。"
)


def test_empty_jd_is_rejected(client: Any) -> None:
    response = client.post("/api/jd-match", json={"jd_text": "   "})
    assert response.status_code == 400
    assert "粘贴" in response.json()["error"]["message"]


def test_no_profile_still_lists_jd_evidence_with_honest_notice(client: Any) -> None:
    response = client.post("/api/jd-match", json={"jd_text": JD})
    assert response.status_code == 200
    body = response.json()
    assert body["keywords"]
    assert all(item["status"] == "missing" for item in body["keywords"])
    assert all(item["evidence_count"] == 0 for item in body["keywords"])
    assert "画像" in body["notice"]
    assert "不是能力评分" in body["notice"]
    assert body["source_chars"] == len(JD)


def test_profile_evidence_is_quoted_not_guessed(client: Any, tmp_db: Any) -> None:
    repository.insert_profile(_profile())
    body = client.post("/api/jd-match", json={"jd_text": JD}).json()
    python = next(item for item in body["keywords"] if item["name"] == "Python 后端服务")
    assert python["status"] == "evidence"
    assert python["user_level"] >= 2
    assert python["evidence_count"] == 2
    assert "负责 Python 服务" in python["evidence"]
    assert "Python" in python["source_quote"]
    assert body["matched_count"] >= 1


def test_role_is_detected_and_explicit_target_role_wins(client: Any, tmp_db: Any) -> None:
    repository.insert_profile(_profile())
    automatic = client.post("/api/jd-match", json={"jd_text": JD}).json()
    assert automatic["target_role"] == "后端工程师"
    assert automatic["role_fit"] is not None
    assert automatic["role_fit"]["model"]["direction"] == "后端"

    explicit = client.post(
        "/api/jd-match", json={"jd_text": JD, "target_role": "AI 工程师"}
    ).json()
    assert explicit["target_role"] == "AI 工程师"
    assert explicit["role_fit"]["target_role"] == "AI 工程师"


def test_gaps_keep_jd_and_role_model_sources_separate(client: Any, tmp_db: Any) -> None:
    repository.insert_profile(_profile())
    body = client.post("/api/jd-match", json={"jd_text": JD}).json()
    jd_gaps = [item for item in body["gaps"] if item["origin"] == "jd"]
    model_gaps = [item for item in body["gaps"] if item["origin"] == "role_model"]
    assert jd_gaps
    assert model_gaps
    assert all(item["source_quote"] for item in jd_gaps)
    assert all("未直接提到" in item["reason"] for item in model_gaps)
    assert all("没有可复算的证据" in item["reason"] for item in jd_gaps)


def test_preset_uses_closed_directions_and_is_interview_ready(client: Any, tmp_db: Any) -> None:
    repository.insert_profile(_profile())
    body = client.post("/api/jd-match", json={"jd_text": JD}).json()
    preset = body["preset"]
    assert preset is not None
    assert preset["target_role"] == "后端工程师"
    assert preset["direction"] in {"前端", "后端", "算法与数据结构", "计算机基础", "AI 工程", "中间件与运维", "SQL 与数据库", "研发工程实践"}
    assert preset["sub_direction"] in {"python", "java", "go", "通用后端", ""}
    gap_names = {item["name"] for item in body["gaps"]}
    assert preset["focus_gaps"]
    assert all(gap in gap_names for gap in preset["focus_gaps"])
    assert len(preset["focus_gaps"]) <= 3
    assert "召对页" in preset["reason"]


def test_short_ascii_alias_does_not_match_inside_word() -> None:
    """`go` 不能命中 `golang`，否则缺口清单会编造 JD 没写的技术。"""
    result = jd_match.match_jd(JdMatchRequest(jd_text="岗位要求 golang 开发。"))
    assert all(item.matched_alias.lower() != "go" for item in result.keywords)


def test_result_has_no_percentage_or_score_field(client: Any, tmp_db: Any) -> None:
    repository.insert_profile(_profile())
    body = client.post("/api/jd-match", json={"jd_text": JD}).json()
    assert "score" not in body
    assert "match_rate" not in body
    assert "match_percent" not in body
    assert "能力分" not in body["notice"]


def test_service_is_user_isolated(tmp_db: Any) -> None:
    from app.core import context

    repository.insert_profile(_profile())
    mine = jd_match.match_jd(JdMatchRequest(jd_text=JD))
    assert any(item.status == "evidence" for item in mine.keywords)
    try:
        context.set_current_user_id("other-user")
        other = jd_match.match_jd(JdMatchRequest(jd_text=JD))
        assert all(item.status == "missing" for item in other.keywords)
        assert "还没有画像" in str(other.notice)
    finally:
        context.reset_current_user_id()


def test_fusion_attaches_kb_evidence_to_gap_keywords(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """融合模式按「画像没证据」的技术词补教程 / 题库材料，并原样保留可跳转字段。"""
    from app.core.config import get_settings
    from app.routers import jd as jd_router

    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("NEXUSFLOW_BASE_URL", "http://nexusflow-gateway:8080")
    get_settings.cache_clear()
    monkeypatch.setattr(jd_router.nf_auth, "token_from_request", lambda _request: "jwt")
    calls: dict[str, Any] = {}

    async def fake_evidence(
        token: str, terms: list[str], **_kwargs: Any
    ) -> dict[str, list[dict[str, Any]]]:
        calls["token"] = token
        calls["terms"] = list(terms)
        return {
            terms[0]: [
                {
                    "chunk_id": "c1",
                    "content": "# 事件循环\n正文",
                    "score": 0.9,
                    "metadata": {
                        "source_type": "tutorial",
                        "chapter_id": "fe-event-loop",
                        "section_id": "why",
                    },
                },
                {
                    "chunk_id": "c2",
                    "content": "# 题目 q-1\n题干",
                    "score": 0.8,
                    "metadata": {
                        "source_type": "question",
                        "question_id": "q-1",
                        "direction": "前端",
                    },
                },
                {
                    "chunk_id": "c3",
                    "content": "个人简历",
                    "score": 0.7,
                    "metadata": {"source_type": "resume"},
                },
            ]
        }

    monkeypatch.setattr(jd_router.nexusflow, "jd_evidence", fake_evidence)
    body = client.post("/api/jd-match", json={"jd_text": JD}).json()

    assert calls["token"] == "jwt"
    assert calls["terms"]
    assert all(item["status"] != "evidence" for item in body["keywords"])
    target = next(item for item in body["keywords"] if item["name"] == calls["terms"][0])
    # 简历类命中不进入 JD 证据；教程 / 题目的跳转字段完整。
    assert [hit["kind"] for hit in target["kb_evidence"]] == ["tutorial", "question"]
    assert target["kb_evidence"][0]["ref_id"] == "fe-event-loop"
    assert target["kb_evidence"][0]["section_id"] == "why"
    assert target["kb_evidence"][1]["ref_id"] == "q-1"
    assert target["kb_evidence"][1]["direction"] == "前端"
    assert all(
        item["kb_evidence"] == [] for item in body["keywords"] if item["name"] != calls["terms"][0]
    )


def test_fusion_without_token_never_calls_upstream(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dual / local 档没有 JWT 时保持本地纯函数结果，不发后厂请求。"""
    from app.core.config import get_settings
    from app.routers import jd as jd_router

    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    monkeypatch.setenv("AUTH_MODE", "local")
    get_settings.cache_clear()
    called = {"value": False}

    async def fake_evidence(
        _token: str, _terms: list[str], **_kwargs: Any
    ) -> dict[str, list[dict[str, Any]]]:
        called["value"] = True
        return {}

    monkeypatch.setattr(jd_router.nexusflow, "jd_evidence", fake_evidence)
    body = client.post("/api/jd-match", json={"jd_text": JD}).json()

    assert called["value"] is False
    assert all(item["kb_evidence"] == [] for item in body["keywords"])


def test_fusion_kb_outage_keeps_local_jd_result(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Supplemental KB evidence is optional; its 503 must not erase JD analysis."""
    from app.core.config import get_settings
    from app.core.errors import CAPABILITY_UNAVAILABLE, AppError
    from app.routers import jd as jd_router

    monkeypatch.setenv("NEXUSFLOW_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(jd_router.nf_auth, "token_from_request", lambda _request: "jwt")

    async def unavailable(
        _token: str, _terms: list[str], **_kwargs: Any
    ) -> dict[str, list[dict[str, Any]]]:
        raise AppError(
            CAPABILITY_UNAVAILABLE,
            "retrieval unavailable",
            status=503,
            retryable=True,
        )

    monkeypatch.setattr(jd_router.nexusflow, "jd_evidence", unavailable)
    response = client.post("/api/jd-match", json={"jd_text": JD})
    assert response.status_code == 200
    body = response.json()
    assert body["keywords"]
    assert all(item["kb_evidence"] == [] for item in body["keywords"])
    assert "补课材料暂不可用" in body["notice"]
