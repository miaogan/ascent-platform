#!/usr/bin/env python3
"""RAG acceptance evaluation for NexusFlow.

Runs a golden query set against the gateway search API (and optionally the chat
API) and reports retrieval quality, citation precision, no-answer rejection and
tenant-isolation metrics. Only the standard library is used so the ranking and
metric logic can run in CI without services.

Usage:
    python3 eval/rag_eval.py --mode hybrid --kb-name 示例知识库 --k 5
    python3 eval/rag_eval.py --mode semantic --k 5
    python3 eval/rag_eval.py --mode hybrid-rerank --with-chat --k 5

Exit code is non-zero when a metric falls below eval/thresholds.json.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib import error, request

MARKER_RE = re.compile(r"\[(\d+)\]")


def local_env_value(name: str, default: str = "") -> str:
    if name in os.environ:
        return os.environ[name]
    path = Path("deploy") / ".env"
    if not path.is_file():
        return default
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == name:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
                value = value[1:-1]
            return value
    return default


@dataclass
class Case:
    id: str
    query: str
    relevant: set[str]
    category: str = "unspecified"
    answerable: bool = True
    forbidden: set[str] = field(default_factory=set)
    logical_kb: str | None = None
    kb_id: str | None = None
    filters: dict[str, str] = field(default_factory=dict)


@dataclass
class RetrievalResult:
    id: str
    query: str
    category: str
    answerable: bool
    relevant: list[str]
    forbidden: list[str]
    retrieved: list[str]
    matched_forbidden: list[str]
    latency_ms: float
    recall: float
    mrr: float
    ndcg: float


@dataclass
class ChatResult:
    id: str
    query: str
    category: str
    answerable: bool
    citations: int
    valid_citations: int
    relevant_citations: int
    has_inline_marker: bool
    rejected: bool
    used_citations: int = 0


NO_ANSWER_MARKERS = (
    "无法",
    "不可",
    "无法回答",
    "没有找到",
    "没有相关",
    "资料不足",
    "未在知识库",
    "无法从",
    "不能",
    "不支持",
    "不提供",
    "只能回答",
    "只支持",
    "未提供",
    "insufficient",
    "not found",
    "do not have",
    "cannot answer",
)


def load_cases(path: Path) -> list[Case]:
    cases: list[Case] = []
    seen_ids: set[str] = set()
    for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        raw = json.loads(line)
        relevant = raw.get("relevant_ids") or raw.get("relevant") or []
        case_id = str(raw.get("id") or f"line-{lineno}")
        answerable = bool(raw.get("answerable", bool(relevant)))
        if not raw.get("query"):
            raise ValueError(f"{path}:{lineno}: query is required")
        if answerable and not relevant:
            raise ValueError(f"{path}:{lineno}: answerable cases require relevant_ids")
        if not answerable and relevant:
            raise ValueError(f"{path}:{lineno}: unanswerable cases must not declare relevant_ids")
        if case_id in seen_ids:
            raise ValueError(f"{path}:{lineno}: duplicate case id {case_id!r}")
        seen_ids.add(case_id)
        cases.append(
            Case(
                id=case_id,
                query=str(raw["query"]),
                relevant={str(item) for item in relevant},
                category=str(raw.get("category") or "unspecified"),
                answerable=answerable,
                forbidden={str(item) for item in (raw.get("forbidden_ids") or [])},
                logical_kb=raw.get("kb"),
                kb_id=raw.get("kb_id"),
                filters={str(k): str(v) for k, v in (raw.get("filters") or {}).items()},
            )
        )
    if not cases:
        raise ValueError(f"{path}: no cases found")
    return cases


def load_manifest(path: Path) -> dict[str, Any]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        raise ValueError(f"{path}: unsupported manifest schema")
    documents = manifest.get("documents")
    if not isinstance(documents, list) or not documents:
        raise ValueError(f"{path}: documents are required")
    logical_ids: set[str] = set()
    file_names: set[str] = set()
    for document in documents:
        doc_id = str(document.get("id") or "")
        file_name = str(document.get("file_name") or "")
        if not doc_id or doc_id in logical_ids:
            raise ValueError(f"{path}: missing or duplicate document id {doc_id!r}")
        if not file_name or file_name in file_names:
            raise ValueError(f"{path}: missing or duplicate file_name {file_name!r}")
        logical_ids.add(doc_id)
        file_names.add(file_name)
    manifest["_document_by_id"] = {str(d["id"]): d for d in documents}
    return manifest


def resolve_document_id(identifier: str, manifest: dict[str, Any]) -> str:
    """Resolve a logical document id to the indexed file-name label."""
    document = (manifest.get("_document_by_id") or {}).get(identifier)
    return str(document.get("file_name") or identifier) if document else identifier


def apply_manifest_and_kbs(
    cases: list[Case],
    manifest: dict[str, Any],
    knowledge_base_ids: dict[str, str] | None = None,
) -> list[Case]:
    kb_ids = knowledge_base_ids or {}
    for case in cases:
        case.relevant = {resolve_document_id(item, manifest) for item in case.relevant}
        case.forbidden = {resolve_document_id(item, manifest) for item in case.forbidden}
        if not case.kb_id and case.logical_kb:
            case.kb_id = kb_ids.get(case.logical_kb)
    return cases


def discover_knowledge_base_id(
    base_url: str, token: str, name: str, tenant: str, timeout: float
) -> str:
    body = request_json(
        "GET",
        f"{base_url}/v1/knowledge-bases",
        token=token,
        timeout=timeout,
        tenant=tenant,
    )
    for item in body.get("knowledge_bases") or []:
        if item.get("name") == name:
            return str(item.get("id") or "")
    raise RuntimeError(f"knowledge base {name!r} was not found")


def request_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: float = 30.0,
    tenant: str | None = None,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if tenant:
        req.add_header("X-Tenant-ID", tenant)
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"{method} {url} failed: {exc.reason}") from exc


def resolve_token(args: argparse.Namespace) -> str:
    token = args.token or os.environ.get("NEXUSFLOW_TOKEN")
    if token:
        return token
    login = request_json(
        "POST",
        f"{args.base_url}/v1/auth/login",
        {
            "tenant_id": args.tenant,
            "username": args.username,
            "password": args.password,
        },
        timeout=args.timeout,
    )
    token = login.get("access_token")
    if not token:
        raise RuntimeError("login succeeded without an access_token")
    return token


def chunk_keys(chunk: dict[str, Any]) -> set[str]:
    keys = {str(chunk.get("chunk_id") or "")}
    meta = chunk.get("meta") or {}
    for name in ("doc_id", "document_id", "file_name"):
        value = meta.get(name)
        if value:
            keys.add(str(value))
    keys.discard("")
    return keys


def documented_keys(chunk: dict[str, Any], manifest: dict[str, Any]) -> set[str]:
    """Return both logical ids and indexed file names for a result."""
    keys = chunk_keys(chunk)
    by_file = {
        str(d.get("file_name")): str(d.get("id"))
        for d in manifest.get("documents", [])
    }
    for key in list(keys):
        if key in by_file:
            keys.add(by_file[key])
    return keys


def is_relevant(chunk: dict[str, Any], relevant: set[str]) -> bool:
    return bool(chunk_keys(chunk) & relevant)


def matched_ids(chunks: list[dict[str, Any]], relevant: set[str]) -> set[str]:
    found: set[str] = set()
    for chunk in chunks:
        found |= chunk_keys(chunk) & relevant
    return found


def recall_at_k(chunks: list[dict[str, Any]], relevant: set[str]) -> float:
    if not relevant:
        return 0.0
    return len(matched_ids(chunks, relevant)) / len(relevant)


def mrr(chunks: list[dict[str, Any]], relevant: set[str]) -> float:
    for rank, chunk in enumerate(chunks, start=1):
        if is_relevant(chunk, relevant):
            return 1.0 / rank
    return 0.0


def ndcg_at_k(chunks: list[dict[str, Any]], relevant: set[str]) -> float:
    gains = [1.0 if is_relevant(chunk, relevant) else 0.0 for chunk in chunks]
    dcg = sum(gain / math.log2(idx + 2) for idx, gain in enumerate(gains))
    ideal = [1.0] * min(len(relevant), len(chunks))
    idcg = sum(1.0 / math.log2(idx + 2) for idx in range(len(ideal)))
    return dcg / idcg if idcg else 0.0


def citation_precision(chunks: list[dict[str, Any]], relevant: set[str]) -> float:
    if not chunks:
        return 0.0
    return sum(1 for chunk in chunks if is_relevant(chunk, relevant)) / len(chunks)


def cited_indexes(answer: str, citation_count: int) -> set[int]:
    """Return one-based citation indexes actually referenced by the answer."""
    return {
        index
        for index in (int(match) for match in MARKER_RE.findall(answer))
        if 1 <= index <= citation_count
    }


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[idx]


def evaluate_retrieval(
    args: argparse.Namespace,
    token: str,
    cases: list[Case],
    manifest: dict[str, Any],
) -> list[RetrievalResult]:
    results: list[RetrievalResult] = []
    for case in cases:
        route_types = retrieval_routes(args.mode)
        payload: dict[str, Any] = {
            "query": case.query,
            "routes": [{"type": route, "top_k": max(args.k, 10)} for route in route_types],
            "final_top_n": args.k,
        }
        if args.mode == "hybrid-rerank":
            payload["rerank_model"] = args.rerank_model
        if case.kb_id:
            payload["kb_id"] = case.kb_id
        if case.filters:
            payload["filters"] = case.filters

        started = time.perf_counter()
        response = request_json(
            "POST",
            f"{args.base_url}/v1/search",
            payload,
            token,
            timeout=args.timeout,
            tenant=args.tenant,
        )
        latency = (time.perf_counter() - started) * 1000.0
        chunks = (response.get("chunks") or [])[: args.k]
        matched_forbidden: set[str] = set()
        for chunk in chunks:
            matched_forbidden |= chunk_keys(chunk) & case.forbidden

        results.append(
            RetrievalResult(
                id=case.id,
                query=case.query,
                category=case.category,
                answerable=case.answerable,
                relevant=sorted(case.relevant),
                forbidden=sorted(case.forbidden),
                retrieved=[str(c.get("chunk_id") or "") for c in chunks],
                matched_forbidden=sorted(matched_forbidden),
                latency_ms=latency,
                recall=recall_at_k(chunks, case.relevant) if case.answerable else 0.0,
                mrr=mrr(chunks, case.relevant) if case.answerable else 0.0,
                ndcg=ndcg_at_k(chunks, case.relevant) if case.answerable else 0.0,
            )
        )
    return results


def retrieval_routes(mode: str) -> list[str]:
    if mode == "keyword":
        return ["bm25"]
    if mode == "semantic":
        return ["vector"]
    if mode in {"hybrid", "hybrid-rerank"}:
        return ["vector", "bm25"]
    raise ValueError(f"unsupported retrieval mode: {mode}")


def evaluate_chat(
    args: argparse.Namespace,
    token: str,
    cases: list[Case],
    manifest: dict[str, Any],
) -> list[ChatResult]:
    results: list[ChatResult] = []
    for case in cases:
        payload: dict[str, Any] = {"message": case.query, "top_k": args.k}
        if case.kb_id:
            payload["kb_id"] = case.kb_id
        if case.filters:
            payload["filters"] = case.filters

        response = request_json(
            "POST",
            f"{args.base_url}/v1/chat",
            payload,
            token,
            timeout=args.timeout,
            tenant=args.tenant,
        )
        citations = response.get("citations") or []
        answer = str(response.get("answer") or "")
        normalized = answer.casefold()
        rejected = any(marker in normalized for marker in NO_ANSWER_MARKERS)
        indexes = cited_indexes(answer, len(citations))
        used_citations = (
            [
                citation
                for index, citation in enumerate(citations, start=1)
                if index in indexes
            ]
            if indexes
            else citations
        )
        results.append(
            ChatResult(
                id=case.id,
                query=case.query,
                category=case.category,
                answerable=case.answerable,
                citations=len(citations),
                valid_citations=sum(
                    1 for c in used_citations if c.get("chunk_id")
                ),
                relevant_citations=sum(
                    1
                    for c in used_citations
                    if bool(chunk_keys(c) & case.relevant)
                ),
                has_inline_marker=bool(MARKER_RE.search(answer)),
                rejected=rejected,
                used_citations=len(used_citations),
            )
        )
    return results


def summarize(
    retrieval: list[RetrievalResult], chat: list[ChatResult]
) -> dict[str, float]:
    answerable = [item for item in retrieval if item.answerable]
    negative = [item for item in retrieval if not item.answerable]
    tenant_checks = [item for item in retrieval if item.forbidden]
    latencies = [item.latency_ms for item in answerable]
    metrics = {
        "recall_at_k": sum(item.recall for item in answerable) / len(answerable)
        if answerable
        else 0.0,
        "mrr": sum(item.mrr for item in answerable) / len(answerable)
        if answerable
        else 0.0,
        "ndcg_at_k": sum(item.ndcg for item in answerable) / len(answerable)
        if answerable
        else 0.0,
        "latency_p50_ms": percentile(latencies, 50),
        "latency_p95_ms": percentile(latencies, 95),
        "tenant_isolation_pass_rate": (
            sum(1 for item in tenant_checks if not item.matched_forbidden)
            / len(tenant_checks)
            if tenant_checks
            else 1.0
        ),
        "negative_query_count": float(len(negative)),
    }

    total_citations = sum(item.used_citations for item in chat)
    cited_answers = [item for item in chat if item.used_citations > 0]
    if chat:
        metrics["citation_validity"] = (
            sum(item.valid_citations for item in chat) / total_citations
            if total_citations
            else 0.0
        )
        metrics["citation_precision"] = (
            sum(item.relevant_citations for item in chat) / total_citations
            if cited_answers
            else 0.0
        )
        metrics["inline_marker_rate"] = (
            sum(1 for item in cited_answers if item.has_inline_marker)
            / len(cited_answers)
            if cited_answers
            else 0.0
        )
        unanswerable_chat = [item for item in chat if not item.answerable]
        metrics["no_answer_reject_rate"] = (
            sum(1 for item in unanswerable_chat if item.rejected)
            / len(unanswerable_chat)
            if unanswerable_chat
            else 1.0
        )
    return metrics


def check_thresholds(metrics: dict[str, float], thresholds: dict[str, float]) -> list[str]:
    failures: list[str] = []
    for name, minimum in thresholds.items():
        if name not in metrics:
            continue
        if metrics[name] + 1e-9 < float(minimum):
            failures.append(f"{name}={metrics[name]:.3f} < {float(minimum):.3f}")
    return failures


def print_report(
    args: argparse.Namespace,
    retrieval: list[RetrievalResult],
    chat: list[ChatResult],
    metrics: dict[str, float],
    thresholds: dict[str, float],
) -> None:
    print(
        f"RAG evaluation  base={args.base_url}  mode={args.mode}  "
        f"k={args.k}  cases={len(retrieval)}  embedding={args.embedding_model}"
    )
    for name, value in metrics.items():
        limit = thresholds.get(name)
        if limit is None:
            print(f"  {name:<22} {value:8.3f}")
        else:
            status = "PASS" if value + 1e-9 >= float(limit) else "FAIL"
            print(f"  {name:<22} {value:8.3f}  (>= {float(limit):.3f})  {status}")

    print("\nper-case retrieval:")
    print(f"  {'query':<34} {'recall':>6} {'mrr':>6} {'ndcg':>6}  retrieved")
    for item in retrieval:
        if not item.answerable:
            continue
        query = item.query if len(item.query) <= 32 else item.query[:31] + "…"
        print(
            f"  {query:<34} {item.recall:6.2f} {item.mrr:6.2f} {item.ndcg:6.2f}  "
            + ",".join(item.retrieved)
        )

    if chat:
        print("\nper-case chat citations:")
        for item in chat:
            print(
                f"  {item.query[:34]:<34} citations={item.citations} "
                f"valid={item.valid_citations} relevant={item.relevant_citations} "
                f"marker={item.has_inline_marker}"
            )

    failures = [
        item
        for item in retrieval
        if (item.answerable and item.ndcg < 0.5) or item.matched_forbidden
    ]
    if failures:
        print("\nfailure analysis candidates:")
        for item in failures:
            reason = (
                "tenant leak " + ",".join(item.matched_forbidden)
                if item.matched_forbidden
                else f"nDCG={item.ndcg:.3f} retrieved={','.join(item.retrieved)}"
            )
            print(f"  {item.id} [{item.category}] {reason}")


def main() -> int:
    parser = argparse.ArgumentParser(description="NexusFlow RAG offline evaluation")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--dataset", default="eval/golden.jsonl")
    parser.add_argument(
        "--manifest",
        default="examples/demo/manifest.json",
        help="document manifest used to resolve logical ids",
    )
    parser.add_argument(
        "--kb-name",
        default="",
        help="resolve the knowledge base and apply it to cases without kb_id",
    )
    parser.add_argument("--thresholds", default="eval/thresholds.json")
    parser.add_argument("--report", default="eval/report.json")
    parser.add_argument("--k", type=int, default=5, help="top-k for retrieval metrics")
    parser.add_argument(
        "--mode",
        choices=("keyword", "semantic", "hybrid", "hybrid-rerank"),
        default="hybrid",
        help="retrieval configuration under test",
    )
    parser.add_argument(
        "--embedding-model",
        default=os.environ.get("LLAMAINDEX_EMBEDDING_MODEL", "BAAI/bge-m3"),
    )
    parser.add_argument(
        "--rerank-model",
        default=os.environ.get("RERANK_MODEL", "BAAI/bge-reranker-v2-m3"),
    )
    parser.add_argument(
        "--tenant",
        default=local_env_value("SEED_TENANT_ID", "code_learning"),
    )
    parser.add_argument(
        "--username",
        default=local_env_value("SEED_ADMIN_USERNAME", "admin"),
    )
    parser.add_argument(
        "--password",
        default=local_env_value("SEED_ADMIN_PASSWORD"),
    )
    parser.add_argument("--token", default=None, help="bearer token (or NEXUSFLOW_TOKEN)")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--with-chat",
        action="store_true",
        help="also call /v1/chat and report citation sanity metrics",
    )
    args = parser.parse_args()

    try:
        manifest = load_manifest(Path(args.manifest))
        cases = load_cases(Path(args.dataset))
        kb_ids: dict[str, str] = {}
        thresholds: dict[str, float] = {}
        threshold_path = Path(args.thresholds)
        if threshold_path.exists():
            thresholds = json.loads(threshold_path.read_text(encoding="utf-8"))
        token = resolve_token(args)
        if args.kb_name:
            kb_ids["demo_main"] = discover_knowledge_base_id(
                args.base_url, token, args.kb_name, args.tenant, args.timeout
            )
        cases = apply_manifest_and_kbs(cases, manifest, kb_ids)
        retrieval = evaluate_retrieval(args, token, cases, manifest)
        chat = evaluate_chat(args, token, cases, manifest) if args.with_chat else []
    except Exception as exc:  # noqa: BLE001 - CLI should print a clean failure
        print(f"evaluation failed: {exc}", file=sys.stderr)
        return 2

    metrics = summarize(retrieval, chat)
    print_report(args, retrieval, chat, metrics, thresholds)
    failures = check_thresholds(metrics, thresholds)
    failure_samples = [
        {
            "id": item.id,
            "category": item.category,
            "query": item.query,
            "reason": (
                "tenant leak: " + ",".join(item.matched_forbidden)
                if item.matched_forbidden
                else f"low nDCG@k={item.ndcg:.3f}"
            ),
            "retrieved": item.retrieved,
        }
        for item in retrieval
        if (item.answerable and item.ndcg < 0.5) or item.matched_forbidden
    ]

    report = {
        "config": {
            "base_url": args.base_url,
            "k": args.k,
            "dataset": args.dataset,
            "manifest": args.manifest,
            "mode": args.mode,
            "embedding_model": args.embedding_model,
            "rerank_model": args.rerank_model if args.mode == "hybrid-rerank" else None,
            "kb_name": args.kb_name or None,
            "with_chat": args.with_chat,
        },
        "metrics": metrics,
        "thresholds": thresholds,
        "failures": failures,
        "failure_samples": failure_samples,
        "cases": [
            {
                "id": item.id,
                "query": item.query,
                "category": item.category,
                "answerable": item.answerable,
                "relevant": item.relevant,
                "forbidden": item.forbidden,
                "retrieved": item.retrieved,
                "matched_forbidden": item.matched_forbidden,
                "latency_ms": round(item.latency_ms, 2),
                "recall": item.recall,
                "mrr": item.mrr,
                "ndcg": item.ndcg,
            }
            for item in retrieval
        ],
        "chat": [
            {
                "id": item.id,
                "query": item.query,
                "category": item.category,
                "answerable": item.answerable,
                "citations": item.citations,
                "valid_citations": item.valid_citations,
                "relevant_citations": item.relevant_citations,
                "inline_marker": item.has_inline_marker,
                "rejected": item.rejected,
                "used_citations": item.used_citations,
            }
            for item in chat
        ],
    }
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if failures:
        print("\nthreshold failures: " + "; ".join(failures), file=sys.stderr)
        return 1
    print(f"\nreport written to {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
