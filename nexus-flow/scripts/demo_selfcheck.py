"""Validate the complete local RAG demo against real services.

The check is intentionally strict: it exercises upload/parse status, real
semantic and BM25 retrieval, hybrid retrieval, (optional) rerank, cited chat,
long-term memory lifecycle, tenant isolation, audit/data availability and a
failure-closed dependency drill. It never substitutes mock results for a live
service and never prints credentials.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "demo"
MANIFEST_PATH = DEMO / "manifest.json"
REPORT_PATH = ROOT / "eval" / "demo_selfcheck.json"
COMPOSE = ["docker", "compose", "--env-file", "deploy/.env", "-f", "deploy/docker-compose.yml"]
RESULTS: list[dict[str, object]] = []


def env_value(key: str, default: str = "") -> str:
    if key in os.environ:
        return os.environ[key]
    path = ROOT / "deploy" / ".env"
    if not path.is_file():
        return default
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
                value = value[1:-1]
            return value
    return default


TENANT = env_value("SEED_TENANT_ID", "code_learning")
ADMIN = env_value("SEED_ADMIN_USERNAME", "admin")
PASSWORD = env_value("SEED_ADMIN_PASSWORD")
OTHER_TENANT = "demo_other"
OTHER_ADMIN = "demo-other-admin"


def record(status: str, name: str, detail: object = "") -> None:
    RESULTS.append({"status": status, "name": name, "detail": detail})
    suffix = f" | {detail}" if detail else ""
    print(f"{status} {name}{suffix}", flush=True)


def check(name: str, ok: bool, detail: object = "") -> bool:
    record("PASS" if ok else "FAIL", name, detail)
    return ok


def request_json(
    method: str,
    url: str,
    payload: dict | list | None = None,
    token: str | None = None,
    timeout: float = 120.0,
) -> tuple[int, object]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except Exception as exc:  # noqa: BLE001 - reported as a failed live check
        return 0, f"{type(exc).__name__}: {exc}"
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw


def error_code(body: object) -> str:
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or "")
    return str(error or "")


def login(base_url: str, tenant_id: str = TENANT) -> str:
    username = OTHER_ADMIN if tenant_id == OTHER_TENANT else ADMIN
    payload = {"username": username, "password": PASSWORD}
    if tenant_id:
        payload["tenant_id"] = tenant_id
    status, body = request_json("POST", f"{base_url}/v1/auth/login", payload, timeout=30)
    token = str(body.get("access_token") or "") if isinstance(body, dict) else ""
    if status != 200 or not token:
        raise RuntimeError(f"admin login failed ({status})")
    return token


def find_kb(base_url: str, token: str, name: str) -> dict:
    status, body = request_json("GET", f"{base_url}/v1/knowledge-bases", token=token)
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"list knowledge bases failed ({status})")
    for item in body.get("knowledge_bases") or []:
        if item.get("name") == name:
            return item
    raise RuntimeError(f"knowledge base not found: {name}")


def search(
    base_url: str,
    token: str,
    kb_id: str,
    query: str,
    routes: list[str],
    *,
    rerank_model: str = "",
) -> tuple[int, object]:
    payload: dict[str, object] = {
        "query": query,
        "kb_id": kb_id,
        "routes": [{"type": route, "top_k": 10} for route in routes],
        "final_top_n": 5,
    }
    if rerank_model:
        payload["rerank_model"] = rerank_model
    return request_json("POST", f"{base_url}/v1/search", payload, token)


def chunk_sources(body: object) -> list[str]:
    if not isinstance(body, dict):
        return []
    sources: list[str] = []
    for chunk in body.get("chunks") or []:
        meta = chunk.get("meta") or {}
        sources.append(str(meta.get("file_name") or meta.get("doc_id") or chunk.get("chunk_id") or ""))
    return sources


def compose(*args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*COMPOSE, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def wait_for_service(service: str, timeout: float = 120.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = compose("ps", "--status", "running", "--services")
        if service in result.stdout.splitlines():
            return True
        time.sleep(2)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("NF_GATEWAY", "http://127.0.0.1:18080"))
    parser.add_argument("--kb-name", default="示例知识库")
    parser.add_argument("--skip-fault-drill", action="store_true")
    parser.add_argument("--skip-memory", action="store_true")
    parser.add_argument("--output", default=str(REPORT_PATH))
    args = parser.parse_args()

    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not PASSWORD:
        print("SEED_ADMIN_PASSWORD is missing from deploy/.env", file=sys.stderr)
        return 2

    try:
        token = login(args.base_url)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    main_kb = find_kb(args.base_url, token, args.kb_name)
    main_kb_id = str(main_kb.get("id") or "")
    check("demo knowledge base exists", bool(main_kb_id), main_kb_id)

    status, tasks_body = request_json(
        "GET",
        f"{args.base_url}/v1/tasks?kb_id={urllib.parse.quote(main_kb_id)}&limit=500",
        token=token,
    )
    tasks = tasks_body.get("tasks") if isinstance(tasks_body, dict) else []
    tasks = tasks or []
    names = {str(item.get("file_name") or "") for item in tasks}
    expected_names = {
        str(doc["file_name"])
        for doc in manifest["documents"]
        if doc.get("tenant") == "primary" and doc.get("knowledge_base") == "demo_main"
    }
    check("manifest documents are present", expected_names.issubset(names), sorted(expected_names - names))
    failed_tasks = [
        str(item.get("file_name") or item.get("task_id"))
        for item in tasks
        if str(item.get("status") or "") == "FAILED"
    ]
    check("all demo tasks parsed and indexed", status == 200 and not failed_tasks, failed_tasks)

    docs = {str(item.get("file_name")): item for item in tasks}
    formats = {
        "09-demo-faq.pdf": "PDF",
        "08-retrieval-metrics.csv": "CSV",
        "10-multihop-scenario.md": "Markdown",
    }
    check(
        "included document classes are present",
        all(name in docs for name in formats),
        {name: name in docs for name in formats},
    )

    query = "当前版本的重排默认超时是多少？"
    vector_status, vector_body = search(args.base_url, token, main_kb_id, query, ["vector"])
    vector_sources = chunk_sources(vector_body)
    check(
        "real semantic retrieval returns the current version",
        vector_status == 200 and any("07-release-retrieval-v2.md" in item for item in vector_sources),
        vector_sources[:5],
    )

    bm25_status, bm25_body = search(args.base_url, token, main_kb_id, query, ["bm25"])
    bm25_sources = chunk_sources(bm25_body)
    check(
        "BM25 baseline returns the current version",
        bm25_status == 200 and any("07-release-retrieval-v2.md" in item for item in bm25_sources),
        bm25_sources[:5],
    )

    hybrid_status, hybrid_body = search(args.base_url, token, main_kb_id, query, ["vector", "bm25"])
    hybrid_sources = chunk_sources(hybrid_body)
    check(
        "hybrid retrieval returns the current version",
        hybrid_status == 200 and any("07-release-retrieval-v2.md" in item for item in hybrid_sources),
        hybrid_sources[:5],
    )

    rerank_model = env_value("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
    rerank_status, rerank_body = search(
        args.base_url,
        token,
        main_kb_id,
        query,
        ["vector", "bm25"],
        rerank_model=rerank_model,
    )
    rerank_sources = chunk_sources(rerank_body)
    check(
        "optional rerank is callable and grounded",
        rerank_status == 200
        and isinstance(rerank_body, dict)
        and rerank_body.get("rerank_applied") is True
        and any("07-release-retrieval-v2.md" in item for item in rerank_sources),
        {"status": rerank_status, "sources": rerank_sources[:5]},
    )

    chat_status, chat_body = request_json(
        "POST",
        f"{args.base_url}/v1/chat",
        {"message": query, "kb_id": main_kb_id, "top_k": 5},
        token,
        timeout=180,
    )
    citations = chat_body.get("citations") if isinstance(chat_body, dict) else []
    citations = citations or []
    citation_file_names = {
        str((item.get("meta") or {}).get("file_name") or "")
        for item in citations
    }
    check(
        "RAG answer carries source-consistent citations",
        chat_status == 200
        and bool(citations)
        and all(str(item.get("chunk_id") or "") and str(item.get("content") or "") for item in citations)
        and "07-release-retrieval-v2.md" in citation_file_names,
        {
            "status": chat_status,
            "trace_id": chat_body.get("trace_id") if isinstance(chat_body, dict) else "",
            "citations": len(citations),
            "sources": sorted(citation_file_names),
        },
    )

    no_answer_status, no_answer_body = request_json(
        "POST",
        f"{args.base_url}/v1/chat",
        {"message": "董事会下一次线下会议在哪个城市举行？", "kb_id": main_kb_id, "top_k": 5},
        token,
        timeout=180,
    )
    no_answer = str(no_answer_body.get("answer") or "") if isinstance(no_answer_body, dict) else ""
    no_answer_citations = no_answer_body.get("citations") if isinstance(no_answer_body, dict) else []
    refusal_markers = ("无法", "没有", "未在", "资料不足", "cannot", "not found", "do not")
    check(
        "unsupported question is refused without citations",
        no_answer_status == 200
        and not no_answer_citations
        and any(marker in no_answer.casefold() for marker in refusal_markers),
        {"status": no_answer_status, "citations": len(no_answer_citations or [])},
    )

    try:
        other_token = login(args.base_url, OTHER_TENANT)
        other_kb = find_kb(args.base_url, other_token, "隔离租户示例库")
        other_kb_id = str(other_kb.get("id") or "")
        other_status, other_body = search(
            args.base_url,
            other_token,
            other_kb_id,
            "TENANT-ONLY-NEBULA-731",
            ["vector", "bm25"],
        )
        other_text = json.dumps(other_body, ensure_ascii=False)
        check(
            "other tenant can retrieve its own document",
            other_status == 200 and "TENANT-ONLY-NEBULA-731" in other_text,
            {"status": other_status, "kb_id": other_kb_id},
        )
        denied_status, denied_body = search(
            args.base_url,
            token,
            other_kb_id,
            "TENANT-ONLY-NEBULA-731",
            ["vector", "bm25"],
        )
        denied_text = json.dumps(denied_body, ensure_ascii=False)
        check(
            "primary tenant cannot access another tenant KB",
            denied_status in {403, 404} and "TENANT-ONLY-NEBULA-731" not in denied_text,
            {"status": denied_status, "error": error_code(denied_body)},
        )
    except RuntimeError as exc:
        check("cross-tenant acceptance data exists", False, str(exc))

    memory_marker = "MEM-" + uuid.uuid4().hex[:12]
    if not args.skip_memory:
        extract_status, extract_body = request_json(
            "POST",
            f"{args.base_url}/v1/memories/extract",
            {
                "messages": [
                    {
                        "role": "user",
                        "content": f"请记住：本地演示记忆标记是 {memory_marker}，用于验收长期记忆。",
                    }
                ]
            },
            token,
            timeout=180,
        )
        memories = extract_body.get("memories") if isinstance(extract_body, dict) else []
        memories = memories or []
        check(
            "long-term memory write succeeds",
            extract_status == 200 and bool(memories),
            {"status": extract_status, "returned": len(memories)},
        )
        recall_status, recall_body = request_json(
            "POST",
            f"{args.base_url}/v1/memories/search",
            {"query": f"记忆标记 {memory_marker}", "top_k": 5},
            token,
            timeout=60,
        )
        recalled = recall_body.get("memories") if isinstance(recall_body, dict) else []
        recalled = recalled or []
        target = next(
            (item for item in recalled if memory_marker in str(item.get("content") or "")),
            None,
        )
        check(
            "long-term memory recall succeeds",
            recall_status == 200 and target is not None,
            {
                "status": recall_status,
                "source": recall_body.get("source") if isinstance(recall_body, dict) else "",
            },
        )
        if target:
            delete_status, _ = request_json(
                "DELETE",
                f"{args.base_url}/v1/memories/{urllib.parse.quote(str(target.get('id') or ''))}",
                token=token,
            )
            check("long-term memory delete succeeds", delete_status == 200, delete_status)

    audit_status, audit_body = request_json(
        "GET",
        f"{args.base_url}/v1/audit?limit=20",
        token=token,
    )
    audit_events = audit_body.get("events") if isinstance(audit_body, dict) else []
    check(
        "audit and source evidence is queryable",
        audit_status == 200 and bool(audit_events),
        {"status": audit_status, "events": len(audit_events or [])},
    )

    fault_result: dict[str, object] = {"executed": False}
    if not args.skip_fault_drill:
        recovery_query = f"{query} 恢复验证 {uuid.uuid4().hex}"
        stopped = compose("stop", "qdrant", timeout=120)
        try:
            if stopped.returncode == 0:
                fault_result["executed"] = True
                fault_query = "fault-" + uuid.uuid4().hex
                failed_status, failed_body = search(
                    args.base_url,
                    token,
                    main_kb_id,
                    fault_query,
                    ["vector"],
                )
                fault_result.update(
                    {"failed_status": failed_status, "error_code": error_code(failed_body)}
                )
                check(
                    "missing retrieval dependency returns 503 CAPABILITY_UNAVAILABLE",
                    failed_status == 503 and error_code(failed_body) == "CAPABILITY_UNAVAILABLE",
                    fault_result,
                )
            else:
                check("fault drill can stop Qdrant", False, stopped.stderr.strip()[:200])
        finally:
            started_qdrant = compose("start", "qdrant", timeout=120)
            ready = started_qdrant.returncode == 0 and wait_for_service("qdrant")
            restored_status = 0
            restored_sources: list[str] = []
            if ready:
                for _ in range(30):
                    restored_status, restored_body = search(
                        args.base_url,
                        token,
                        main_kb_id,
                        recovery_query,
                        ["vector", "bm25"],
                    )
                    restored_sources = chunk_sources(restored_body)
                    if restored_status == 200 and restored_sources:
                        break
                    time.sleep(2)
            fault_result.update(
                {
                    "restarted": ready,
                    "restored_status": restored_status,
                    "restored_sources": restored_sources[:3],
                }
            )
            check(
                "retrieval recovers after dependency restart",
                ready and restored_status == 200 and bool(restored_sources),
                fault_result,
            )

    passed = sum(1 for item in RESULTS if item["status"] == "PASS")
    failed = [item for item in RESULTS if item["status"] == "FAIL"]
    report = {
        "started_at": started,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "base_url": args.base_url,
        "manifest_version": manifest.get("version"),
        "manifest_documents": len(manifest.get("documents") or []),
        "passed": passed,
        "failed": len(failed),
        "results": RESULTS,
        "fault_drill": fault_result,
    }
    output = Path(args.output)
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed} passed, {len(failed)} failed")
    print(f"evidence: {output}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
