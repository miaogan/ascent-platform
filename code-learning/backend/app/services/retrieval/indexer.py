"""r100 RAG 索引构建：题库全量重建 + 教程小节整份摄取。

两种写入都走**全量替换**语义（`rag_write_chunks(replace_kind=...)`）：
- 题库行可能被 `question_merge` / 国子监 adopt 改写，增量 diff 的正确性依赖
  「主键永不复用」这一并不成立的前提；全量替换让索引与题库强一致。
- 教程正文只在前端（`content/tutorials/`），摄取端点收到的就是整份语料，
  天然适合整份替换，也顺带消灭了「换 embedding 模型后新旧向量混排」的问题
  ——不同向量空间不可比，混排的余弦排序是噪声。

`content_sha = sha256(embedder + NUL + content)`：换 embedding 模型自然失效，
同模型下同内容则逐字节稳定，供评测与排障对账。
"""

# UNSUPPORTED compatibility implementation. Fused Ascent never builds local indexes.
from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

from app.core import repository
from app.core.config import get_settings
from app.core.db import rag_embedding_mode
from app.core.errors import AI_UNAVAILABLE, AppError, capability_unavailable
from app.services.retrieval import tutorial_seed
from app.services.retrieval.chunking import split_tutorial_blocks
from app.services.retrieval.embeddings import EmbedderRuntime, resolve_embedder
from app.services.retrieval.vector_backends import resolve_vector_store

logger = logging.getLogger("app.rag.indexer")

#: 单个 chunk 的正文上限：题目 prompt + explanation 实测最长 ≈2k 字符，
#: 教程小节可能更长；截断保证 embedding 输入与检索回显的尺寸有界。
MAX_CHUNK_CHARS = 4000

#: 题库 chunk 的 title 口径：`方向 · 二级方向`（difficulty 不进 title，
#: 避免同一难度词在向量里形成伪语义）。
def _question_title(row: dict[str, Any]) -> str:
    parts = [str(row["direction"] or "").strip()]
    sub = str(row.get("sub_direction") or "").strip()
    if sub:
        parts.append(sub)
    return " · ".join(part for part in parts if part)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def content_sha(content: str, embedder_name: str) -> str:
    """内容指纹：embedder 名进哈希——换模型即换指纹，天然标记「该向量已过期」。"""
    digest = hashlib.sha256()
    digest.update(embedder_name.encode("utf-8"))
    digest.update(b"\x00")
    digest.update(content.encode("utf-8"))
    return digest.hexdigest()


def _runtime_or_raise(runtime: EmbedderRuntime | None) -> EmbedderRuntime:
    current = runtime or resolve_embedder()
    if not current.ready:
        raise AppError(AI_UNAVAILABLE, current.reason or "embedding 未配置", retryable=False)
    return current


def _embed_all(runtime: EmbedderRuntime, texts: list[str]) -> list[list[float]]:
    """批量 embedding + 维度断言：错维向量一旦落库，余弦排序会变成噪声排序。"""
    vectors = runtime.embedder.embed(texts)
    for vector in vectors:
        if len(vector) != runtime.dim:
            raise AppError(
                AI_UNAVAILABLE,
                "embedding 返回维度 "
                + str(len(vector))
                + " 与配置 AI_EMBED_DIM="
                + str(runtime.dim)
                + " 不一致，请对齐后重建索引",
                retryable=False,
            )
    return vectors


def _question_chunk_rows(runtime: EmbedderRuntime) -> list[dict[str, Any]]:
    """题库 → chunk 行（answer 刻意不进索引：与检索/练习的答案口径一致，永不外泄）。"""
    rows = repository.question_chunk_rows()
    built: list[dict[str, Any]] = []
    contents: list[str] = []
    seen: set[str] = set()
    for row in rows:
        # 题库允许历史脏数据存在重复 id 行（生产实测 64 对，ctid 显示是早期迁移重复导入，
        # 内容完全相同）。chunk 以 `question:<id>` 为主键，重复会让「写入条数」虚高、
        # 而库里按唯一约束只留一行 —— 这里显式去重（先到先得），并如实记 warning，
        # 避免出现「written 1348 / stored 1284」这种对不上的数字。
        question_id = str(row["id"])
        if question_id in seen:
            logger.warning("rag.indexer.duplicate_question id=%s skipped", question_id)
            continue
        seen.add(question_id)
        prompt = str(row["prompt"] or "").strip()
        explanation = str(row["explanation"] or "").strip()
        content = (prompt + "\n\n" + explanation).strip()[:MAX_CHUNK_CHARS]
        if not content:
            continue
        built.append(
            {
                "id": "question:" + str(row["id"]),
                "kind": "question",
                "ref_id": str(row["id"]),
                "section_id": "",
                "title": _question_title(row),
                "content": content,
                "embedder": runtime.name,
            }
        )
        contents.append(content)
    vectors = _embed_all(runtime, contents)
    stamp = _now_iso()
    for chunk, vector in zip(built, vectors, strict=True):
        chunk["content_sha"] = content_sha(chunk["content"], runtime.name)
        chunk["created_at"] = stamp
        chunk["embedding"] = vector
    return built


