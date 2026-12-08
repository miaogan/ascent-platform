"""Platform, speech, digital-human, and HA scenarios for ERIS-21."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import shutil
import subprocess
import threading
import time
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

from eris21_core import (
    ENV,
    MARKER,
    ROOT,
    TENANT,
    Runner,
    Scenario,
    error_code,
    response_summary,
)


class _WorkflowProbeHTTPServer(ThreadingHTTPServer):
    """Local target used to exercise real DAG retry and cancellation paths."""

    daemon_threads = True

    def __init__(self, server_address: tuple[str, int]) -> None:
        super().__init__(server_address, _WorkflowProbeHandler)
        self._lock = threading.Lock()
        self._attempts: dict[str, int] = {}
        self._started: dict[str, threading.Event] = {}

    def mark_started(self, path: str) -> None:
        with self._lock:
            event = self._started.setdefault(path, threading.Event())
        event.set()

    def wait_started(self, path: str, timeout: float) -> bool:
        with self._lock:
            event = self._started.setdefault(path, threading.Event())
        return event.wait(timeout)

    def next_attempt(self, path: str) -> int:
        with self._lock:
            attempt = self._attempts.get(path, 0) + 1
            self._attempts[path] = attempt
            return attempt

    def attempts(self, path: str) -> int:
        with self._lock:
            return self._attempts.get(path, 0)


class _WorkflowProbeHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        probe = self.server
        if not isinstance(probe, _WorkflowProbeHTTPServer):
            self.send_error(500)
            return
        probe.mark_started(path)
        if path.startswith("/slow/"):
            time.sleep(6)
            status = 200
            payload = {"ok": True, "probe": "slow"}
        elif path.startswith("/flaky/"):
            attempt = probe.next_attempt(path)
            status = 503 if attempt < 3 else 200
            payload = {"ok": attempt >= 3, "attempt": attempt}
        else:
            status = 404
            payload = {"ok": False, "error": "unknown probe"}
        try:
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, _format: str, *args: object) -> None:
        del args


def _start_workflow_probe() -> tuple[_WorkflowProbeHTTPServer, threading.Thread]:
    server = _WorkflowProbeHTTPServer(("0.0.0.0", 0))
    thread = threading.Thread(
        target=server.serve_forever,
        name="eris21-workflow-probe",
        daemon=True,
    )
    thread.start()
    return server, thread


def rag_knowledge_base(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            9,
            "rag-knowledge-base",
            "RAG",
            "知识库、文件入库、混合检索与严格失败关闭",
            "创建一次性知识库，上传文档并等待入库，验证向量/稀疏/图检索和依赖故障时的 fail-closed。",
            ["Qdrant、LlamaIndex、embedding、rerank 可用"],
            [f"一次性知识库：{MARKER}-kb", f"文档标记：{MARKER}"],
            [
                "通过内嵌控制台 API 创建知识库。",
                "上传带唯一标记的 Markdown 并等待任务完成。",
                "分别执行 vector、bm25 和可选 graph 检索。",
                "暂停 Qdrant 后重试检索并观察 503。",
                "恢复 Qdrant 后再次检索并删除知识库。",
            ],
            [
                "文件和知识库创建返回成功。",
                "向量与稀疏检索命中唯一标记。",
                "Qdrant 不可用时返回 CAPABILITY_UNAVAILABLE，恢复后重新成功。",
            ],
            cleanup_notes=["删除本轮创建的知识库及其索引和文件。"],
        )
    )
    kb_id = ""
    task_id = ""
    qdrant_paused = False

    def body(sc: Scenario) -> None:
        nonlocal kb_id, task_id, qdrant_paused
        created = runner.request(
            "POST",
            f"{runner.gateway}/v1/knowledge-bases",
            json_body={
                "name": f"{MARKER}-kb",
                "description": "ERIS-21 disposable KB",
            },
        )
        sc.require(
            "knowledge base created",
            created.status_code == 200,
            created.text[:300],
        )
        if not created.is_success:
            return
        kb_id = str(
            (created.json().get("knowledge_base") or {}).get("id") or ""
        )
        sc.require("knowledge base id returned", bool(kb_id))
        uploaded, upload_body = runner.upload_markdown(kb_id, MARKER)
        sc.require(
            "document upload accepted",
            uploaded.status_code == 202,
            uploaded.text[:300],
        )
        task_id = str(upload_body.get("task_id") or "")
        task = runner.wait_task(task_id, kb_id)
        sc.require(
            "document indexed",
            str(task.get("status") or "").upper() in {"COMPLETED", "INDEXED"},
            str(task)[:500],
        )
        route_results: dict[str, object] = {}
        for route in ("vector", "bm25"):
            hit = runner.request(
                "POST",
                f"{runner.gateway}/v1/search",
                json_body={
                    "query": MARKER,
                    "kb_id": kb_id,
                    "routes": [{"type": route, "top_k": 10}],
                    "final_top_n": 5,
                },
            )
            route_results[route] = response_summary(hit)
            chunks = hit.json().get("chunks") or [] if hit.is_success else []
            sc.require(
                f"{route} retrieval grounded",
                hit.status_code == 200 and bool(chunks),
                str(route_results[route])[:500],
            )
        graph = runner.request(
            "POST",
            f"{runner.gateway}/v1/search",
            json_body={
                "query": MARKER,
                "kb_id": kb_id,
                "routes": [{"type": "graph", "top_k": 10}],
                "final_top_n": 5,
            },
        )
        route_results["graph"] = response_summary(graph)
        if graph.is_success:
            sc.record(
                "graph retrieval",
                True,
                "LightRAG graph route returned results",
            )
        elif graph.status_code == 503 or (
            graph.status_code == 502 and "unknown route graph" in graph.text
        ):
            sc.blocked(
                "graph retrieval provider",
                f"graph route is not configured in this candidate: "
                f"HTTP {graph.status_code} {graph.text[:300]}",
            )
        else:
            sc.record(
                "graph retrieval boundary",
                False,
                f"HTTP {graph.status_code} {graph.text[:300]}",
            )
        pause = subprocess.run(
            ["docker", "pause", "nexusflow-qdrant-1"],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
        )
        qdrant_paused = pause.returncode == 0
        sc.require("Qdrant fault injected", qdrant_paused, pause.stderr.strip())
        failed = None
        try:
            failed = runner.request(
                "POST",
                f"{runner.gateway}/v1/search",
                json_body={
                    "query": f"{MARKER} outage probe {uuid.uuid4().hex}",
                    "kb_id": kb_id,
                    "routes": [{"type": "vector", "top_k": 10}],
                    "final_top_n": 5,
                },
                timeout=45,
            )
            sc.require(
                "Qdrant outage fails closed",
                failed.status_code == 503
                and error_code(failed) == "CAPABILITY_UNAVAILABLE",
                f"HTTP {failed.status_code} code={error_code(failed)} "
                f"{failed.text[:300]}",
            )
        finally:
            unpause = subprocess.run(
                ["docker", "unpause", "nexusflow-qdrant-1"],
                capture_output=True,
                check=False,
                text=True,
                encoding="utf-8",
            )
            qdrant_paused = unpause.returncode != 0
        time.sleep(2)
        recovered = runner.request(
            "POST",
            f"{runner.gateway}/v1/search",
            json_body={
                "query": MARKER,
                "kb_id": kb_id,
                "routes": [{"type": "vector", "top_k": 10}],
                "final_top_n": 5,
            },
        )
        sc.require(
            "retrieval recovers after Qdrant resumes",
            recovered.status_code == 200,
            recovered.text[:400],
        )
        if failed is not None:
            route_results["outage"] = response_summary(failed)
        route_results["recovered"] = response_summary(recovered)
        runner.capture_evidence(
            sc,
            "rag-routes-and-fail-closed",
            "知识库入库、混合检索与 Qdrant 故障关闭",
            {
                "knowledge_base": response_summary(created),
                "upload": response_summary(uploaded),
                "task": task,
                "routes": route_results,
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if qdrant_paused:
            subprocess.run(
                ["docker", "unpause", "nexusflow-qdrant-1"],
                capture_output=True,
                check=False,
                text=True,
                encoding="utf-8",
            )
        if kb_id:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/knowledge-bases/{quote(kb_id)}",
            )
            s.cleanup_notes.append(f"知识库清理 HTTP {cleanup.status_code}。")
    return s


def memory_chat(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            10,
            "rag-chat-memory",
            "RAG",
            "问答引用与长期记忆新增、召回、删除",
            "在一次性知识库上完成带引用问答，并通过 NexusFlow 写入、读取、删除长期记忆。",
            ["知识库、检索与记忆 Agent 可用"],
            [f"知识库/文档/记忆均使用 {MARKER}", "合成偏好内容，不含真实个人信息"],
            [
                "创建一次性知识库并上传文档。",
                "通过学习者 RAG 接口执行问答并记录引用。",
                "向记忆 Agent 抽取测试偏好。",
                "列出本人记忆并通过统一入口删除。",
            ],
            [
                "回答返回非空文本和至少一条白名单引用。",
                "新记忆可被本人读取，删除后不可见。",
                "临时知识库和索引对象全部清理。",
            ],
            cleanup_notes=["删除临时知识库、任务和本轮创建的长期记忆。"],
        )
    )
    kb_id = ""
    task_id = ""
    memory_ids: list[str] = []

    def body(sc: Scenario) -> None:
        nonlocal kb_id, task_id
        created = runner.request(
            "POST",
            f"{runner.gateway}/v1/knowledge-bases",
            json_body={
                "name": f"{MARKER}-chat",
                "description": "ERIS-21 chat memory KB",
            },
        )
        sc.require(
            "disposable KB created",
            created.status_code == 200,
            created.text[:300],
        )
        if not created.is_success:
            return
        kb_id = str(
            (created.json().get("knowledge_base") or {}).get("id") or ""
        )
        uploaded, body_json = runner.upload_markdown(
            kb_id,
            MARKER,
            metadata={
                "source_type": "tutorial",
                "chapter_id": "eris21-rag",
                "section_id": MARKER,
                "title": "ERIS21 RAG evidence",
            },
        )
        task_id = str(body_json.get("task_id") or "")
        task = runner.wait_task(task_id, kb_id)
        sc.require(
            "document ready for Q&A",
            str(task.get("status") or "").upper() in {"COMPLETED", "INDEXED"},
            str(task)[:400],
        )
        chat = runner.request(
            "POST",
            f"{runner.gateway}/v1/chat",
            json_body={
                "message": f"在文档 {MARKER} 中，严格检索失败时会发生什么？",
                "kb_id": kb_id,
            },
            headers={"Authorization": f"Bearer {runner.admin_token}"},
            timeout=180,
        )
        sc.require("RAG chat 200", chat.status_code == 200, chat.text[:500])
        chat_body = chat.json() if chat.is_success else {}
        citations = chat_body.get("citations") or []
        sc.require(
            "RAG chat returned citations",
            bool(citations),
            str(chat_body)[:500],
        )
        memory_text = f"{MARKER} 偏好：先给结论，再列证据与下一步。"
        extracted = runner.request(
            "POST",
            f"{runner.gateway}/v1/memories/extract",
            json_body={
                "messages": [
                    {"role": "user", "content": f"请记住：{memory_text}"}
                ]
            },
            headers={"Authorization": f"Bearer {runner.admin_token}"},
        )
        sc.require(
            "memory extraction 200",
            extracted.status_code == 200,
            extracted.text[:400],
        )
        extracted_body = extracted.json() if extracted.is_success else {}
        memory_ids.extend(
            str(item.get("id"))
            for item in extracted_body.get("memories") or []
            if item.get("id")
        )
        listed = runner.request("GET", "/api/taifu/memories")
        sc.require(
            "memory list through learner API 200",
            listed.status_code == 200,
            listed.text[:300],
        )
        listed_ids = (
            {
                str(item.get("id"))
                for item in (listed.json().get("items") or [])
                if item.get("id")
            }
            if listed.is_success
            else set()
        )
        sc.require(
            "new memory visible to owner",
            bool(set(memory_ids) & listed_ids),
            f"created={memory_ids}, listed={sorted(listed_ids)[:5]}",
        )
        recalled = runner.request(
            "POST",
            "/api/taifu/chat",
            json_body={
                "question": "回答我问题时采用什么结构？",
                "page": "/coach",
            },
            timeout=180,
        )
        if recalled.status_code == 503:
            sc.blocked("memory recall conversation", recalled.text[:400])
        else:
            sc.require(
                "memory recall conversation 200",
                recalled.status_code == 200,
                recalled.text[:400],
            )
        runner.capture_evidence(
            sc,
            "rag-chat-and-memory",
            "RAG 引用问答与长期记忆",
            {
                "upload": response_summary(uploaded),
                "task": task,
                "chat": response_summary(chat),
                "memory_extract": response_summary(extracted),
                "memory_list": response_summary(listed),
                "memory_recall_chat": response_summary(recalled),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        for memory_id in memory_ids:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/memories/{quote(memory_id)}",
            )
            s.cleanup_notes.append(
                f"记忆清理 {memory_id[:8]}… HTTP {cleanup.status_code}。"
            )
        if task_id and kb_id:
            runner.request(
                "DELETE",
                f"{runner.gateway}/v1/tasks/{quote(task_id)}?kb_id={quote(kb_id)}",
            )
        if kb_id:
            cleanup_kb = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/knowledge-bases/{quote(kb_id)}",
            )
            s.cleanup_notes.append(
                f"临时知识库清理 HTTP {cleanup_kb.status_code}。"
            )
    return s


def subagent_workflow(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            11,
            "subagent-workflow",
            "Agent 与工作流",
            "SubAgent 持久化、DAG、循环、审批与取消",
            "创建一次性 SubAgent，运行 no-op、循环和人工审批 DAG，并验证重复审批与取消语义。",
            ["Agent Hub 注册与工作流服务可用", "动态注册开关已启用"],
            ["SubAgent 名称 eris21-agent-*", "DAG 名称均含 eris21-"],
            [
                "创建 SubAgent 并读取持久化记录。",
                "调用 SubAgent 并删除。",
                "保存/校验 DAG 并运行 no-op。",
                "运行 loop 并读取子运行。",
                "运行 human_approval，批准后重复决策，再运行一个可取消 DAG。",
            ],
            [
                "SubAgent 可创建、读取、调用和删除。",
                "DAG 保存和运行成功，循环生成子运行。",
                "审批挂起后可恢复，重复决策返回 409，取消有终态。",
            ],
            cleanup_notes=["删除一次性 SubAgent 和工作流定义。"],
        )
    )
    agent_name = f"{MARKER}-agent"
    definition_id = ""

    def body(sc: Scenario) -> None:
        nonlocal definition_id
        created_agent = runner.request(
            "POST",
            f"{runner.gateway}/v1/agents",
            json_body={
                "name": agent_name,
                "kind": "llm",
                "capabilities": ["agent.call"],
                "skills": ["eris21.echo"],
                "priority": 10,
                "prompt": "Answer with the exact marker supplied in the input.",
            },
        )
        called = None
        if created_agent.status_code in {403, 503}:
            sc.blocked("SubAgent registration", created_agent.text[:400])
        else:
            sc.require(
                "SubAgent created",
                created_agent.status_code in {200, 201},
                created_agent.text[:400],
            )
            got = runner.request(
                "GET", f"{runner.gateway}/v1/agents/{quote(agent_name)}"
            )
            sc.require(
                "SubAgent persisted", got.status_code == 200, got.text[:300]
            )
            called = runner.request(
                "POST",
                f"{runner.gateway}/v1/agents/{quote(agent_name)}/call",
                json_body={
                    "capability": "agent.call",
                    "input": {"message": f"Reply with marker {MARKER}."},
                },
                timeout=120,
            )
            sc.require(
                "SubAgent call completed",
                called.status_code == 200,
                called.text[:400],
            )
        noop_dag = {
            "name": f"{MARKER}-noop",
            "nodes": [{"id": "start", "type": "noop"}],
            "edges": [],
        }
        definition = runner.request(
            "POST",
            f"{runner.gateway}/v1/workflows/definitions",
            json_body={
                "name": f"{MARKER}-saved",
                "description": "ERIS-21 disposable workflow",
                "category": "chat",
                "dag": noop_dag,
            },
        )
        sc.require(
            "DAG definition saved",
            definition.status_code in {200, 201},
            definition.text[:400],
        )
        if definition.is_success:
            definition_id = str(
                (definition.json().get("definition") or {}).get("id") or ""
            )
        validation = runner.request(
            "POST",
            f"{runner.workflow}/v1/workflows/validate",
            json_body={"dag": noop_dag},
        )
        sc.require(
            "DAG validation 200",
            validation.status_code == 200,
            validation.text[:300],
        )
        noop = runner.request(
            "POST",
            f"{runner.gateway}/v1/workflows/run",
            json_body={"dag": noop_dag},
        )
        sc.require(
            "no-op DAG completed",
            noop.status_code == 200 and noop.json().get("status") == "COMPLETED",
            noop.text[:400],
        )
        loop_dag = {
            "name": f"{MARKER}-loop",
            "nodes": [
                {
                    "id": "loop",
                    "type": "loop",
                    "config": {
                        "items": ["a", "b", "c"],
                        "max_concurrency": 2,
                        "sub_dag": {
                            "name": f"{MARKER}-inner",
                            "nodes": [{"id": "noop", "type": "noop"}],
                            "edges": [],
                        },
                    },
                }
            ],
            "edges": [],
        }
        loop = runner.request(
            "POST",
            f"{runner.gateway}/v1/workflows/run",
            json_body={"dag": loop_dag},
        )
        sc.require(
            "loop DAG completed", loop.status_code == 200, loop.text[:400]
        )
        loop_id = str(loop.json().get("run_id") or "") if loop.is_success else ""
        children = (
            runner.request(
                "GET",
                f"{runner.gateway}/v1/workflows/runs/{quote(loop_id)}/children?limit=10",
            )
            if loop_id
            else None
        )
        if children is not None:
            sc.require(
                "loop sub-runs persisted",
                children.status_code == 200
                and len(children.json().get("runs") or []) == 3,
                children.text[:400],
            )
        approval_dag = {
            "name": f"{MARKER}-approval",
            "nodes": [
                {"id": "gate", "type": "human_approval"},
                {"id": "after", "type": "noop"},
            ],
            "edges": [{"from": "gate", "to": "after"}],
        }
        approval = runner.request(
            "POST",
            f"{runner.gateway}/v1/workflows/run",
            json_body={"dag": approval_dag},
        )
        decided = duplicate = None
        if approval.status_code == 202:
            approval_run = str(approval.json().get("run_id") or "")
            decided = runner.request(
                "POST",
                f"{runner.gateway}/v1/workflows/runs/{quote(approval_run)}/approve",
                json_body={
                    "decision": "approve",
                    "reason": "ERIS-21 automated evidence",
                },
            )
            sc.require(
                "approval resume completed",
                decided.status_code == 200,
                decided.text[:400],
            )
            duplicate = runner.request(
                "POST",
                f"{runner.gateway}/v1/workflows/runs/{quote(approval_run)}/approve",
                json_body={"decision": "approve", "reason": "duplicate"},
            )
            sc.require(
                "duplicate decision rejected",
                duplicate.status_code == 409,
                duplicate.text[:300],
            )
        elif approval.status_code == 503:
            sc.blocked("human approval", approval.text[:400])
        else:
            sc.fail(
                "human approval",
                f"unexpected HTTP {approval.status_code}: {approval.text[:300]}",
            )
        probe, probe_thread = _start_workflow_probe()
        cancelled = cancel_run = None
        retry = None
        retry_attempts = 0
        try:
            probe_host = os.getenv(
                "ERIS21_WORKFLOW_PROBE_HOST", "host.docker.internal"
            )
            probe_port = probe.server_address[1]
            cancel_path = f"/slow/{uuid.uuid4().hex}"
            cancel_id = f"{MARKER}-cancel-{uuid.uuid4().hex[:8]}"
            cancel_body = {
                "run_id": cancel_id,
                "dag": {
                    "name": f"{MARKER}-cancel",
                    "nodes": [
                        {
                            "id": "wait",
                            "type": "http",
                            "config": {
                                "url": (
                                    f"http://{probe_host}:{probe_port}"
                                    f"{cancel_path}"
                                )
                            },
                        }
                    ],
                    "edges": [],
                },
            }
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(
                    runner.request,
                    "POST",
                    f"{runner.gateway}/v1/workflows/run",
                    json_body=cancel_body,
                    timeout=30,
                )
                started = probe.wait_started(cancel_path, 10)
                sc.require(
                    "in-flight cancellation target reached",
                    started,
                    f"http node started={started}",
                )
                cancelled = runner.request(
                    "POST",
                    f"{runner.gateway}/v1/workflows/runs/"
                    f"{quote(cancel_id)}/cancel",
                )
                cancel_run = pending.result(timeout=20)
            cancel_result = (
                cancel_run.json().get("result") or {}
                if cancel_run.is_success or cancel_run.status_code == 422
                else {}
            )
            sc.require(
                "workflow cancellation accepted",
                cancelled.status_code == 202,
                cancelled.text[:300],
            )
            sc.require(
                "in-flight run persisted as CANCELED",
                cancel_run.status_code == 422
                and cancel_result.get("status") == "CANCELED",
                cancel_run.text[:400],
            )

            retry_path = f"/flaky/{uuid.uuid4().hex}"
            retry = runner.request(
                "POST",
                f"{runner.gateway}/v1/workflows/run",
                json_body={
                    "dag": {
                        "name": f"{MARKER}-retry",
                        "nodes": [
                            {
                                "id": "flaky",
                                "type": "http",
                                "config": {
                                    "url": (
                                        f"http://{probe_host}:{probe_port}"
                                        f"{retry_path}"
                                    ),
                                    "retry": 3,
                                    "retry_backoff_ms": 50,
                                },
                            }
                        ],
                        "edges": [],
                    }
                },
                timeout=30,
            )
            retry_attempts = probe.attempts(retry_path)
            retry_body = retry.json() if retry.is_success else {}
            retry_results = retry_body.get("results") or []
            retry_output = (
                (retry_results[0].get("output") or {}).get("json") or {}
                if retry_results
                else {}
            )
            sc.require(
                "transient DAG retry completed on attempt 3",
                retry.status_code == 200
                and retry_body.get("status") == "COMPLETED"
                and retry_attempts == 3
                and retry_output.get("attempt") == 3,
                retry.text[:400],
            )
        finally:
            probe.shutdown()
            probe.server_close()
            probe_thread.join(timeout=2)
        console = runner.capture_ui(
            sc, "/admin/engine/workflow", "workflow-canvas", ready="body"
        )
        runner.capture_evidence(
            sc,
            "agent-and-workflow",
            "SubAgent 与 DAG 运行证据",
            {
                "agent_create": response_summary(created_agent),
                "agent_call": response_summary(called) if called is not None else None,
                "definition": response_summary(definition),
                "validation": response_summary(validation),
                "noop": response_summary(noop),
                "loop": response_summary(loop),
                "approval": response_summary(approval),
                "approval_decision": response_summary(decided) if decided is not None else None,
                "duplicate": response_summary(duplicate) if duplicate is not None else None,
                "cancelled": response_summary(cancelled) if cancelled is not None else None,
                "cancel_run": response_summary(cancel_run) if cancel_run is not None else None,
                "retry": response_summary(retry) if retry is not None else None,
                "retry_attempts": retry_attempts,
                "console": console,
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        deleted_agent = runner.request(
            "DELETE", f"{runner.gateway}/v1/agents/{quote(agent_name)}"
        )
        s.cleanup_notes.append(
            f"SubAgent 删除 HTTP {deleted_agent.status_code}。"
        )
        if definition_id:
            deleted_def = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/workflows/definitions/{quote(definition_id)}",
            )
            s.cleanup_notes.append(
                f"工作流定义删除 HTTP {deleted_def.status_code}。"
            )
    return s


def webhook(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            12,
            "webhook-idempotency",
            "Agent 与工作流",
            "事件订阅、真实投递与重复事件幂等",
            "创建一次性 Webhook 订阅，把 task.completed 通过内部事件入口投递两次，核对投递与落库只发生一次。",
            ["网关内部事件 token、加密密钥和共享 PostgreSQL 可用"],
            ["事件/任务 ID 使用 eris21-webhook-*", "订阅结束后删除"],
            [
                "生成一次性订阅密钥。",
                "创建 task.completed 订阅。",
                "通过 /v1/internal/events 重复投递同一事件。",
                "轮询投递记录并查询 PostgreSQL 行数。",
                "删除订阅和事件记录。",
            ],
            [
                "订阅创建成功，两次事件接收均返回 202。",
                "两次投递均为 SUCCESS。",
                "数据库只保存一条任务事件，重复内容不产生重复行。",
            ],
            cleanup_notes=["删除一次性订阅与对应 nf_task_events 行。"],
        )
    )
    subscription_id = ""
    task_id = f"{MARKER}-task"

    def body(sc: Scenario) -> None:
        nonlocal subscription_id
        secret = ENV.get("NEXUSFLOW_WEBHOOK_SECRET", "")
        token = ENV.get("WEBHOOK_EVENTS_TOKEN", "")
        if not secret or not token:
            sc.blocked(
                "webhook credentials",
                "WEBHOOK_EVENTS_TOKEN or NEXUSFLOW_WEBHOOK_SECRET is empty",
            )
            return
        created = runner.request(
            "POST",
            f"{runner.gateway}/v1/webhooks",
            json_body={
                "name": f"{MARKER}-webhook",
                "target_url": "http://backend:8000/api/webhooks/nexusflow/task-completed",
                "events": ["task.completed"],
                "secret": secret,
                "is_active": True,
            },
        )
        sc.require(
            "webhook subscription created",
            created.status_code == 201,
            created.text[:400],
        )
        if not created.is_success:
            return
        subscription_id = str(
            (created.json().get("webhook") or {}).get("id") or ""
        )
        event = {
            "id": f"{MARKER}-event",
            "type": "task.completed",
            "tenant_id": TENANT,
            "payload": {
                "task_id": task_id,
                "status": "succeeded",
                "file_name": f"{MARKER}.md",
                "kb_id": "default",
            },
        }
        accepted: list[int] = []
        for _ in range(2):
            response = runner.request(
                "POST",
                f"{runner.gateway}/v1/internal/events",
                json_body=event,
                headers={"X-Webhook-Token": token},
            )
            accepted.append(response.status_code)
            sc.require(
                "event ingest accepted",
                response.status_code == 202,
                response.text[:300],
            )
        deliveries: list[dict[str, object]] = []
        deadline = time.perf_counter() + 20
        while time.perf_counter() < deadline:
            rows = runner.request(
                "GET",
                f"{runner.gateway}/v1/webhooks/{quote(subscription_id)}/deliveries",
            )
            if rows.is_success:
                deliveries = rows.json().get("deliveries") or []
                if (
                    sum(1 for row in deliveries if row.get("status") == "SUCCESS")
                    >= 2
                ):
                    break
            time.sleep(0.5)
        sc.require(
            "both webhook deliveries succeeded",
            sum(1 for row in deliveries if row.get("status") == "SUCCESS")
            >= 2,
            str(deliveries)[:500],
        )
        escaped_task = task_id.replace("'", "''")
        db = subprocess.run(
            [
                "docker",
                "exec",
                "nexusflow-postgres-1",
                "psql",
                "-U",
                "nexusflow",
                "-d",
                "sc_app",
                "-Atc",
                f"SELECT count(*) FROM nf_task_events WHERE task_id = '{escaped_task}'",
            ],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
        )
        count = db.stdout.strip()
        sc.require(
            "duplicate webhook stored once",
            db.returncode == 0 and count == "1",
            f"database count={count!r}, stderr={db.stderr[:200]}",
        )
        runner.capture_evidence(
            sc,
            "webhook-idempotency",
            "Webhook 投递与幂等证据",
            {
                "subscription": response_summary(created),
                "ingest_statuses": accepted,
                "deliveries": deliveries,
                "database_rows": count,
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if subscription_id:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/webhooks/{quote(subscription_id)}",
            )
            s.cleanup_notes.append(
                f"Webhook 订阅清理 HTTP {cleanup.status_code}。"
            )
        escaped_task = task_id.replace("'", "''")
        subprocess.run(
            [
                "docker",
                "exec",
                "nexusflow-postgres-1",
                "psql",
                "-U",
                "nexusflow",
                "-d",
                "sc_app",
                "-Atc",
                f"DELETE FROM nf_task_events WHERE task_id = '{escaped_task}'",
            ],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
        )
        s.cleanup_notes.append("已删除本轮 webhook 任务事件行。")
    return s


def admin_platform(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            13,
            "platform-admin",
            "平台管理",
            "API Key、用户、内容门禁、连接器与反馈详情",
            "验证内嵌控制台的管理 API 可完成一次性 API Key、用户、内容门禁、连接器和反馈审阅操作。",
            ["管理员拥有 * 权限", "内容门禁与连接器存储可用"],
            ["一次性 API Key/用户/连接器均使用 eris21- 前缀"],
            [
                "创建 API Key 并立即吊销。",
                "创建一次性用户并读取用户列表。",
                "运行正常/敏感文本门禁扫描。",
                "创建一次性连接器并删除。",
                "读取审计、反馈和工作流画布页面。",
            ],
            [
                "API Key、用户和连接器写入后读回可见。",
                "门禁对敏感文本返回 block/review/mask。",
                "审计/反馈/画布入口返回真实页面或明确权限错误。",
            ],
            cleanup_notes=["吊销 API Key、删除一次性用户和连接器。"],
        )
    )
    api_key_id = ""
    user_id = ""
    connector_id = ""
    guardrail_kb_id = ""

    def body(sc: Scenario) -> None:
        nonlocal api_key_id, user_id, connector_id, guardrail_kb_id
        key = runner.request(
            "POST",
            f"{runner.gateway}/v1/api-keys",
            json_body={
                "name": f"{MARKER}-key",
                "scopes": ["search:use"],
                "allowed_kb_ids": [],
                "rate_limit_rpm": 30,
                "expires_in_days": 1,
            },
        )
        sc.require("API key created", key.status_code == 201, key.text[:300])
        if key.is_success:
            api_key_id = str((key.json().get("api_key") or {}).get("id") or "")
            revoke = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/api-keys/{quote(api_key_id)}",
            )
            sc.require(
                "API key revoked", revoke.status_code == 200, revoke.text[:300]
            )
        user = runner.request(
            "POST",
            f"{runner.gateway}/v1/users",
            json_body={
                "username": f"{MARKER}-user",
                "password": f"Eris21-{uuid.uuid4().hex[:8]}-Z9!",
                "roles": ["student"],
                "departments": ["eris21"],
            },
        )
        sc.require("admin user created", user.status_code == 200, user.text[:300])
        if user.is_success:
            user_id = str((user.json().get("user") or {}).get("id") or "")
        users = runner.request(
            "GET", f"{runner.gateway}/v1/users?limit=50&offset=0&query=eris21"
        )
        sc.require(
            "user directory readable", users.status_code == 200, users.text[:300]
        )
        benign = runner.request(
            "POST",
            f"{runner.gateway}/v1/guardrail/scan",
            json_body={"text": "这是一段正常的技术问题", "direction": "input"},
        )
        blocked = runner.request(
            "POST",
            f"{runner.gateway}/v1/guardrail/scan",
            json_body={"text": "这是色情内容", "direction": "input"},
        )
        sc.require(
            "guardrail allows benign text",
            benign.status_code == 200
            and benign.json().get("action") == "allow",
            benign.text[:300],
        )
        sc.require(
            "guardrail flags policy text",
            blocked.status_code == 200
            and blocked.json().get("action") in {"block", "review", "mask"},
            blocked.text[:300],
        )
        connector = runner.request(
            "POST",
            f"{runner.gateway}/v1/connectors",
            json_body={
                "name": f"{MARKER}-connector",
                "kb_id": "default",
                "type": "web_crawler",
                "config": {
                    "urls": ["http://backend:8000/health"],
                    "max_depth": 0,
                    "max_pages": 1,
                    "allow_private": True,
                },
            },
        )
        sc.require(
            "connector created",
            connector.status_code in {200, 201},
            connector.text[:400],
        )
        if connector.is_success:
            connector_id = str(connector.json().get("id") or "")
            synced = runner.request(
                "POST",
                f"{runner.gateway}/v1/connectors/{quote(connector_id)}/sync",
            )
            sc.record(
                "connector sync accepted",
                synced.status_code in {200, 202},
                f"HTTP {synced.status_code}",
            )
        guardrail_kb = runner.request(
            "POST",
            f"{runner.gateway}/v1/knowledge-bases",
            json_body={
                "name": f"{MARKER}-audit-kb",
                "description": "ERIS-21 guardrail audit fixture",
            },
        )
        sc.require(
            "guardrail audit knowledge base created",
            guardrail_kb.status_code == 200,
            guardrail_kb.text[:300],
        )
        if guardrail_kb.is_success:
            guardrail_kb_id = str(
                (guardrail_kb.json().get("knowledge_base") or {}).get("id")
                or ""
            )
        guardrail_chat = runner.request(
            "POST",
            f"{runner.gateway}/v1/chat",
            json_body={
                "message": "这是色情内容",
                "stateless": True,
                "kb_id": guardrail_kb_id,
            },
        )
        sc.require(
            "guardrail blocks RAG chat",
            guardrail_chat.status_code == 200
            and guardrail_chat.json().get("blocked") is True,
            guardrail_chat.text[:400],
        )
        audit = runner.request(
            "GET",
            f"{runner.gateway}/v1/audit"
            "?action=guardrail.input_block&limit=5",
        )
        audit_events = (
            audit.json().get("events") or [] if audit.is_success else []
        )
        sc.require(
            "audit query returns blocked-chat event",
            audit.status_code == 200
            and any(
                event.get("action") == "guardrail.input_block"
                for event in audit_events
                if isinstance(event, dict)
            ),
            audit.text[:500],
        )
        feedback = runner.request(
            "GET", f"{runner.gateway}/v1/feedback?limit=5"
        )
        sc.require(
            "feedback list 200", feedback.status_code == 200, feedback.text[:300]
        )
        for route, label in (
            ("/admin/engine/users", "admin-users"),
            ("/admin/engine/guardrail", "admin-guardrail"),
            ("/admin/engine/audit", "admin-audit"),
            ("/admin/engine/feedback", "admin-feedback"),
        ):
            runner.capture_ui(sc, route, label, ready="body")
        runner.capture_evidence(
            sc,
            "platform-admin-evidence",
            "平台管理操作证据",
            {
                "api_key": response_summary(key),
                "user": response_summary(user),
                "guardrail_benign": response_summary(benign),
                "guardrail_blocked": response_summary(blocked),
                "guardrail_kb": response_summary(guardrail_kb),
                "guardrail_chat": response_summary(guardrail_chat),
                "audit": response_summary(audit),
                "connector": response_summary(connector),
                "feedback": response_summary(feedback),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if connector_id:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/connectors/{quote(connector_id)}",
            )
            remaining = runner.request(
                "GET",
                f"{runner.gateway}/v1/connectors/{quote(connector_id)}",
            )
            removed = (
                cleanup.status_code == 200 and remaining.status_code == 404
            )
            s.record(
                "connector removed",
                removed,
                f"delete HTTP {cleanup.status_code}, readback HTTP {remaining.status_code}",
            )
            if not removed:
                s.status = "FAIL"
                s.failure_reason = "connector cleanup readback was not 404"
            s.cleanup_notes.append(
                f"连接器清理 HTTP {cleanup.status_code}。"
            )
        if guardrail_kb_id:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/knowledge-bases/"
                f"{quote(guardrail_kb_id)}",
            )
            s.cleanup_notes.append(
                f"门禁审计知识库清理 HTTP {cleanup.status_code}。"
            )
        if user_id:
            cleanup = runner.request(
                "DELETE", f"{runner.gateway}/v1/users/{quote(user_id)}"
            )
            remaining = runner.request(
                "GET", f"{runner.gateway}/v1/users/{quote(user_id)}"
            )
            removed = (
                cleanup.status_code == 200 and remaining.status_code == 404
            )
            s.record(
                "admin user removed",
                removed,
                f"delete HTTP {cleanup.status_code}, readback HTTP {remaining.status_code}",
            )
            if not removed:
                s.status = "FAIL"
                s.failure_reason = "admin user cleanup readback was not 404"
            s.cleanup_notes.append(
                f"一次性用户清理 HTTP {cleanup.status_code}。"
            )
        if api_key_id:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/api-keys/{quote(api_key_id)}",
            )
            s.cleanup_notes.append(
                f"API Key 复查/清理 HTTP {cleanup.status_code}。"
            )
    return s


def speech_tts(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            14,
            "speech-tts",
            "语音",
            "Kokoro 文本合成与非静音 WAV",
            "从真实 Kokoro provider 合成中文 WAV，校验 RIFF、时长、采样率和非静音能量。",
            ["本地 Kokoro 服务已启动", "NexusFlow speech-service 已指向该 provider"],
            ["固定测试文本：ERIS21 语音来源可以追溯", "音色 zf_001"],
            [
                "请求 /v1/audio/speech。",
                "按 asset_id 下载 WAV。",
                "解析 WAV 并计算 RMS/峰值。",
            ],
            [
                "TTS 返回 200 和 asset_id。",
                "下载内容为 24kHz 单声道 WAV。",
                "音频非静音，模型和 provider 信息可追溯。",
            ],
            cleanup_notes=["通过 /v1/assets/{asset_id} 删除本轮生成的音频。"],
        )
    )
    asset_id = ""

    def body(sc: Scenario) -> None:
        nonlocal asset_id
        synthesized = runner.request(
            "POST",
            f"{runner.gateway}/v1/audio/speech",
            json_body={
                "text": "ERIS21 语音来源可以追溯。",
                "voice": "zf_001",
                "format": "wav",
                "speed": 0.94,
                "priority": "high",
            },
            timeout=180,
        )
        if synthesized.status_code == 503:
            sc.blocked(
                "Kokoro TTS provider",
                f"{synthesized.status_code} {error_code(synthesized)} "
                f"{synthesized.text[:400]}",
            )
            return
        sc.require(
            "TTS synthesis 200",
            synthesized.status_code == 200,
            synthesized.text[:400],
        )
        if not synthesized.is_success:
            return
        asset_id = str(synthesized.json().get("asset_id") or "")
        sc.require("TTS asset_id returned", bool(asset_id))
        audio = runner.request(
            "GET", f"{runner.gateway}/v1/assets/{quote(asset_id)}"
        )
        sc.require(
            "audio asset downloadable",
            audio.status_code == 200 and audio.content.startswith(b"RIFF"),
            f"HTTP {audio.status_code}, bytes={len(audio.content)}",
        )
        metrics: dict[str, object] = {}
        if audio.content.startswith(b"RIFF"):
            with wave.open(io.BytesIO(audio.content), "rb") as wav:
                frames = wav.readframes(wav.getnframes())
                samples = memoryview(frames).cast("h")
                rms = (
                    math.sqrt(
                        sum(sample * sample for sample in samples) / len(samples)
                    )
                    / 32768
                )
                metrics = {
                    "channels": wav.getnchannels(),
                    "sample_rate": wav.getframerate(),
                    "seconds": round(wav.getnframes() / wav.getframerate(), 3),
                    "rms": round(rms, 6),
                    "peak": max(abs(sample) for sample in samples),
                }
        sc.require(
            "WAV is mono 24k",
            metrics.get("channels") == 1 and metrics.get("sample_rate") == 24000,
            str(metrics),
        )
        sc.require(
            "WAV is non-silent",
            float(metrics.get("rms") or 0) > 0,
            str(metrics),
        )
        runner.capture_evidence(
            sc,
            "tts-audio",
            "Kokoro TTS 音频证据",
            {
                "synthesis": response_summary(synthesized),
                "wav": metrics,
                "bytes": len(audio.content),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if asset_id:
            cleanup = runner.request(
                "DELETE", f"{runner.gateway}/v1/assets/{quote(asset_id)}"
            )
            s.cleanup_notes.append(
                f"音频 asset 清理 HTTP {cleanup.status_code}。"
            )
    return s


def native_speech(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            15,
            "speech-tts-asr-dag",
            "语音",
            "原生 tts -> asr DAG 与 asset_id 资源传递",
            "运行原生语音 DAG，让 TTS 生成 asset_id，再由 ASR 通过该 ID 转写；同时核对工作流上下文不含音频正文。",
            [
                "本地 Kokoro 与 faster-whisper 服务可用",
                "speech-service 已配置独立 ASR/TTS provider",
            ],
            ["中文测试文本：来源已核对，灯还亮着。", "音色 zf_001，模型 large-v3-turbo"],
            [
                "运行仅含 tts 节点的 DAG。",
                "用返回的 asset_id 调用 ASR。",
                "运行 tts -> asr 原生 DAG。",
                "核对输出只含 asset_id 和转写文本。",
            ],
            [
                "TTS 节点生成新 asset_id。",
                "ASR 返回合理中文文本。",
                "DAG 上下文不含 base64 音频。",
            ],
            cleanup_notes=["删除工作流生成的音频 asset。"],
        )
    )
    asset_ids: list[str] = []

    def body(sc: Scenario) -> None:
        tts_dag = {
            "name": f"{MARKER}-tts-only",
            "nodes": [
                {
                    "id": "tts",
                    "type": "tts",
                    "config": {
                        "text": "来源已核对，灯还亮着。",
                        "voice": "zf_001",
                        "format": "wav",
                        "priority": "high",
                    },
                }
            ],
            "edges": [],
        }
        tts = runner.request(
            "POST",
            f"{runner.gateway}/v1/workflows/run",
            json_body={"dag": tts_dag},
            timeout=240,
        )
        if tts.status_code == 503 or "CAPABILITY_UNAVAILABLE" in tts.text:
            sc.blocked("Kokoro TTS provider", tts.text[:500])
            return
        sc.require("TTS node completed", tts.status_code == 200, tts.text[:400])
        tts_body = tts.json() if tts.is_success else {}
        output = tts_body.get("output") or {}
        tts_asset = str(output.get("tts.asset_id") or "")
        if tts_asset:
            asset_ids.append(tts_asset)
        sc.require("TTS node returned asset_id", bool(tts_asset))
        asr = runner.request(
            "POST",
            f"{runner.gateway}/v1/audio/transcriptions",
            json_body={
                "asset_id": tts_asset,
                "language": "zh",
                "priority": "normal",
            },
            timeout=240,
        )
        if asr.status_code == 503:
            sc.blocked(
                "faster-whisper ASR provider",
                f"{asr.status_code} {error_code(asr)} {asr.text[:400]}",
            )
            return
        sc.require("ASR returned 200", asr.status_code == 200, asr.text[:400])
        asr_text = str(asr.json().get("text") or "") if asr.is_success else ""
        sc.require("ASR returned non-empty text", bool(asr_text.strip()), asr_text)
        native = runner.request(
            "POST",
            f"{runner.gateway}/v1/workflows/run",
            json_body={
                "dag": {
                    "name": f"{MARKER}-tts-asr",
                    "nodes": [
                        {
                            "id": "tts",
                            "type": "tts",
                            "config": {
                                "text": "来源已核对，灯还亮着。",
                                "voice": "zf_001",
                            },
                        },
                        {
                            "id": "asr",
                            "type": "asr",
                            "config": {
                                "asset_id_from": "tts.asset_id",
                                "language": "zh",
                            },
                        },
                    ],
                    "edges": [{"from": "tts", "to": "asr"}],
                }
            },
            timeout=360,
        )
        sc.require(
            "native tts->asr DAG completed",
            native.status_code == 200,
            native.text[:500],
        )
        native_body = native.json() if native.is_success else {}
        native_output = native_body.get("output") or {}
        native_asset = str(native_output.get("tts.asset_id") or "")
        if native_asset and native_asset not in asset_ids:
            asset_ids.append(native_asset)
        sc.require("native DAG passed asset_id", bool(native_asset))
        dumped = json.dumps(native_body)
        sc.require(
            "workflow context has no base64 audio",
            "base64" not in dumped.lower(),
        )
        sc.actual.append(f"ASR 文本：{asr_text[:120]}")
        runner.capture_evidence(
            sc,
            "tts-asr-dag",
            "TTS -> ASR 原生 DAG 证据",
            {
                "tts_workflow": response_summary(tts),
                "asr": response_summary(asr),
                "native_dag": response_summary(native),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        for asset_id in set(asset_ids):
            cleanup = runner.request(
                "DELETE", f"{runner.gateway}/v1/assets/{quote(asset_id)}"
            )
            s.cleanup_notes.append(
                f"语音 asset {asset_id[:8]}… 清理 HTTP {cleanup.status_code}。"
            )
    return s


def speech_unavailable(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            16,
            "speech-unavailable",
            "语音",
            "Provider 不可用与非法输入的结构化错误",
            "验证缺少 provider 或输入非法时返回 CAPABILITY_UNAVAILABLE/INVALID_SPEECH_REQUEST，不生成静音或浏览器回退。",
            ["speech-service 当前未配置真实 ASR/TTS provider 或使用默认单机环境"],
            ["空文本请求", "不存在的 asset_id 或未配置的 ASR 能力"],
            [
                "提交空 TTS 文本。",
                "请求未配置的 ASR/不存在的 asset。",
                "检查错误 envelope 和 retryable 语义。",
            ],
            [
                "空文本返回 400 INVALID_SPEECH_REQUEST。",
                "能力缺失返回 503 CAPABILITY_UNAVAILABLE。",
                "响应不含静音成功或本地回退。",
            ],
            cleanup_notes=["只发送失败请求，没有创建成功资产。"],
        )
    )
    asset_id = ""
    asr_paused = False

    def body(sc: Scenario) -> None:
        nonlocal asset_id, asr_paused
        invalid = runner.request(
            "POST",
            f"{runner.gateway}/v1/audio/speech",
            json_body={"text": "", "voice": "zf_001", "format": "wav"},
        )
        sc.require(
            "empty TTS rejected",
            invalid.status_code == 400
            and error_code(invalid) == "INVALID_SPEECH_REQUEST",
            f"HTTP {invalid.status_code} {invalid.text[:300]}",
        )
        tts = runner.request(
            "POST",
            f"{runner.gateway}/v1/audio/speech",
            json_body={
                "text": "ERIS21 故障注入语音。",
                "voice": "zf_001",
                "format": "wav",
                "priority": "normal",
            },
            timeout=180,
        )
        if tts.is_success:
            asset_id = str(tts.json().get("asset_id") or "")
        sc.require("fault-injection TTS asset created", bool(asset_id), tts.text[:400])
        pause = subprocess.run(
            ["docker", "pause", "nexusflow-faster-whisper-1"],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
        )
        asr_paused = pause.returncode == 0
        sc.require("ASR provider fault injected", asr_paused, pause.stderr.strip())
        asr = runner.request(
            "POST",
            f"{runner.gateway}/v1/audio/transcriptions",
            json_body={
                "asset_id": asset_id,
                "language": "zh",
            },
            timeout=180,
        )
        sc.require(
            "unavailable ASR provider fails closed",
            asr.status_code == 503
            and error_code(asr) == "CAPABILITY_UNAVAILABLE",
            f"HTTP {asr.status_code} {asr.text[:300]}",
        )
        unpause = subprocess.run(
            ["docker", "unpause", "nexusflow-faster-whisper-1"],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
        )
        asr_paused = unpause.returncode != 0
        sc.require("ASR provider restored", unpause.returncode == 0, unpause.stderr.strip())
        runner.capture_evidence(
            sc,
            "speech-unavailable",
            "语音失败关闭证据",
            {
                "invalid_tts": response_summary(invalid),
                "tts_for_fault": response_summary(tts),
                "unavailable_asr": response_summary(asr),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if asr_paused:
            subprocess.run(
                ["docker", "unpause", "nexusflow-faster-whisper-1"],
                capture_output=True,
                check=False,
                text=True,
                encoding="utf-8",
            )
        if asset_id:
            cleanup = runner.request(
                "DELETE", f"{runner.gateway}/v1/assets/{quote(asset_id)}"
            )
            s.cleanup_notes.append(
                f"故障注入音频 asset 清理 HTTP {cleanup.status_code}。"
            )
    return s


def digital_human(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            17,
            "digital-human-public-case",
            "数字人与公开案例",
            "公开 /demo 的文本→TTS→口型/表情→页面输出",
            "在 headless Chromium 中操作公开快速案例，触发真实 Kokoro WAV，观察音频驱动口型并禁止 speechSynthesis 回退。",
            ["Vite preview 在 4173 端口", "Kokoro 在 9881 端口且模型哈希通过"],
            ["输入文本：你好", "公开绿色素材与 zf_001 音色"],
            [
                "打开 /demo 并等待 TTS capability。",
                "提交测试文本。",
                "观察对话新增、口型打开和完成态。",
                "拦截 speechSynthesis.speak 并确认未调用。",
            ],
            [
                "页面显示 Kokoro 模型、音色、CPU/CUDA 与许可证。",
                "文本、TTS、口型/表情和最终页面输出到达完成态。",
                "没有调用浏览器语音合成。",
            ],
            cleanup_notes=["浏览器临时上下文关闭；没有持久化测试数据。"],
        )
    )

    def body(sc: Scenario) -> None:
        page = runner.page()
        page.goto(f"{runner.demo_url}/demo")
        page.wait_for_selector(".quick-case-page")
        page.wait_for_function(
            "() => !document.querySelector('.quick-runtime-state')"
            "?.innerText.includes('检查自托管')",
            timeout=20_000,
        )
        runtime_text = page.locator(".quick-runtime-state").inner_text()
        if "CAPABILITY_UNAVAILABLE" in runtime_text or "语音运行时不可用" in runtime_text:
            sc.blocked("Kokoro public quick case", runtime_text)
            runner.screenshot_page(sc, page, "public-quick-case-unavailable")
            page.close()
            return
        initial = page.locator(".quick-line").count()
        page.evaluate(
            """() => {
                window.__eris21SpeechFallback = false;
                if (window.speechSynthesis) {
                    window.speechSynthesis.speak = () => {
                        window.__eris21SpeechFallback = true;
                    };
                }
            }"""
        )
        page.fill("#quick-case-input", "你好")
        page.locator("form.quick-input-row").evaluate(
            "form => form.requestSubmit()"
        )
        saw_mouth = False
        deadline = time.perf_counter() + 90
        final_state = ""
        while time.perf_counter() < deadline:
            caption = page.locator(".quick-stage-caption").inner_text()
            state = page.locator(".quick-runtime-state").inner_text()
            final_state = state
            saw_mouth = saw_mouth or "口型开" in caption
            if "文本、语音与表情链路完成" in state or "语音运行时不可用" in state:
                break
            page.wait_for_timeout(100)
        lines = page.locator(".quick-line").count()
        fallback = page.evaluate(
            "() => Boolean(window.__eris21SpeechFallback)"
        )
        sc.require(
            "dialog advanced", lines >= initial + 2, f"{initial} -> {lines}"
        )
        sc.require("audio drove mouth motion", saw_mouth, final_state)
        sc.require(
            "public quick case completed",
            "文本、语音与表情链路完成" in final_state,
            final_state,
        )
        sc.require("browser speech synthesis not used", not fallback)
        runner.screenshot_page(sc, page, "public-quick-case-complete")
        page.close()

    runner.run_scenario(s, body)
    return s


def persona(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            18,
            "persona-evolution-versioning",
            "数字人与公开案例",
            "人格飞升、审阅、发布、回滚与版本",
            "从合成材料入库、证据提取和人格提案开始，验证人工审阅、明确发布、"
            "公开可见、不可变版本历史以及回滚后的实际人格内容。",
            [
                "数字人 API 在 127.0.0.1:8766 运行",
                "融合栈提供真实 NexusFlow 模型、Embedding、Rerank、Qdrant 与知识检索",
                "本机回环请求具备数字人管理员权限",
            ],
            [
                "一次性 persona 名称 eris21-persona-*",
                "一次性知识库名称 eris21-*-persona-kb",
                "合成材料仅描述虚构档案管理员对来源与不确定性的态度",
            ],
            [
                "创建六段结构完整的一次性 persona，并确认版本历史为空。",
                "创建一次性知识库，将合成材料写入并等待入库任务完成。",
                "提取材料中的引用证据，生成审阅中的人格 Diff。",
                "读取审阅记录，确认提案未静默覆盖当前人格。",
                "显式批准并发布，检查基线、新版本与当前人格一致。",
                "激活人格并以公开身份读取列表和公开卡片。",
                "读取版本列表、版本详情与差异，确认历史不可变。",
                "记录回滚目标，回滚到自动基线并检查内容恢复。",
                "复查回滚版本、当前人格与最终版本链。",
                "清理本轮知识库、记忆、快照、演进记录与一次性 persona。",
            ],
            [
                "/health 返回 200，且 NexusFlow reachable/authenticated/ready 全为 true。",
                "材料 task_id 完成入库，检索证据具有 chunk_id、来源与置信度。",
                "草案状态为 draft，存在非空 Diff，发布前当前人格保持不变。",
                "首次发布自动记录 baseline，发布版本递增且引用本轮证据。",
                "公开列表可见该人格，公开卡片不泄露六段私有内容。",
                "回滚创建新版本而不改写历史，恢复内容与 baseline 六段一致。",
                "清理后 persona 读取为 404，知识库与测试记忆删除，本地演进记录为 0。",
            ],
            cleanup_notes=[],
        )
    )
    persona_base = os.environ.get(
        "ERIS21_PERSONA_BASE", "http://127.0.0.1:8766"
    ).rstrip("/")
    persona_id = ""
    knowledge_base_id = ""
    previous_active = ""

    def safe_remove_test_tree(root: Path, target: Path) -> int:
        resolved_root = root.resolve()
        resolved_target = target.resolve()
        if resolved_root not in resolved_target.parents:
            raise RuntimeError(f"cleanup target escaped {resolved_root.name}")
        if not resolved_target.exists():
            return 0
        files = sum(1 for item in resolved_target.rglob("*") if item.is_file())
        shutil.rmtree(resolved_target)
        return files

    def body(sc: Scenario) -> None:
        nonlocal persona_id, knowledge_base_id, previous_active
        try:
            probe = runner.client.get(f"{persona_base}/health", timeout=10.0)
        except Exception as exc:  # noqa: BLE001
            sc.blocked(
                "digital-human API",
                f"{persona_base}/health unreachable: {type(exc).__name__}: {exc}",
            )
            return
        sc.require(
            "digital-human /health 200",
            probe.status_code == 200,
            probe.text[:300],
        )
        if probe.status_code != 200:
            return
        health = probe.json() if probe.is_success else {}
        nexusflow = health.get("nexusflow") or {}
        sc.require(
            "NexusFlow ready and authenticated",
            health.get("ok") is True
            and nexusflow.get("reachable") is True
            and nexusflow.get("authenticated") is True
            and nexusflow.get("ready") is True,
            json.dumps(response_summary(probe).get("body", {}), ensure_ascii=False)[:1200],
        )
        tenant_id = str(nexusflow.get("tenant_id") or "")

        personas_before = runner.client.get(
            f"{persona_base}/persona/list", timeout=30.0
        )
        sc.require(
            "persona list readable",
            personas_before.status_code == 200,
            personas_before.text[:400],
        )
        if personas_before.is_success:
            previous_active = str(personas_before.json().get("active") or "_default")

        persona_id = f"{MARKER}-persona"
        created = runner.client.post(
            f"{persona_base}/persona",
            json={
                "persona_id": persona_id,
                "identity": {
                    "name": "ERIS21 Archive Guide",
                    "self_description": (
                        "A cautious archive guide who distinguishes sourced facts "
                        "from uncertain recollection."
                    ),
                    "origin": "Synthetic acceptance fixture.",
                },
                "voice": {
                    "base_tone": "calm and concise",
                    "sentence_length": "short",
                    "verbal_tics": [],
                    "forbidden_phrases": [
                        "作为一个AI助手",
                        "我是真人",
                    ],
                },
                "values": ["provenance", "honesty", "explicit uncertainty"],
                "boundaries": {
                    "refuse_when_asked_if_ai": (
                        "I am an AI persona, not a human."
                    ),
                    "sensitive_topics": ["medical diagnosis"],
                },
                "profile_private": {
                    "openness": 0.45,
                    "self_disclosure": "medium",
                    "may_ask_personal": False,
                },
                "profile_public": {
                    "openness": 0.2,
                    "self_disclosure": "low",
                    "may_ask_personal": False,
                    "must_disclose_ai": True,
                },
            },
            timeout=30.0,
        )
        sc.require(
            "persona created",
            created.status_code in {200, 201},
            created.text[:400],
        )
        if not created.is_success:
            return

        baseline = runner.client.get(
            f"{persona_base}/persona",
            params={"persona_id": persona_id},
            timeout=30.0,
        )
        sc.require(
            "persona six sections readable",
            baseline.status_code == 200
            and (baseline.json().get("raw") or {}).get("identity", {}).get("name")
            == "ERIS21 Archive Guide",
            baseline.text[:500],
        )
        baseline_raw = (baseline.json().get("raw") or {}) if baseline.is_success else {}
        baseline_description = str(
            (baseline_raw.get("identity") or {}).get("self_description") or ""
        )

        scope = {
            "persona_id": persona_id,
            "team_id": "_default",
            "profile": "private",
            "shareable": False,
        }
        versions_before = runner.client.get(
            f"{persona_base}/ascend/evolution/versions",
            params=scope,
            timeout=30.0,
        )
        sc.require(
            "version ledger starts empty",
            versions_before.status_code == 200
            and int(versions_before.json().get("count") or 0) == 0,
            versions_before.text[:400],
        )

        knowledge_base = runner.request(
            "POST",
            f"{runner.gateway}/v1/knowledge-bases",
            json_body={
                "name": f"{MARKER}-persona-kb",
                "description": "ERIS21 disposable persona evolution KB",
            },
        )
        sc.require(
            "persona knowledge base created",
            knowledge_base.status_code == 200,
            knowledge_base.text[:400],
        )
        if not knowledge_base.is_success:
            return
        knowledge_base_id = str(
            (knowledge_base.json().get("knowledge_base") or {}).get("id") or ""
        )
        sc.require(
            "persona knowledge base id returned",
            bool(knowledge_base_id),
            knowledge_base.text[:400],
        )

        material_text = (
            f"{MARKER} synthetic interview. "
            "I am the ERIS21 Archive Guide. I value provenance above fluent "
            "certainty. After an audit exposed an unsourced claim, I learned to "
            "separate evidence from recollection and name uncertainty before "
            "answering. My voice remains calm, direct, and concise."
        )
        material = runner.client.post(
            f"{persona_base}/ascend/evolution/materials",
            json={
                **scope,
                "title": f"{MARKER} synthetic provenance interview",
                "text": material_text,
                "kb_id": knowledge_base_id,
                "wait_seconds": 30,
            },
            timeout=90.0,
        )
        sc.require(
            "material ingestion request accepted",
            material.status_code == 200,
            material.text[:500],
        )
        if not material.is_success:
            return
        material_record = material.json().get("material") or {}
        material_id = str(material_record.get("material_id") or "")
        task_id = str(material_record.get("task_id") or "")
        sc.require(
            "material task id returned",
            bool(material_id and task_id),
            material.text[:500],
        )
        sc.require(
            "material classified into persona facets",
            bool(material_record.get("categories")),
            str(material_record.get("categories")),
        )

        extracted = runner.client.post(
            f"{persona_base}/ascend/evolution/materials/"
            f"{quote(material_id)}/extract",
            json={**scope, "top_k": 8, "wait_seconds": 30},
            timeout=180.0,
        )
        deadline = time.monotonic() + 150
        while (
            extracted.status_code == 400
            and "not indexed yet" in extracted.text
            and time.monotonic() < deadline
        ):
            time.sleep(2)
            extracted = runner.client.post(
                f"{persona_base}/ascend/evolution/materials/"
                f"{quote(material_id)}/extract",
                json={**scope, "top_k": 8, "wait_seconds": 30},
                timeout=180.0,
            )
        sc.require(
            "material evidence extraction 200",
            extracted.status_code == 200,
            extracted.text[:700],
        )
        if not extracted.is_success:
            return
        evidence = extracted.json().get("evidence") or {}
        evidence_items = evidence.get("items") or []
        evidence_id = str(evidence.get("evidence_id") or "")
        sc.require(
            "cited evidence ready",
            evidence.get("status") == "ready"
            and bool(evidence_id)
            and bool(evidence_items)
            and all(
                (item.get("source") or {}).get("chunk_id")
                for item in evidence_items
                if isinstance(item, dict)
            ),
            json.dumps(evidence, ensure_ascii=False)[:1500],
        )
        runner.capture_evidence(
            sc,
            "persona-material-evidence",
            "人格材料入库与引用证据",
            {
                "health": response_summary(probe),
                "material": response_summary(material),
                "evidence": response_summary(extracted),
            },
        )

        draft_response = runner.client.post(
            f"{persona_base}/ascend/evolution/drafts",
            json={
                **scope,
                "evidence_id": evidence_id,
                "instruction": (
                    "Strengthen provenance and explicit-uncertainty language. "
                    "Preserve all safety boundaries and public AI disclosure."
                ),
            },
            timeout=180.0,
        )
        sc.require(
            "persona draft created",
            draft_response.status_code == 200,
            draft_response.text[:700],
        )
        if not draft_response.is_success:
            return
        draft = draft_response.json().get("draft") or {}
        draft_id = str(draft.get("draft_id") or "")
        sc.require(
            "draft is reviewable and non-empty",
            draft.get("status") == "draft"
            and bool(str(draft.get("diff") or "").strip())
            and bool(draft_id),
            json.dumps(draft, ensure_ascii=False)[:1400],
        )
        unchanged = runner.client.get(
            f"{persona_base}/persona",
            params={"persona_id": persona_id},
            timeout=30.0,
        )
        sc.require(
            "draft did not change active persona",
            unchanged.status_code == 200
            and str(
                (
                    (unchanged.json().get("raw") or {}).get("identity") or {}
                ).get("self_description")
                or ""
            )
            == baseline_description,
            unchanged.text[:500],
        )

        reviewed = runner.client.get(
            f"{persona_base}/ascend/evolution/drafts/{quote(draft_id)}",
            params=scope,
            timeout=30.0,
        )
        sc.require(
            "draft review readback",
            reviewed.status_code == 200
            and (reviewed.json() or {}).get("status") == "draft",
            reviewed.text[:500],
        )
        runner.capture_evidence(
            sc,
            "persona-review",
            "人格飞升提案审阅态",
            {
                "draft": response_summary(draft_response),
                "review_readback": response_summary(reviewed),
                "active_persona_before_approval": response_summary(unchanged),
            },
        )

        published = runner.client.post(
            f"{persona_base}/ascend/evolution/drafts/{quote(draft_id)}/publish",
            json={**scope, "note": f"{MARKER} explicit human approval"},
            timeout=180.0,
        )
        sc.require(
            "approved draft published",
            published.status_code == 200,
            published.text[:700],
        )
        if not published.is_success:
            return
        published_body = published.json()
        version = published_body.get("version") or {}
        published_version_id = str(version.get("version_id") or "")
        baseline_version_id = str(version.get("base_version_id") or "")
        sc.require(
            "published version and baseline recorded",
            version.get("status") == "published"
            and int(version.get("version_no") or 0) == 2
            and bool(published_version_id and baseline_version_id)
            and bool((version.get("rollback_point") or {}).get("snapshot_id"))
            and bool(version.get("source_evidence")),
            json.dumps(version, ensure_ascii=False)[:1600],
        )

        active = runner.client.get(
            f"{persona_base}/persona",
            params={"persona_id": persona_id},
            timeout=30.0,
        )
        active_raw = (active.json().get("raw") or {}) if active.is_success else {}
        published_sections = version.get("six_sections") or {}
        compared_sections = (
            "identity",
            "voice",
            "values",
            "boundaries",
            "memory_policy",
            "profiles",
        )

        def comparable_sections(raw: Any) -> dict[str, Any]:
            value = json.loads(json.dumps(raw or {}, ensure_ascii=False))
            voice = value.get("voice")
            if isinstance(voice, dict):
                voice.setdefault("examples", [])
            profiles = value.get("profiles")
            if isinstance(profiles, dict):
                for profile in profiles.values():
                    if isinstance(profile, dict):
                        profile.setdefault("allow_topics", [])
                        profile.setdefault("deny_topics", [])
                        profile.setdefault("must_disclose_ai", False)
            return {
                section: value.get(section)
                for section in compared_sections
            }

        published_diff = [
            section
            for section in compared_sections
            if comparable_sections(active_raw).get(section)
            != comparable_sections(published_sections).get(section)
        ]
        sc.require(
            "published content is active",
            active.status_code == 200
            and not published_diff,
            f"mismatched sections={published_diff}; "
            f"active_profiles={json.dumps(comparable_sections(active_raw).get('profiles'), ensure_ascii=False)}; "
            f"version_profiles={json.dumps(comparable_sections(published_sections).get('profiles'), ensure_ascii=False)}",
        )
        activated = runner.client.post(
            f"{persona_base}/persona/activate",
            json={"persona_id": persona_id},
            timeout=30.0,
        )
        sc.require(
            "persona activated",
            activated.status_code == 200
            and (activated.json() or {}).get("active") == persona_id,
            activated.text[:400],
        )
        public_headers = {"X-Session-Token": "eris21-invalid-public-probe"}
        public_list = runner.client.get(
            f"{persona_base}/persona/list",
            headers=public_headers,
            timeout=30.0,
        )
        public_card = runner.client.get(
            f"{persona_base}/persona",
            params={"persona_id": persona_id},
            headers=public_headers,
            timeout=30.0,
        )
        public_rows = (
            public_list.json().get("personas") or []
            if public_list.is_success
            else []
        )
        sc.require(
            "published persona publicly visible",
            public_list.status_code == 200
            and any(
                row.get("persona_id") == persona_id
                for row in public_rows
                if isinstance(row, dict)
            )
            and public_card.status_code == 200
            and (public_card.json().get("public_card") or {}).get("name")
            == "ERIS21 Archive Guide"
            and public_card.json().get("raw") == {},
            public_card.text[:600],
        )
        runner.capture_evidence(
            sc,
            "persona-published",
            "人格飞升发布完成态",
            {
                "publish": response_summary(published),
                "active_version": response_summary(active),
                "activation": response_summary(activated),
            },
        )
        runner.capture_evidence(
            sc,
            "persona-public-active",
            "人格公开列表与公开卡片生效态",
            {
                "public_list": response_summary(public_list),
                "public_card": response_summary(public_card),
            },
        )

        versions_after = runner.client.get(
            f"{persona_base}/ascend/evolution/versions",
            params=scope,
            timeout=30.0,
        )
        version_rows = (
            versions_after.json().get("versions") or []
            if versions_after.is_success
            else []
        )
        sc.require(
            "published and baseline versions listed",
            versions_after.status_code == 200
            and int(versions_after.json().get("count") or 0) == 2
            and any(
                item.get("version_id") == baseline_version_id
                and item.get("status") == "baseline"
                for item in version_rows
                if isinstance(item, dict)
            )
            and any(
                item.get("version_id") == published_version_id
                for item in version_rows
                if isinstance(item, dict)
            ),
            versions_after.text[:900],
        )
        baseline_version = runner.client.get(
            f"{persona_base}/ascend/evolution/versions/"
            f"{quote(baseline_version_id)}",
            params=scope,
            timeout=30.0,
        )
        published_version = runner.client.get(
            f"{persona_base}/ascend/evolution/versions/"
            f"{quote(published_version_id)}",
            params=scope,
            timeout=30.0,
        )
        sc.require(
            "version details preserve baseline and published diff",
            baseline_version.status_code == 200
            and published_version.status_code == 200
            and baseline_version.json().get("status") == "baseline"
            and published_version.json().get("base_version_id")
            == baseline_version_id
            and bool(str(published_version.json().get("diff") or "").strip())
            and bool(published_version.json().get("sha256")),
            published_version.text[:900],
        )
        runner.capture_evidence(
            sc,
            "persona-version-diff",
            "人格基线、发布版本与 Diff",
            {
                "versions": response_summary(versions_after),
                "baseline": response_summary(baseline_version),
                "published": response_summary(published_version),
            },
        )
        runner.capture_evidence(
            sc,
            "persona-rollback-confirmation",
            "回滚目标确认态",
            {
                "rollback_target": baseline_version_id,
                "current_version": published_version_id,
                "baseline": response_summary(baseline_version),
                "current": response_summary(published_version),
            },
        )

        rolled = runner.client.post(
            f"{persona_base}/ascend/evolution/versions/"
            f"{quote(baseline_version_id)}/rollback",
            json={**scope, "note": f"{MARKER} restore baseline"},
            timeout=120.0,
        )
        sc.require(
            "rollback request completed",
            rolled.status_code == 200,
            rolled.text[:700],
        )
        if not rolled.is_success:
            return
        rollback_version = rolled.json().get("version") or {}
        sc.require(
            "rollback appended a new immutable version",
            rollback_version.get("status") == "rollback"
            and rollback_version.get("restored_version_id") == baseline_version_id
            and int(rollback_version.get("version_no") or 0) == 3
            and bool(rollback_version.get("sha256")),
            json.dumps(rollback_version, ensure_ascii=False)[:1500],
        )
        restored = runner.client.get(
            f"{persona_base}/persona",
            params={"persona_id": persona_id},
            timeout=30.0,
        )
        restored_raw = (restored.json().get("raw") or {}) if restored.is_success else {}
        baseline_sections = baseline_version.json().get("six_sections") or {}
        rollback_diff = [
            section
            for section in compared_sections
            if comparable_sections(restored_raw).get(section)
            != comparable_sections(baseline_sections).get(section)
        ]
        sc.require(
            "rollback restored baseline content",
            restored.status_code == 200
            and not rollback_diff,
            f"mismatched sections={rollback_diff}; "
            f"active_profiles={json.dumps(comparable_sections(restored_raw).get('profiles'), ensure_ascii=False)}; "
            f"version_profiles={json.dumps(comparable_sections(baseline_sections).get('profiles'), ensure_ascii=False)}",
        )
        versions_final = runner.client.get(
            f"{persona_base}/ascend/evolution/versions",
            params=scope,
            timeout=30.0,
        )
        sc.require(
            "final version chain has baseline, publish, and rollback",
            versions_final.status_code == 200
            and int(versions_final.json().get("count") or 0) == 3
            and any(
                item.get("version_id") == rollback_version.get("version_id")
                for item in versions_final.json().get("versions") or []
                if isinstance(item, dict)
            ),
            versions_final.text[:900],
        )
        runner.capture_evidence(
            sc,
            "persona-rollback-complete",
            "人格回滚完成与基线恢复态",
            {
                "rollback": response_summary(rolled),
                "restored_active_persona": response_summary(restored),
                "final_versions": response_summary(versions_final),
            },
        )
        runner.capture_evidence(
            sc,
            "persona-version-history",
            "人格最终版本历史",
            {
                "baseline_version_id": baseline_version_id,
                "published_version_id": published_version_id,
                "rollback_version_id": rollback_version.get("version_id"),
                "versions": response_summary(versions_final),
                "current_persona": response_summary(restored),
            },
        )

        # Keep the immutable proof above, then clean only this unique fixture.
        runner.client.post(
            f"{persona_base}/persona/activate",
            json={"persona_id": persona_id},
            timeout=30.0,
        )
        memories = runner.client.get(
            f"{persona_base}/memory/list",
            params={"kind": "all", "limit": 200},
            timeout=60.0,
        )
        memory_rows = (
            [
                item
                for item in memories.json().get("items") or []
                if isinstance(item, dict) and item.get("persona_id") == persona_id
            ]
            if memories.is_success
            else []
        )
        memory_deletes = []
        for item in memory_rows:
            table = str(item.get("kind") or "")
            row_id = str(item.get("id") or "")
            if table in {"episodic", "semantic"} and row_id:
                memory_deletes.append(
                    runner.client.delete(
                        f"{persona_base}/memory/{quote(table)}/{quote(row_id)}",
                        timeout=60.0,
                    )
                )
        memories_after = runner.client.get(
            f"{persona_base}/memory/list",
            params={"kind": "all", "limit": 200},
            timeout=60.0,
        )
        remaining_memories = (
            [
                item
                for item in memories_after.json().get("items") or []
                if isinstance(item, dict) and item.get("persona_id") == persona_id
            ]
            if memories_after.is_success
            else [{"id": "unreadable"}]
        )
        sc.require(
            "test memories deleted",
            not remaining_memories
            and all(response.status_code == 200 for response in memory_deletes),
            f"deleted={len(memory_deletes)}, remaining={len(remaining_memories)}",
        )

        snapshots = runner.client.get(
            f"{persona_base}/persona/snapshots",
            params={"persona_id": persona_id},
            timeout=60.0,
        )
        snapshot_ids = [
            str(item.get("snapshot_id") or "")
            for item in (
                snapshots.json().get("snapshots") or []
                if snapshots.is_success
                else []
            )
            if isinstance(item, dict)
        ]
        snapshot_root = (
            ROOT / "alt-cunningham" / "ldt-mvp" / "data" / "backups" / "snapshots"
        )
        removed_snapshot_files = 0
        for snapshot_id in snapshot_ids:
            target = snapshot_root / snapshot_id
            meta_path = target / "meta.json"
            if not meta_path.is_file() or not snapshot_id:
                continue
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("persona_id") == persona_id:
                removed_snapshot_files += safe_remove_test_tree(snapshot_root, target)

        evolution_root = (
            ROOT / "alt-cunningham" / "ldt-mvp" / "data" / "backups" / "evolution"
        )
        evolution_scope = (
            evolution_root
            / hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:32]
            / hashlib.sha256(b"local").hexdigest()[:32]
            / persona_id
        )
        removed_evolution_files = safe_remove_test_tree(
            evolution_root, evolution_scope
        )

        cleanup_persona = runner.client.delete(
            f"{persona_base}/persona/{quote(persona_id)}", timeout=30.0
        )
        gone = runner.client.get(
            f"{persona_base}/persona",
            params={"persona_id": persona_id},
            timeout=30.0,
        )
        sc.require(
            "one-off persona deleted",
            cleanup_persona.status_code == 200 and gone.status_code == 404,
            f"delete HTTP {cleanup_persona.status_code}, readback HTTP {gone.status_code}",
        )
        cleanup_kb = runner.request(
            "DELETE",
            f"{runner.gateway}/v1/knowledge-bases/{quote(knowledge_base_id)}",
        )
        gone_kb = runner.request(
            "GET",
            f"{runner.gateway}/v1/knowledge-bases/{quote(knowledge_base_id)}",
        )
        sc.require(
            "one-off knowledge base deleted",
            cleanup_kb.status_code == 200 and gone_kb.status_code == 404,
            f"delete HTTP {cleanup_kb.status_code}, readback HTTP {gone_kb.status_code}",
        )
        restore_active = runner.client.post(
            f"{persona_base}/persona/activate",
            json={"persona_id": previous_active or "_default"},
            timeout=30.0,
        )
        sc.record(
            "previous active persona restored",
            restore_active.status_code == 200,
            restore_active.text[:300],
        )
        s.cleanup_notes.append(
            f"删除一次性 persona 与知识库并回读 404；"
            f"删除 {len(memory_deletes)} 条测试记忆，"
            f"剩余 0；清理 {len(snapshot_ids)} 个测试快照目录"
            f"（{removed_snapshot_files} 个文件）和 "
            f"{removed_evolution_files} 个本地演进记录文件。"
        )

    runner.run_scenario(s, body)
    if not persona_id:
        s.cleanup_notes.append("场景未创建 persona，无本轮对象需清理。")
    return s


def admin_boundary(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            19,
            "admin-boundary",
            "管理入口与缺口",
            "内嵌管理入口、未授权 404 与公开树边界",
            "验证未登录访问管理台伪装为 404，管理员可进入，同时未知页面返回产品 404。",
            ["单机融合栈已启动"],
            ["匿名访问 /admin/engine/", "管理员浏览器会话", "不存在的公开页面"],
            [
                "匿名请求管理入口并记录状态。",
                "登录后打开内嵌管理入口。",
                "打开不存在的学习者页面。",
            ],
            [
                "匿名访问管理入口返回 404，不泄露管理入口存在性。",
                "管理员可看到并使用内嵌控制台。",
                "公开未知页面返回产品内 404 页面。",
            ],
            cleanup_notes=["只读场景。"],
        )
    )

    def body(sc: Scenario) -> None:
        anonymous = httpx_get_anonymous(f"{runner.base_url}/admin/engine/")
        sc.require(
            "anonymous admin request hidden as 404",
            anonymous.status_code == 404,
            f"HTTP {anonymous.status_code}",
        )
        anonymous_context = runner.browser.new_context(
            viewport={"width": 1440, "height": 1000},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        page = anonymous_context.new_page()
        anonymous_page = page.goto(
            f"{runner.base_url}/admin/engine/", wait_until="domcontentloaded"
        )
        sc.require(
            "anonymous browser hidden as 404",
            anonymous_page is not None and anonymous_page.status == 404,
            f"status={anonymous_page.status if anonymous_page else 'none'}",
        )
        runner.screenshot_page(sc, page, "anonymous-admin-404")
        anonymous_context.close()
        runner.context.clear_cookies()
        runner.login_browser()
        authenticated = runner.request("GET", "/admin/engine/")
        sc.require(
            "authenticated admin entry 200",
            authenticated.status_code == 200,
            f"HTTP {authenticated.status_code}",
        )
        console = runner.capture_ui(
            sc,
            "/admin/engine/",
            "authenticated-admin-console",
            ready="body",
        )
        sc.require(
            "authenticated console content rendered",
            "NexusFlow" in str(console.get("body_text") or ""),
            str(console)[:400],
        )
        not_found = runner.capture_ui(
            sc,
            f"/{MARKER}-missing-page",
            "public-not-found",
            ready="body",
        )
        sc.require(
            "public not-found page rendered",
            "404" in str(not_found.get("body_text") or ""),
            str(not_found),
        )
        runner.capture_evidence(
            sc,
            "admin-boundary-evidence",
            "管理入口权限边界证据",
            {
                "anonymous_status": anonymous.status_code,
                "authenticated_status": authenticated.status_code,
                "console": console,
                "not_found": not_found,
            },
        )

    runner.run_scenario(s, body)
    return s


def ha_cross_replica(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            20,
            "ha-cross-replica",
            "平台基础与身份",
            "HA 跨副本身份、共享限流与业务请求",
            "通过稳定 edge 访问双副本服务，验证身份、令牌失效和 API Key 限流跨副本一致。",
            ["HA 项目具备两个 Gateway/Auth/User/Query/Worker 副本", "HA edge 在 18080"],
            ["临时用户与 API Key 使用 eris21- 前缀", "由现有 verify_local_ha.py 实际执行"],
            [
                "运行双副本启动检查。",
                "执行 verify_local_ha.py。",
                "记录跨副本响应头、限流状态和资源清理。",
            ],
            [
                "所有应用副本健康且 edge /health 返回 200。",
                "跨副本请求命中至少两个副本。",
                "共享限流不被副本数放大，旧令牌在任一副本立即失效。",
            ],
            automation=(
                "powershell -NoProfile -ExecutionPolicy Bypass -File "
                "./code_learning/scripts/ha/local_ha.ps1 -Action verify -Replicas 2"
            ),
            cleanup_notes=["HA harness 清理一次性用户、API Key、知识库和上传任务。"],
        )
    )

    def body(sc: Scenario) -> None:
        health = runner.client.get(f"{runner.ha_url}/health", timeout=15.0)
        if health.status_code != 200:
            sc.blocked(
                "HA edge health",
                f"HTTP {health.status_code}: {health.text[:300]}",
            )
            return
        script = (
            runner_git_root()
            / "code_learning"
            / "scripts"
            / "ha"
            / "verify_local_ha.py"
        )
        env = os.environ.copy()
        env.update(ENV)
        verified = subprocess.run(
            [
                "python",
                str(script),
                "--url",
                runner.ha_url,
                "--password-env",
                "SEED_ADMIN_PASSWORD",
            ],
            cwd=str(script.parents[3]),
            check=False,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=600,
        )
        sc.require(
            "HA verifier completed",
            verified.returncode == 0,
            verified.stderr[-500:] if verified.returncode else "",
        )
        try:
            report = json.loads(verified.stdout)
        except Exception:  # noqa: BLE001
            report = {"raw": verified.stdout[-1200:]}
        checks = report.get("checks") or []
        sc.require(
            "HA report has checks",
            bool(checks),
            str(report)[:400],
        )
        sc.require(
            "cross-replica identity and rate-limit checks",
            any("cross_replica" in item.get("name", "") for item in checks)
            and any("rate_limit" in item.get("name", "") for item in checks),
            str([item.get("name") for item in checks]),
        )
        runner.capture_evidence(
            sc,
            "ha-cross-replica",
            "HA 跨副本身份、限流与业务闭环",
            report,
        )

    runner.run_scenario(s, body)
    return s


def ha_recovery(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            21,
            "ha-fault-recovery",
            "平台基础与工作流",
            "HA 滚动替换、Redis 故障与 Webhook 幂等",
            "在持续业务负载下替换应用副本，并验证 Redis 故障关闭、恢复与新任务/事件跨副本一致。",
            ["HA 双副本全部健康", "故障演练脚本可用"],
            ["使用现有 HA verifier 的临时数据；不写生产资源", "滚动目标为 12 个应用副本"],
            [
                "对 Redis 注入 pause，检查业务和 Gateway 请求均 503。",
                "恢复 Redis 并确认请求恢复 200。",
                "滚动替换 Gateway/Auth/User/Query/Worker/Backend 副本。",
                "读取 HA verifier 的 Webhook 幂等和上传结果。",
            ],
            [
                "Redis 故障时安全请求 fail-closed，恢复后自动可用。",
                "单副本终止后 Compose 恢复并重新接流。",
                "持续负载无未处理 5xx，Webhook 重复事件只落一条。",
            ],
            automation=(
                "powershell -NoProfile -ExecutionPolicy Bypass -File "
                "./code_learning/scripts/ha/local_ha.ps1 -Action redis-fault; "
                "./code_learning/scripts/ha/local_ha.ps1 -Action rolling"
            ),
            cleanup_notes=["故障演练恢复所有暂停/停止的容器；不删除 HA 数据卷。"],
        )
    )

    def body(sc: Scenario) -> None:
        health = runner.client.get(f"{runner.ha_url}/health", timeout=15.0)
        if health.status_code != 200:
            sc.blocked(
                "HA prerequisite",
                f"HA edge health HTTP {health.status_code}",
            )
            return
        env = os.environ.copy()
        env.update(ENV)
        script = (
            runner_git_root()
            / "code_learning"
            / "scripts"
            / "ha"
            / "ha_fault_drill.py"
        )
        reports: dict[str, object] = {}
        for action in ("redis", "rolling"):
            completed = subprocess.run(
                [
                    "python",
                    str(script),
                    "--url",
                    runner.ha_url,
                    "--action",
                    action,
                ],
                cwd=str(script.parents[3]),
                check=False,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=900,
            )
            sc.require(
                f"HA {action} drill completed",
                completed.returncode == 0,
                completed.stderr[-500:] if completed.returncode else "",
            )
            try:
                reports[action] = json.loads(completed.stdout)
            except Exception:  # noqa: BLE001
                reports[action] = {"raw": completed.stdout[-1500:]}
        runner.capture_evidence(
            sc,
            "ha-fault-recovery",
            "HA 故障与恢复证据",
            reports,
        )

    runner.run_scenario(s, body)
    return s


def httpx_get_anonymous(url: str):
    import httpx

    with httpx.Client(follow_redirects=False, timeout=15.0) as client:
        return client.get(url)


def runner_git_root():
    from eris21_core import ROOT

    return ROOT
