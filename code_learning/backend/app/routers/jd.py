"""r110 岗位对位端点：粘贴 JD → 确定性证据清单 + 缺口 + 召对预设（零 AI）。

路由层只做登录门禁、请求体校验与转发；岗位识别 / 关键词匹配 / 画像取数全在
`services.jd_match`，与报告页的 `role_fit` 计算共用同一个纯函数，不另立口径。

epic/blend：融合模式下再按「画像没证据」的技术词并发查系统知识库（教程 / 题库），
把可点击的补课材料挂在同一个技术词下；未启用或没有 JWT 时保持零额外调用。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core import nf_auth
from app.core.config import get_settings
from app.core.errors import AUTH_REQUIRED, CAPABILITY_UNAVAILABLE, AppError
from app.deps import current_user
from app.schemas import JdKbEvidenceItem, JdMatchRequest, JdMatchResult
from app.services import nexusflow
from app.services.jd_match import match_jd

router = APIRouter(
    prefix="/api/jd-match",
    tags=["jd"],
    dependencies=[Depends(current_user)],
)


def _kb_evidence_items(hits: list[dict[str, Any]]) -> list[JdKbEvidenceItem]:
    """把 NexusFlow 命中映射成可跳转的学习材料；只收教程 / 题库两类。"""
    items: list[JdKbEvidenceItem] = []
    seen: set[str] = set()
    for hit in hits:
        metadata = hit.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        source_type = str(metadata.get("source_type") or "")
        if source_type == "tutorial":
            kind, ref_id = "tutorial", str(metadata.get("chapter_id") or "")
        elif source_type == "question":
            kind, ref_id = "question", str(metadata.get("question_id") or "")
        else:
            continue
        if not ref_id:
            continue
        chunk_id = str(hit.get("chunk_id") or "")
        dedupe_key = chunk_id or f"{kind}:{ref_id}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        content = str(hit.get("content") or "")
        first_line = content.splitlines()[0].lstrip("# ").strip() if content else ""
        try:
            score = float(hit.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        items.append(
            JdKbEvidenceItem(
                chunk_id=chunk_id,
                kind=kind,
                ref_id=ref_id,
                section_id=str(metadata.get("section_id") or ""),
                direction=str(metadata.get("direction") or ""),
                title=first_line,
                snippet=content[:160],
                score=score,
            )
        )
        if len(items) >= nexusflow.JD_EVIDENCE_TOP_K:
            break
    return items


@router.post("", response_model=JdMatchResult, summary="岗位对位：JD 证据清单与缺口（零 AI）")
async def read_jd_match(payload: JdMatchRequest, request: Request) -> JdMatchResult:
    result = match_jd(payload)
    settings = get_settings()
    if not settings.nexusflow_enabled or not result.keywords:
        return result
    access = nf_auth.token_from_request(request)
    if not access:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
        # dual / local 档没有 JWT：保持本地纯函数结果，不发后厂请求。
        return result
    # 只给画像里没证据的技术词补材料：已经找到证据的条目不缺课。
    targets = [item.name for item in result.keywords if item.status != "evidence"]
    if not targets:
        return result
    try:
        evidence = await nexusflow.jd_evidence(access, targets)
    except AppError as exc:
        # JD matching is a local, zero-AI contract. System-KB course/question
        # enrichment is supplemental and must not turn a valid JD response into
        # a 503 when the optional retrieval path is unavailable.
        if exc.code != CAPABILITY_UNAVAILABLE:
            raise
        notice = "JD 对位已完成；系统知识库补课材料暂不可用，请稍后重试。"
        if result.notice:
            notice = f"{result.notice}；{notice}"
        return result.model_copy(update={"notice": notice})
    if not evidence:
        return result
    keywords = [
        item.model_copy(update={"kb_evidence": _kb_evidence_items(evidence.get(item.name, []))})
        for item in result.keywords
    ]
    return result.model_copy(update={"keywords": keywords})