def _store_or_raise() -> Any:
    """向量后端就绪检查：`resolve_vector_store` 永不 raise，这里把未就绪折成中文 503。

    索引构建是**写**路径：用户点了「重建索引」就该知道为什么没写成，而不是静默失败。
    """
    handle = resolve_vector_store()
    if handle.store is None or not handle.ready:
        raise AppError(
            AI_UNAVAILABLE, handle.reason or "向量后端未就绪，请检查 VECTOR_MODE 配置", retryable=False
        )
    return handle.store


def rebuild_question_index(runtime: EmbedderRuntime | None = None) -> dict[str, Any]:
    """题库索引全量替换 + 索引状态原子更新。返回摘要（HTTP 层直接投影）。"""
    if get_settings().nexusflow_enabled:
        raise capability_unavailable("RAG 索引重建", "索引由 NexusFlow 统一管理")
    current = _runtime_or_raise(runtime)
    mode = rag_embedding_mode()
    if mode == "missing":
        raise AppError(
            AI_UNAVAILABLE, "RAG 表结构未初始化，请先重启服务执行 init_db", retryable=False
        )
    rows = _question_chunk_rows(current)
    # r117：写入统一走向量后端 —— 元数据行落业务库（事务化），派生索引（faiss 文件 /
    # milvus collection）随后写；pgvector / sqlite 档与 r100 行为完全一致。
    written = _store_or_raise().write(
        rows, kind="question", embedder=current.name, dim=current.dim
    )
    repository.rag_state_put(
        current.name, current.dim, repository.rag_chunk_counts()["total"], _now_iso()
    )
    summary = index_status()
    summary["written"] = written
    return summary


def ingest_tutorial_chunks(
    items: list[dict[str, Any]], runtime: EmbedderRuntime | None = None
) -> dict[str, Any]:
    """教程小节整份替换：`items` 是前端组装的**整份**语料（章节 + 小节 + 标题 + 正文）。

    语义上这是「重建 tutorial 索引」而不是「追加」——少推一节不会报错，但那一节
    的旧 chunk 会被删掉（整份替换）。前端契约因此必须是全量推送。
    """
    if get_settings().nexusflow_enabled:
        raise capability_unavailable("教程索引摄取", "索引由 NexusFlow 统一管理")
    current = _runtime_or_raise(runtime)
    if rag_embedding_mode() == "missing":
        raise AppError(
            AI_UNAVAILABLE, "RAG 表结构未初始化，请先重启服务执行 init_db", retryable=False
        )
    contents: list[str] = []
    built: list[dict[str, Any]] = []
    for item in items:
        chapter_id = str(item.get("chapter_id") or "").strip()
        if not chapter_id:
            continue
        title = str(item.get("title") or "").strip()[:200]
        base_section = str(item.get("section_id") or "").strip()
        # r103：结构化 block 优先（按类型切分）；旧客户端只有 content 时退回整段一个 chunk。
        blocks = item.get("blocks") or []
        if blocks:
            pieces = split_tutorial_blocks(blocks)
        else:
            content = str(item.get("content") or "").strip()
            pieces = [content] if content else []
        for index, piece in enumerate(pieces):
            text = (title + "\n" + piece).strip() if title else piece.strip()
            text = text[:MAX_CHUNK_CHARS]
            if not text:
                continue
            # 小节被切成多片时，`section_id` 加 `#n` 后缀保证唯一（锚点仍是前半段）。
            section_id = (
                base_section
                if len(pieces) == 1
                else (base_section or "sec") + "#" + str(index + 1)
            )
            built.append(
                {
                    "id": "tutorial:" + chapter_id + ":" + section_id,
                    "kind": "tutorial",
                    "ref_id": chapter_id,
                    "section_id": section_id,
                    "title": title,
                    "content": text,
                    "embedder": current.name,
                }
            )
            contents.append(text)
    vectors = _embed_all(current, contents)
    stamp = _now_iso()
    for chunk, vector in zip(built, vectors, strict=True):
        chunk["content_sha"] = content_sha(chunk["content"], current.name)
        chunk["created_at"] = stamp
        chunk["embedding"] = vector
    written = _store_or_raise().write(
        built, kind="tutorial", embedder=current.name, dim=current.dim
    )
    repository.rag_state_put(
        current.name, current.dim, repository.rag_chunk_counts()["total"], _now_iso()
    )
    summary = index_status()
    summary["written"] = written
    return summary


