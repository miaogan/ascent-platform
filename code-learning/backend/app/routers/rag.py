"""Ascent RAG routes backed only by NexusFlow.

The fused runtime has one retrieval path: NexusFlow -> LlamaIndex -> Qdrant.
There is intentionally no local index, embedding provider, or vector-store
fallback in this module.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.core import nf_auth, repository
from app.core.errors import (
    AUTH_REQUIRED,
    GUARDRAIL_BLOCKED,
    AppError,
    capability_unavailable,
)
from app.deps import CurrentUser, current_user
from app.schemas import (
    RagAnswerRequest,
    RagAnswerResponse,
    RagChunkItem,
    RagFeedbackRequest,
    RagFeedbackResult,
    RagFeedbackSummary,
    RagIngestRequest,
    RagRebuildResult,
    RagSearchRequest,
    RagSearchResponse,
    RagStatus,
)
from app.services import nexusflow
from app.services.ai import guardrails
from app.services.taifu import ai_sdk

router = APIRouter(prefix="/api/rag", tags=["rag"], dependencies=[Depends(current_user)])
logger = logging.getLogger("app.rag")

_NF_TUTORIAL_KB = "kb_sys_tutorials"
_NF_QUESTION_KB = "kb_sys_questions"


def _access_or_unauthorized(request: Request) -> str:
    access = nf_auth.token_from_request(request)
    if not access:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    return access


def _nexusflow_rag_items(hits: list[dict[str, Any]]) -> list[RagChunkItem]:
    items: list[RagChunkItem] = []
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
        content = str(hit.get("content") or "")
        first_line = content.splitlines()[0].lstrip("# ").strip() if content else ""
        try:
            score = float(hit.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        items.append(
            RagChunkItem(
                chunk_id=str(hit.get("chunk_id") or ""),
                kind=kind,
                ref_id=ref_id,
                section_id=str(metadata.get("section_id") or ""),
                title=first_line,
                content=content,
                snippet=content[:160],
                score=score,
            )
        )
    return items


def _citation_items(citations: list[dict[str, Any]]) -> list[RagChunkItem]:
    hits = [
        {
            "chunk_id": str(item.get("chunk_id") or ""),
            "content": str(item.get("content") or ""),
            "score": item.get("score") or 0.0,
            "metadata": item.get("meta") if isinstance(item.get("meta"), dict) else {},
        }
        for item in citations
    ]
    return _nexusflow_rag_items(hits)


def _grounding_prompt(items: list[RagChunkItem]) -> str:
    lines = [
        "你是学习助手。只能依据下列材料回答；材料不足就明确说不知道，不要编造。",
        "材料：",
    ]
    for index, item in enumerate(items, start=1):
        snippet = (item.snippet or item.content).replace("\n", " ")[:200]
        lines.append(f"[{index}] ({item.kind}:{item.ref_id}) {snippet}")
    return "\n".join(lines)


@router.get("/status", response_model=RagStatus, summary="NexusFlow 统一 RAG 状态")
def rag_status() -> RagStatus:
    return RagStatus(
        built=False,
        engine="nexusflow",
        vector_mode="nexusflow",
        vector_engine="qdrant",
        embedder_kind="nexusflow",
        notice="RAG 索引由 NexusFlow 统一管理；Ascent 不在本地构建向量索引",
        vector_notice=(
            "检索能力依赖 NexusFlow、LlamaIndex 与 Qdrant；"
            "任一依赖不可用时直接报错，不回退 pgvector、FAISS、Milvus 或规则实现"
        ),
    )


@router.post("/rebuild", response_model=RagRebuildResult, summary="不再支持的本地索引重建")
def rag_rebuild() -> RagRebuildResult:
    raise capability_unavailable(
        "RAG 索引重建", "Ascent 融合态不支持本地 pgvector、FAISS 或 Milvus 索引"
    )


@router.post("/ingest", response_model=RagRebuildResult, summary="不再支持的本地教程摄取")
def rag_ingest(payload: RagIngestRequest) -> RagRebuildResult:
    del payload
    raise capability_unavailable(
        "本地教程索引摄取", "知识库摄取、Embedding 与索引只由 NexusFlow 提供"
    )


@router.post("/search", response_model=RagSearchResponse, summary="NexusFlow 混合检索")
async def rag_search(payload: RagSearchRequest, request: Request) -> RagSearchResponse:
    access = _access_or_unauthorized(request)
    kinds = payload.kinds or ["tutorial", "question"]
    kb_ids: list[str] = []
    if "tutorial" in kinds:
        kb_ids.append(_NF_TUTORIAL_KB)
    if "question" in kinds:
        kb_ids.append(_NF_QUESTION_KB)
    hits, trace_id = await nexusflow.search_knowledge_bases_with_trace(
        access, payload.query, kb_ids, top_k=payload.limit
    )
    items = _nexusflow_rag_items(hits)
    if not items:
        raise capability_unavailable(
            "RAG 检索", "NexusFlow 未返回可用的教程或题库命中"
        )
    return RagSearchResponse(
        items=items,
        total=len(items),
        mode="hybrid",
        engine="nexusflow",
        reranked=False,
        notice="",
        trace_id=trace_id,
    )


@router.post("/answer", response_model=RagAnswerResponse, summary="NexusFlow 检索增强回答")
async def rag_answer(
    payload: RagAnswerRequest, request: Request, user: CurrentUser
) -> RagAnswerResponse:
    del user
    checked = guardrails.guard_input(payload.query, surface="rag.answer")
    if checked.blocked:
        raise AppError(GUARDRAIL_BLOCKED, checked.notice, status=422)
    access = _access_or_unauthorized(request)
    hits, search_trace = await nexusflow.search_knowledge_bases_with_trace(
        access,
        checked.text,
        [_NF_TUTORIAL_KB, _NF_QUESTION_KB],
        top_k=payload.top_k,
    )
    items = _nexusflow_rag_items(hits)
    if not items:
        raise capability_unavailable("RAG 问答", "NexusFlow 未检索到可引用的证据")
    result = await nexusflow.chat_complete(
        access,
        message=checked.text,
        system_prompt=_grounding_prompt(items),
        kb_id=_NF_TUTORIAL_KB,
        top_k=payload.top_k,
    )
    draft = str(result.get("answer") or "").strip()
    if not draft:
        raise capability_unavailable("RAG 问答", "NexusFlow 未返回可用回答")
    guarded = guardrails.guard_output(draft, surface="rag.answer")
    answer = guarded.notice if guarded.blocked else (guarded.text or draft)
    citations = _citation_items(result["citations"]) or items
    return RagAnswerResponse(
        answer=answer,
        citations=citations,
        retrieved_count=len(items),
        dropped_citations=0,
        mode=payload.mode,
        engine="nexusflow",
        notice="",
        trace_id=str(result.get("trace_id") or search_trace),
    )


@router.post("/answer/stream", summary="NexusFlow 流式检索增强回答")
async def rag_answer_stream(
    payload: RagAnswerRequest, request: Request
) -> StreamingResponse:
    checked = guardrails.guard_input(payload.query, surface="rag.answer")
    if checked.blocked:
        raise AppError(GUARDRAIL_BLOCKED, checked.notice, status=422)
    access = _access_or_unauthorized(request)
    encoder = ai_sdk.StreamEncoder()

    async def events():
        for chunk in encoder.start():
            yield chunk
        try:
            async for event in nexusflow.chat_stream_events(
                access,
                message=checked.text,
                kb_id=_NF_TUTORIAL_KB,
                top_k=payload.top_k,
            ):
                kind = str(event.get("type") or "")
                if kind == "token":
                    for chunk in encoder.encode({"type": "token", "delta": event.get("delta")}):
                        yield chunk
                elif kind == "citations":
                    items = _citation_items(
                        [item for item in event.get("items") or [] if isinstance(item, dict)]
                    )
                    for chunk in encoder.encode(
                        {"type": "citations", "items": [item.model_dump() for item in items]}
                    ):
                        yield chunk
        except AppError as exc:
            logger.warning("rag.stream.unavailable code=%s", exc.code)
            for chunk in encoder.encode({"type": "error", "message": exc.message}):
                yield chunk
        for chunk in encoder.finish():
            yield chunk

    return StreamingResponse(
        events(), media_type="text/event-stream", headers=ai_sdk.headers()
    )


@router.post("/feedback", response_model=RagFeedbackResult, summary="检索反馈")
async def rag_feedback(
    payload: RagFeedbackRequest, request: Request
) -> RagFeedbackResult:
    access = nf_auth.token_from_request(request)
    trace_id = payload.trace_id.strip()
    if trace_id:
        if not access:
            raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
        await nexusflow.feedback(
            access,
            trace_id=trace_id,
            rating=1 if payload.verdict == "up" else -1,
            query=payload.query.strip(),
            chunk_id=payload.chunk_id.strip(),
            surface=payload.surface,
        )
    return RagFeedbackResult(
        **repository.rag_feedback_upsert(
            query=payload.query.strip(),
            chunk_id=payload.chunk_id.strip(),
            verdict=payload.verdict,
            surface=payload.surface,
        )
    )


@router.get(
    "/feedback/summary",
    response_model=RagFeedbackSummary,
    summary="检索反馈汇总",
)
def rag_feedback_summary() -> RagFeedbackSummary:
    return RagFeedbackSummary(**repository.rag_feedback_summary())
