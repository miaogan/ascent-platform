"""r100 RAG 检索域端点：索引状态 / 重建 / 教程摄取 / 三态检索 / 有引用的生成。

- 全部登录态（`current_user`）；chunk 是共享语料，因此检索结果不分属主
  （与题库 `/api/search/questions` 同口径，不含任何用户简历数据）；
- 业务在 `services/retrieval/`，路由只做参数归一与 pydantic 投影；
- `/answer` 走 `user_ai.client_for(user, "light")` 能力档（与教练同一档：生成类），
  未配置自带 Key 且内置 Key 缺失时按既有 `AI_KEY_REQUIRED` 503 降级，不新增错误码。
"""

import asyncio  # UNSUPPORTED historical local RAG router, outside the prod build.
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.core import nf_auth, repository
from app.core.config import get_settings
from app.core.errors import (
    AUTH_REQUIRED,
    GUARDRAIL_BLOCKED,
    NOT_FOUND,
    NOT_IMPLEMENTED,
    AppError,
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
from app.services.ai import guardrails, user_ai
from app.services.retrieval import indexer
from app.services.retrieval.answer import generate_answer, retrieve_for_answer
from app.services.retrieval.hybrid import search_chunks
from app.services.taifu import ai_sdk

router = APIRouter(prefix="/api/rag", tags=["rag"], dependencies=[Depends(current_user)])

logger = logging.getLogger("app.rag")


@router.get("/status", response_model=RagStatus, summary="RAG 索引状态（embedder / 引擎 / chunk 计数）")
def rag_status() -> RagStatus:
    return RagStatus(**indexer.index_status())


@router.post(
    "/rebuild",
    response_model=RagRebuildResult,
    summary="重建题库向量索引（全量替换）",
)
def rag_rebuild() -> RagRebuildResult:
    return RagRebuildResult(**indexer.rebuild_question_index())


@router.post(
    "/ingest",
    response_model=RagRebuildResult,
    summary="整份推送教程正文（小节 chunk 全量替换）",
)
def rag_ingest(payload: RagIngestRequest) -> RagRebuildResult:
    items = [item.model_dump() for item in payload.items]
    return RagRebuildResult(**indexer.ingest_tutorial_chunks(items))


#: NexusFlow 系统知识库的固定 ID（按其 Seed 约定）。
_NF_TUTORIAL_KB = "kb_sys_tutorials"
_NF_QUESTION_KB = "kb_sys_questions"


def _nexusflow_rag_items(hits: list[dict[str, Any]]) -> list[RagChunkItem]:
    """把 NexusFlow 命中映射成既有 `RagChunkItem`，证据卡片字段保持不变。

    只接收教程 / 题库两类共享语料；个人简历命中不进入共享检索结果。
    """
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
    """把后厂 chat 的 citations（{chunk_id, content, score, meta}）映射成证据卡片。"""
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
    """把双库检索命中压成编号材料：模型只依据这些内容作答，避免凭空发挥。"""
    lines = ["你是学习助手。只能依据下列材料回答；材料不足就直接说不知道，不要编造。", "材料："]
    for index, item in enumerate(items, start=1):
        snippet = (item.snippet or item.content).replace("\n", " ")[:200]
        lines.append(f"[{index}] ({item.kind}:{item.ref_id}) {snippet}")
    return "\n".join(lines)


@router.post("/search", response_model=RagSearchResponse, summary="RAG 检索：关键词 / 语义 / 混合三态")
async def rag_search(payload: RagSearchRequest, request: Request) -> RagSearchResponse:
    settings = get_settings()
    access = nf_auth.token_from_request(request) if settings.nexusflow_enabled else ""
    if settings.nexusflow_enabled and access:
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
        return RagSearchResponse(
            items=items,
            total=len(items),
            mode="hybrid",
            engine="nexusflow",
            reranked=False,
            notice="",
            trace_id=trace_id,
        )
    if settings.nexusflow_enabled and settings.auth_mode == "jwt":
        # jwt 档没有本地会话可回退，缺令牌就是未登录。
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    # dual / local：没有 JWT（迁移期本地会话）时继续走本地索引，保持单机可用。
    return RagSearchResponse(
        **search_chunks(
            payload.query, mode=payload.mode, top_k=payload.limit, kinds=payload.kinds
        )
    )


@router.post(
    "/answer",
    response_model=RagAnswerResponse,
    summary="检索增强生成：答案只基于检索命中，引用必须可回指 chunk",
)
async def rag_answer(
    payload: RagAnswerRequest, request: Request, user: CurrentUser
) -> RagAnswerResponse:
    # r122：输入护栏放在检索之前 —— 命中注入/越狱时既不该白花一次检索，也不该把
    # 恶意指令拼进提示词。注意 `/search` 不做输入护栏：它是本地检索、不调模型，
    # 而本站题库里就有讲提示注入的题，「搜索 prompt injection」必须照常能搜到。
    checked = guardrails.guard_input(payload.query, surface="rag.answer")
    if checked.blocked:
        raise AppError(GUARDRAIL_BLOCKED, checked.notice, status=422)
    settings = get_settings()
    access = nf_auth.token_from_request(request) if settings.nexusflow_enabled else ""
    if settings.nexusflow_enabled and access:
        # 融合模式：双库检索（带 trace）→ 后厂 chat 生成 → 引用映射回证据卡片。
        hits, search_trace = await nexusflow.search_knowledge_bases_with_trace(
            access,
            checked.text,
            [_NF_TUTORIAL_KB, _NF_QUESTION_KB],
            top_k=payload.top_k,
        )
        items = _nexusflow_rag_items(hits)
        result = await nexusflow.chat_complete(
            access,
            message=checked.text,
            system_prompt=_grounding_prompt(items) if items else "",
            kb_id=_NF_TUTORIAL_KB,
            top_k=payload.top_k,
        )
        citations = _citation_items(result["citations"]) or items
        draft = str(result.get("answer") or "").strip()
        guarded = guardrails.guard_output(draft, surface="rag.answer")
        answer = guarded.notice if guarded.blocked else (guarded.text or draft)
        return RagAnswerResponse(
            answer=answer or "没有生成可用回答，请稍后重试。",
            citations=citations,
            retrieved_count=len(items),
            dropped_citations=0,
            mode=payload.mode,
            engine="nexusflow",
            notice="",
            trace_id=str(result.get("trace_id") or search_trace),
        )
    # 检索腿是同步实现（rerank 走同步 httpx、向量库/DB 也是同步 IO）。放在 async
    # 路由里直接调用会占住事件循环——rerank 超时期间整个 worker 无法处理任何请求。
    # 与 nl2sql 同一口径：同步重活卸载到线程池，避免阻塞。
    retrieved = await asyncio.to_thread(
        retrieve_for_answer, checked.text, mode=payload.mode, top_k=payload.top_k
    )
    chunks = list(retrieved["items"])
    if not chunks:
        return RagAnswerResponse(
            answer="没有检索到与问题相关的材料，暂时无法回答。",
            citations=[],
            retrieved_count=0,
            mode=retrieved["mode"],
            engine=retrieved["engine"],
            notice=retrieved["notice"] or "两条检索腿都没有命中",
        )
    client = user_ai.client_for(user, "light")
    draft = await generate_answer(checked.text, chunks, client)
    # r122：输出护栏 —— PII 打码放行；系统提示词泄漏整段换掉（那种回答已经不可信）。
    answer = guardrails.guard_output(draft.answer, surface="rag.answer")
    by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
    citations = [RagChunkItem(**by_id[cid]) for cid in draft.citations if cid in by_id]
    return RagAnswerResponse(
        answer=answer.notice if answer.blocked else answer.text,
        citations=citations,
        retrieved_count=len(chunks),
        dropped_citations=draft.dropped_citations,
        mode=retrieved["mode"],
        engine=retrieved["engine"],
        notice=retrieved["notice"],
    )


@router.post(
    "/answer/stream",
    summary="检索增强生成（SSE）：融合模式下透传 NexusFlow 的流式回答",
)
async def rag_answer_stream(payload: RagAnswerRequest, request: Request) -> StreamingResponse:
    """AI SDK v1 事件流；只在融合模式可用（本地生成没有流式实现，返回 501）。"""
    settings = get_settings()
    access = nf_auth.token_from_request(request) if settings.nexusflow_enabled else ""
    if not (settings.nexusflow_enabled and access):
        raise AppError(NOT_IMPLEMENTED, "流式问答仅在融合模式下可用", status=501)
    checked = guardrails.guard_input(payload.query, surface="rag.answer")
    if checked.blocked:
        raise AppError(GUARDRAIL_BLOCKED, checked.notice, status=422)
    encoder = ai_sdk.StreamEncoder()

    async def events():
        for chunk in encoder.start():
            yield chunk
        try:
            async for event in nexusflow.chat_stream_events(
                access, message=checked.text, kb_id=_NF_TUTORIAL_KB, top_k=payload.top_k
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
            for chunk in encoder.encode({"type": "error", "message": exc.message}):
                yield chunk
        for chunk in encoder.finish():
            yield chunk

    return StreamingResponse(
        events(), media_type="text/event-stream", headers=ai_sdk.headers()
    )


@router.post(
    "/feedback",
    response_model=RagFeedbackResult,
    summary="对检索结果点赞 / 点踩（同查询同 chunk 只保留最新一票）",
)
async def rag_feedback(
    payload: RagFeedbackRequest, request: Request
) -> RagFeedbackResult:
    """r103：反馈是**个人排序信号**——投票立即参与该用户后续同 query 的排序加权。

    chunk 必须真实存在（索引重建过一次的旧 id 会 404）：不让反馈落到不存在的材料上，
    否则「被踩最多的 chunk」看板会掺进幽灵行。

    融合模式下带上检索 `trace_id` 时，同时把同一票回写 NexusFlow `/v1/feedback`
    （幂等键即 trace）：后厂据此做强排与评测。回写失败只记日志，不影响本地投票结果。
    """
    chunk_id = payload.chunk_id.strip()
    # 融合模式下 chunk 由 NexusFlow 产生，本地索引里没有对应行；此时仍允许落本地
    # 个人反馈（不因「查不到本地 chunk」把用户拦成 404）。关闭融合时保持原有严格校验。
    if not get_settings().nexusflow_enabled and not repository.rag_fetch_chunks([chunk_id]):
        raise AppError(NOT_FOUND, "这条材料不存在或索引已重建，请刷新后重试", status=404)
    result = RagFeedbackResult(
        **repository.rag_feedback_upsert(
            query=payload.query.strip(),
            chunk_id=chunk_id,
            verdict=payload.verdict,
            surface=payload.surface,
        )
    )
    trace_id = payload.trace_id.strip()
    if trace_id and get_settings().nexusflow_enabled:
        token = nf_auth.token_from_request(request)
        if token:
            try:
                await nexusflow.feedback(
                    token,
                    trace_id=trace_id,
                    rating=1 if payload.verdict == "up" else -1,
                    query=payload.query.strip(),
                    chunk_id=chunk_id,
                    surface=payload.surface,
                )
            except AppError as exc:
                # 后厂反馈是增强信号：失败不回滚本地票，也不把投票接口打成错误。
                logger.warning("rag.feedback.forward_failed code=%s", exc.code)
    return result


@router.get(
    "/feedback/summary",
    response_model=RagFeedbackSummary,
    summary="反馈看板：总票数 + 被踩最多的 chunk（评测挖掘入口）",
)
def rag_feedback_summary() -> RagFeedbackSummary:
    return RagFeedbackSummary(**repository.rag_feedback_summary())