def index_status() -> dict[str, Any]:
    if get_settings().nexusflow_enabled:
        return {
            "built": False,
            "embedder": "nexusflow",
            "dim": 0,
            "engine": "nexusflow",
            "vector_mode": "nexusflow",
            "vector_engine": "qdrant",
            "vector_notice": "检索由 NexusFlow / LlamaIndex / Qdrant 提供",
            "chunk_count": 0,
            "question_chunks": 0,
            "tutorial_chunks": 0,
            "built_at": "",
            "stale": False,
            "embedder_kind": "nexusflow",
            "notice": "RAG 索引由 NexusFlow 统一管理",
        }
    """RAG 索引状态快照（只读）：status / rebuild / ingest 三处共用同一口径。"""
    runtime = resolve_embedder()
    state = repository.rag_state_get()
    counts = repository.rag_chunk_counts()
    breakdown = repository.rag_embedder_breakdown()
    stale = any(name and name != runtime.name for name in breakdown)
    notice = ""
    if state is None and counts["total"] > 0:
        notice = "索引状态缺失（chunk 行存在但没有构建记录），请重建索引"
    elif state is None:
        notice = "RAG 索引尚未构建：先重建题库索引，再从学堂页推送教程正文"
    elif stale:
        notice = "部分索引与当前 embedding 配置不一致，请重建索引"
    # r117：向量后端是派生索引，对账结论单独报告 ——「元数据齐了但 faiss 文件没跟上」
    # 这种状态，旧口径（只看 rag_state）会误报健康。
    handle = resolve_vector_store()
    vector_notice = ""
    if handle.store is not None and handle.ready:
        vector_notice = handle.store.notice(embedder=runtime.name, dim=runtime.dim)
    elif handle.reason:
        vector_notice = handle.reason
    # r140：`built` 必须同时看派生索引健康——faiss 文件缺失 / 后端未就绪时，旧的
    # 「state 有记录就算已构建」会让考工页显示「已构建」而检索页报「未构建」，自相矛盾。
    # 直接探测题库向量是否可检索（不是从 notice 反推：只有教程索引时 notice 可能为空）。
    question_ready = (
        handle.store is not None
        and handle.ready
        and handle.store.has_kind("question", embedder=runtime.name, dim=runtime.dim)
    )
    if handle.store is not None and handle.ready and not vector_notice and not question_ready:
        vector_notice = f"题库向量索引尚未构建（{handle.mode}），请在考工页重建题库索引"
    healthy_vectors = handle.store is not None and handle.ready and not vector_notice
    return {
        "built": (state is not None or counts["total"] > 0) and healthy_vectors,
        "embedder": runtime.name,
        "dim": runtime.dim,
        "engine": rag_embedding_mode(),
        "vector_mode": handle.mode,
        "vector_engine": handle.engine,
        "vector_notice": vector_notice,
        "chunk_count": counts["total"],
        "question_chunks": counts.get("question", 0),
        "tutorial_chunks": counts.get("tutorial", 0),
        "built_at": (state or {}).get("built_at", ""),
        "stale": stale,
        "embedder_kind": runtime.kind,
        "notice": notice,
    }


def ensure_question_indexed(runtime: EmbedderRuntime | None = None) -> dict[str, Any] | None:
    """启动时补齐题库索引：**只在题库向量不可检索时**重建（幂等、不覆盖已有索引）。

    r140：内网部署最常见的半构建状态是「教程 seed 已建 tutorial.faiss，题库索引
    从未重建」——旧的启动链路只补教程，于是检索页报「faiss 索引尚未构建」。这里用
    `store.has_kind('question')` 精确判断（不是 notice 字符串匹配），缺则补建。

    为什么不无条件重建：远程 embedding 下 1334 题要几十秒并消耗配额，每次启动都跑既慢
    又浪费；且题库内容变化有明确的「考工页重建」路径。全量替换语义保证半次写入不会
    留下半份索引。
    """
    if get_settings().nexusflow_enabled:
        return None
    current = runtime or resolve_embedder()
    handle = resolve_vector_store()
    if handle.store is None or not handle.ready:
        logger.warning(
            "rag.question_seed.skipped vector_backend=%s reason=%s",
            handle.mode,
            handle.reason or "未就绪",
        )
        return None
    if handle.store.has_kind("question", embedder=current.name, dim=current.dim):
        return {"skipped": True, "vector_mode": handle.mode, "reason": "题库索引已就绪"}
    logger.info("rag.question_seed.rebuild vector_mode=%s", handle.mode)
    summary = rebuild_question_index(current)
    summary["skipped"] = False
    return summary


def ensure_tutorials_indexed(runtime: EmbedderRuntime | None = None) -> dict[str, Any] | None:
    """启动时补齐教程索引：**只在教程 chunk 为 0 时**灌种子（幂等、不覆盖用户推送）。

    为什么不无条件重灌：远程 embedding 下 165 个小节要几十秒，每次启动都跑既慢又浪费；
    教程内容有变化时走两条明确路径——前端点「推送教程正文」，或删掉 tutorial chunk 后重启。
    `ingest_tutorial_chunks` 本身是「整份替换」，所以「0 条才灌」不会留下半份索引。
    """
    if get_settings().nexusflow_enabled:
        return None
    items = tutorial_seed.load_items()
    if not items:
        return None
    counts = repository.rag_chunk_counts()
    existing = counts.get("tutorial", 0)
    if existing > 0:
        return {
            "skipped": True,
            "tutorial_chunks": existing,
            "chunk_count": counts["total"],
        }
    logger.info("rag.tutorial_seed.ingest items=%d", len(items))
    summary = ingest_tutorial_chunks(items, runtime)
    summary["skipped"] = False
    return summary
