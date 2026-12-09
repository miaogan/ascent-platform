"""Seeds a local NexusFlow stack with demo knowledge, users and platform data.

Creates (idempotently):
  * a knowledge base ("示例知识库") and uploads examples/demo/docs/*.md
  * read-only and editor demo users, granted kb:viewer / kb:editor
  * an API key for the OpenAI-compatible endpoint (plaintext printed once)
  * a sample hybrid search and a sample chat turn to prove the stack works
  * a default-KB document, a reference KB, workflow definitions/versions/runs,
    a sandbox SubAgent, webhooks + a test delivery, extra API keys, a data
    connector, demo feedback/corrections, and demo approvals/audit events
    (disable with --skip-platform)

Only the Python standard library is required. The approvals/audit step uses
`docker exec` against the compose Postgres container when available.

Usage:
    python scripts/seed_demo_data.py
    python scripts/seed_demo_data.py --skip-users --skip-api-key
    python scripts/seed_demo_data.py --skip-platform
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT / "examples" / "demo" / "docs"
DEMO_ROOT = ROOT / "examples" / "demo"
MANIFEST_PATH = DEMO_ROOT / "manifest.json"
SECRETS_DIR = ROOT / "deploy" / "secrets"
DEMO_API_KEY_FILE = SECRETS_DIR / "demo-api-key.txt"
DEMO_KB_NAME = "示例知识库"
DEMO_PASSWORD_DEFAULT = "Demo@12345"
OTHER_TENANT = "demo_other"
OTHER_TENANT_ADMIN = "demo-other-admin"


def env_value(key: str, default: str = "") -> str:
    if key in os.environ:
        return os.environ[key]
    path = ROOT / "deploy" / ".env"
    if path.is_file():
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


GATEWAY = os.environ.get(
    "NF_GATEWAY", f"http://127.0.0.1:{env_value('GATEWAY_PUBLISH_PORT', '8080')}"
)
ADMIN = env_value("SEED_ADMIN_USERNAME", "admin")
PASSWORD = env_value("SEED_ADMIN_PASSWORD", "admin123")
HUB = os.environ.get(
    "NF_AGENT_HUB", f"http://127.0.0.1:{env_value('AGENT_HUB_PUBLISH_PORT', '8001')}"
)
HUB_TOKEN = env_value("AGENT_HUB_ADMIN_TOKEN", "nexusflow-agent-admin")
PG_CONTAINER = os.environ.get("NF_PG_CONTAINER", "nexusflow-postgres-1")
PG_USER = env_value("POSTGRES_USER", "nexusflow")
PG_DB = env_value("POSTGRES_DB", "nexusflow")


def request(
    method: str,
    url: str,
    token: str | None = None,
    payload: dict | list | None = None,
    raw: bytes | None = None,
    content_type: str | None = None,
    timeout: float = 120,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, object]:
    data = raw
    headers: dict[str, str] = dict(extra_headers or {})
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if content_type:
        headers["Content-Type"] = content_type
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode(errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        status = exc.code
    except Exception as exc:  # noqa: BLE001 - surface network errors to the caller
        return 0, f"{type(exc).__name__}: {exc}"
    try:
        return status, json.loads(body)
    except json.JSONDecodeError:
        return status, body


def fail(message: str) -> None:
    print(f"[ERROR] {message}", file=sys.stderr)
    raise SystemExit(2)


def login(
    tenant_id: str = env_value("SEED_TENANT_ID", "code_learning"),
    username: str = "",
) -> str:
    login_user = username or (
        OTHER_TENANT_ADMIN if tenant_id == OTHER_TENANT else ADMIN
    )
    payload = {"username": login_user, "password": PASSWORD}
    if tenant_id:
        payload["tenant_id"] = tenant_id
    status, body = request(
        "POST", GATEWAY + "/v1/auth/login",
        payload=payload, timeout=30,
    )
    token = body.get("access_token", "") if isinstance(body, dict) else ""
    if status != 200 and tenant_id not in {"", "default"}:
        fallback_token = ""
        fallback_password = ""
        for candidate in dict.fromkeys((PASSWORD, "admin123")):
            fallback_status, fallback_body = request(
                "POST",
                GATEWAY + "/v1/auth/login",
                payload={
                    "tenant_id": "default",
                    "username": ADMIN,
                    "password": candidate,
                },
                timeout=30,
            )
            fallback_token = (
                fallback_body.get("access_token", "")
                if isinstance(fallback_body, dict)
                else ""
            )
            if fallback_status == 200 and fallback_token:
                fallback_password = candidate
                break
        if fallback_token:
            if fallback_password != PASSWORD:
                change_status, change_body = request(
                    "POST",
                    GATEWAY + "/v1/auth/change-password",
                    token=fallback_token,
                    payload={
                        "old_password": fallback_password,
                        "new_password": PASSWORD,
                    },
                    timeout=30,
                )
                if change_status not in {200, 204}:
                    fail(
                        f"align default tenant admin password failed "
                        f"({change_status}): {change_body}"
                    )
            sync_admin_password_hash(
                "default",
                tenant_id,
                OTHER_TENANT_ADMIN if tenant_id == OTHER_TENANT else ADMIN,
            )
            for _ in range(10):
                time.sleep(0.5)
                status, body = request(
                    "POST", GATEWAY + "/v1/auth/login",
                    payload=payload, timeout=30,
                )
                token = body.get("access_token", "") if isinstance(body, dict) else ""
                if status == 200 and token:
                    break
    if status != 200 or not token:
        fail(f"admin login failed ({status}): {body}")
    return token


def sync_admin_password_hash(
    source_tenant: str,
    target_tenant: str,
    target_username: str = ADMIN,
) -> None:
    """Repair a stale local demo tenant from the working seed-admin hash."""
    if not shutil.which("docker"):
        return
    sql = """
    UPDATE identity_users AS target
       SET password_hash = source.password_hash,
           pwd_version = source.pwd_version,
           updated_at = NOW()
      FROM identity_users AS source
     WHERE target.tenant_id = :'target_tenant'
       AND lower(target.username) = lower(:'target_username')
       AND source.tenant_id = :'source_tenant'
       AND lower(source.username) = lower(:'admin');
    """
    result = subprocess.run(
        [
            "docker", "exec", PG_CONTAINER, "psql", "-U", PG_USER, "-d", PG_DB,
            "-v", "ON_ERROR_STOP=1",
            "-v", f"source_tenant={source_tenant}",
            "-v", f"target_tenant={target_tenant}",
            "-v", f"target_username={target_username}",
            "-v", f"admin={ADMIN}",
        ],
        check=False,
        input=sql,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode == 0:
        print(f"[users] aligned local seed admin for tenant {target_tenant}")

def multipart(filename: str, content: bytes, kb_id: str) -> tuple[bytes, str]:
    boundary = "----nexusflow-demo-" + uuid.uuid4().hex
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {content_type_for(filename)}\r\n\r\n"
    ).encode() + content + (
        f"\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="kb_id"\r\n\r\n'
        f"{kb_id}\r\n--{boundary}--\r\n"
    ).encode()
    return body, f"multipart/form-data; boundary={boundary}"


def content_type_for(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    return {
        ".csv": "text/csv",
        ".md": "text/markdown",
        ".pdf": "application/pdf",
        ".txt": "text/plain",
    }.get(suffix, "application/octet-stream")


def load_manifest() -> dict:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        fail(f"unsupported demo manifest schema in {MANIFEST_PATH}")
    if not manifest.get("documents"):
        fail(f"demo manifest has no documents: {MANIFEST_PATH}")
    return manifest


def minimal_text_pdf(text: str) -> bytes:
    """Render deterministic ASCII text into a one-page PDF."""
    escaped_lines: list[str] = []
    for raw in text.splitlines():
        words = raw.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").split()
        line = ""
        for word in words:
            if len(line) + len(word) + 1 > 78:
                escaped_lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        escaped_lines.append(line)
    commands = ["BT /F1 10 Tf 54 742 Td"]
    for index, line in enumerate(escaped_lines[:58]):
        if index:
            commands.append("0 -12 Td")
        commands.append(f"({line}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    document = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(document))
        document.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(document)
    document.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    document.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        document.extend(f"{offset:010d} 00000 n \n".encode())
    document.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(document)


def materialize_document(document: dict) -> bytes:
    source = document.get("source_path")
    path = DEMO_ROOT / str(source or document["path"])
    if not path.is_file():
        fail(f"manifest document does not exist: {path}")
    if document.get("format") == "pdf":
        return minimal_text_pdf(path.read_text(encoding="utf-8"))
    return path.read_bytes()


def document_fingerprint(document: dict) -> str:
    return hashlib.sha256(materialize_document(document)).hexdigest()


def delete_demo_task(token: str, kb_id: str, task_id: str) -> None:
    status, body = request(
        "DELETE",
        GATEWAY
        + f"/v1/tasks/{urllib.parse.quote(task_id)}?kb_id={urllib.parse.quote(kb_id)}",
        token=token,
    )
    if status != 200:
        fail(f"delete demo task {task_id} failed ({status}): {body}")


def ensure_kb(token: str, name: str) -> str:
    status, body = request("GET", GATEWAY + "/v1/knowledge-bases", token=token)
    items = body.get("knowledge_bases", []) if isinstance(body, dict) else []
    for item in items:
        if item.get("name") == name:
            print(f"[kb] reuse existing knowledge base: {name} ({item.get('id')})")
            return str(item.get("id"))
    status, body = request(
        "POST", GATEWAY + "/v1/knowledge-bases", token=token,
        payload={"name": name, "description": "NexusFlow 示例数据（可安全删除）"},
    )
    kb_id = str(((body or {}).get("knowledge_base") or {}).get("id") or "")
    if status != 200 or not kb_id:
        fail(f"create knowledge base failed ({status}): {body}")
    print(f"[kb] created knowledge base: {name} ({kb_id})")
    return kb_id


def list_tasks(token: str, kb_id: str) -> list[dict]:
    status, body = request(
        "GET", GATEWAY + f"/v1/tasks?kb_id={urllib.parse.quote(kb_id)}&limit=500", token=token,
    )
    if status != 200 or not isinstance(body, dict):
        fail(f"list tasks failed ({status}): {body}")
    return body.get("tasks", [])


def upload_docs(token: str, kb_id: str) -> list[str]:
    manifest = load_manifest()
    documents = [
        item for item in manifest["documents"]
        if item.get("tenant") == "primary"
        and item.get("knowledge_base") == "demo_main"
    ]
    if not documents:
        fail(f"no primary demo documents in {MANIFEST_PATH}")
    existing = {
        str(task.get("file_name")): task for task in list_tasks(token, kb_id)
    }
    uploaded: list[str] = []
    for document in documents:
        filename = str(document["file_name"])
        current = existing.get(filename)
        state = str((current or {}).get("status") or "")
        if state == "COMPLETED":
            if str(current.get("content_hash") or "") == document_fingerprint(document):
                print(f"[docs] reuse completed document: {filename}")
                continue
            delete_demo_task(token, kb_id, str(current.get("task_id") or ""))
            print(f"[docs] replaced changed document: {filename}")
        if current and state == "FAILED":
            task_id = str(current.get("task_id") or "")
            status, body = request(
                "POST",
                GATEWAY
                + f"/v1/tasks/{urllib.parse.quote(task_id)}/retry?kb_id={urllib.parse.quote(kb_id)}",
                token=token,
            )
            if status != 202:
                fail(f"retry failed document {filename} failed ({status}): {body}")
            uploaded.append(task_id)
            print(f"[docs] retrying failed document: {filename} -> task {task_id}")
            continue
        if current and state in {"PENDING", "PARSING", "INDEXING"}:
            task_id = str(current.get("task_id") or "")
            uploaded.append(task_id)
            print(f"[docs] waiting for existing document: {filename} ({state})")
            continue
        payload = materialize_document(document)
        raw, ctype = multipart(filename, payload, kb_id)
        status, body = request(
            "POST", GATEWAY + "/v1/files", token=token, raw=raw, content_type=ctype, timeout=180,
        )
        task_id = str((body or {}).get("task_id") or "") if isinstance(body, dict) else ""
        if status != 202 or not task_id:
            fail(f"upload {filename} failed ({status}): {body}")
        uploaded.append(task_id)
        print(
            f"[docs] uploaded {filename} ({document.get('format')}, "
            f"sha256={document_fingerprint(document)[:12]}) -> task {task_id}"
        )
    return uploaded


def wait_for_tasks(token: str, kb_id: str, task_ids: list[str]) -> None:
    pending = set(task_ids)
    timeout = float(os.environ.get("NF_TASK_TIMEOUT", "600"))
    deadline = time.time() + timeout
    while pending and time.time() < deadline:
        for task_id in list(pending):
            _status, body = request(
                "GET",
                GATEWAY + f"/v1/tasks/{task_id}?kb_id={urllib.parse.quote(kb_id)}",
                token=token, timeout=30,
            )
            state = str((body or {}).get("status", "")) if isinstance(body, dict) else ""
            if state == "COMPLETED":
                pending.discard(task_id)
            elif state == "FAILED":
                error = (body or {}).get("error_msg", "")
                fail(f"task {task_id} failed: {error}")
        if pending:
            time.sleep(3)
    if pending:
        fail(f"tasks did not finish in {timeout:.0f}s: {sorted(pending)}")
    if task_ids:
        print(f"[docs] parsed and indexed {len(task_ids)} document(s)")


def reset_incomplete_documents(token: str, kb_id: str) -> None:
    """Delete only manifest-owned tasks that never reached COMPLETED."""
    manifest = load_manifest()
    names = {
        str(item["file_name"])
        for item in manifest["documents"]
        if item.get("tenant") == "primary"
        and item.get("knowledge_base") == "demo_main"
    }
    removed = 0
    for task in list_tasks(token, kb_id):
        if (
            str(task.get("file_name") or "") in names
            and str(task.get("status") or "") != "COMPLETED"
        ):
            delete_demo_task(token, kb_id, str(task.get("task_id") or ""))
            removed += 1
    print(f"[docs] removed {removed} incomplete demo task(s)")


def ensure_user(token: str, username: str, password: str, roles: list[str]) -> str:
    status, body = request(
        "GET", GATEWAY + f"/v1/users?query={urllib.parse.quote(username)}&limit=50", token=token,
    )
    users = (body.get("users") or []) if isinstance(body, dict) else []
    for user in users:
        if user.get("username") == username:
            print(f"[users] reuse existing user: {username}")
            return str(user.get("id"))
    status, body = request(
        "POST", GATEWAY + "/v1/users", token=token,
        payload={"username": username, "password": password, "roles": roles},
    )
    user = (body or {}).get("user") or {}
    user_id = str(user.get("id") or "")
    if status not in (200, 201) or not user_id:
        fail(f"create user {username} failed ({status}): {body}")
    print(f"[users] created {username} with roles {roles}")
    return user_id


def grant_kb(token: str, kb_id: str, user_id: str, permission: str) -> None:
    status, body = request(
        "POST", GATEWAY + f"/v1/knowledge-bases/{kb_id}/permissions", token=token,
        payload={"subject_type": "user", "subject_id": user_id, "permission": permission},
    )
    if status != 200:
        fail(f"grant {permission} failed ({status}): {body}")
    print(f"[users] granted {permission} on the demo KB")


def ensure_api_key(token: str, kb_id: str) -> str:
    status, body = request("GET", GATEWAY + "/v1/api-keys", token=token)
    keys = body.get("api_keys", []) if isinstance(body, dict) else []
    if any(key.get("name") == "demo-openai" for key in keys):
        print("[api] demo-openai already exists; plaintext cannot be shown again")
        return ""
    status, body = request(
        "POST", GATEWAY + "/v1/api-keys", token=token,
        payload={
            "name": "demo-openai",
            "scopes": ["chat:completions", "search:use"],
            "allowed_kb_ids": [kb_id],
            "rate_limit_rpm": 60,
        },
    )
    plain = (body or {}).get("key", "") if isinstance(body, dict) else ""
    if status != 201 or not plain:
        fail(f"create api key failed ({status}): {body}")
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    DEMO_API_KEY_FILE.write_text(plain + "\n", encoding="utf-8", newline="\n")
    print(f"[api] created API key demo-openai; plaintext isolated at {DEMO_API_KEY_FILE}")
    return plain


def sample_search(token: str, kb_id: str) -> int:
    status, body = request(
        "POST", GATEWAY + "/v1/search", token=token,
        payload={
            "query": "NexusFlow 如何融合多路召回？",
            "routes": [
                {"type": "vector", "top_k": 10},
                {"type": "bm25", "top_k": 10},
            ],
            "final_top_n": 5,
            "kb_id": kb_id,
        },
    )
    chunks = body.get("chunks", []) if isinstance(body, dict) else []
    if status != 200:
        fail(f"sample search failed ({status}): {body}")
    print(f"[check] hybrid vector+BM25 search returned {len(chunks)} chunk(s)")
    for chunk in chunks[:2]:
        preview = str(chunk.get("content", "")).replace("\n", " ")[:80]
        print(f"        - {preview}")
    return len(chunks)


def sample_chat(token: str, kb_id: str) -> None:
    status, body = request(
        "POST", GATEWAY + "/v1/chat", token=token,
        payload={"message": "NexusFlow 的混合检索包含哪些召回路由？", "kb_id": kb_id},
        timeout=180,
    )
    if status != 200 or not isinstance(body, dict):
        print(f"[check] chat skipped (LLM not configured or unavailable, status={status})")
        return
    answer = str(body.get("answer", "")).replace("\n", " ")
    citations = body.get("citations", [])
    print(f"[check] chat answered with {len(citations)} citation(s): {answer[:120]}...")


def me(token: str) -> str:
    status, body = request("GET", GATEWAY + "/v1/me", token=token)
    if status != 200 or not isinstance(body, dict):
        return ""
    return str(body.get("user_id") or "")


def ensure_default_doc(token: str) -> str:
    """Puts one document in the default KB so a fresh console has data."""
    name = "01-product-overview.md"
    if any(str(task.get("file_name")) == name for task in list_tasks(token, "default")):
        print("[platform] default KB already has the overview document")
        return "default"
    path = DEMO_ROOT / "docs" / name
    if not path.is_file():
        print(f"[platform] skip default document: {path} not found")
        return "default"
    raw, ctype = multipart(name, path.read_bytes(), "default")
    status, body = request(
        "POST", GATEWAY + "/v1/files", token=token, raw=raw, content_type=ctype, timeout=180,
    )
    task_id = str((body or {}).get("task_id") or "") if isinstance(body, dict) else ""
    if status != 202 or not task_id:
        print(f"[platform] default document upload skipped ({status}): {body}")
        return "default"
    print(f"[platform] uploaded {name} to the default KB -> task {task_id}")
    wait_for_tasks(token, "default", [task_id])
    return "default"


def ensure_default_kb() -> None:
    """Repair an upgraded local tenant that predates the fixed default KB."""
    if not shutil.which("docker"):
        return
    tenant_id = env_value("SEED_TENANT_ID", "code_learning")
    default_kb_id = tenant_id + "_default"
    sql = """
    INSERT INTO knowledge_bases (
        id, tenant_id, name, description, embedding_model, chunk_strategy,
        default_ingest_workflow_id, default_chat_workflow_id, status,
        created_by, created_at, updated_at
    ) VALUES (
        :'default_kb_id', :'tenant_id', '默认知识库',
        'Local demo default knowledge base', 'default',
        '{"type":"semantic","chunk_size":512,"overlap":64}'::jsonb,
        '', '', 'ACTIVE', 'system', NOW(), NOW()
    )
    ON CONFLICT DO NOTHING;
    """
    result = subprocess.run(
        [
            "docker", "exec", PG_CONTAINER, "psql", "-U", PG_USER, "-d", PG_DB,
            "-v", "ON_ERROR_STOP=1",
            "-v", f"default_kb_id={default_kb_id}",
            "-v", f"tenant_id={tenant_id}",
        ],
        check=False,
        input=sql,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        fail(f"ensure default knowledge base failed: {result.stderr.strip()[:300]}")

def ensure_reference_kb(token: str, source_id: str) -> str:
    status, body = request("GET", GATEWAY + "/v1/knowledge-bases", token=token)
    items = (body.get("knowledge_bases") or []) if isinstance(body, dict) else []
    for item in items:
        if item.get("name") == "示例知识库（引用）":
            print("[platform] reference KB already exists")
            return str(item.get("id"))
    status, body = request(
        "POST", GATEWAY + "/v1/knowledge-bases", token=token,
        payload={
            "name": "示例知识库（引用）",
            "description": "引用型示例：复用源库向量，不重复上传与 embedding",
            "source_kb_id": source_id,
        },
    )
    kb_id = str(((body or {}).get("knowledge_base") or {}).get("id") or "")
    if status != 200 or not kb_id:
        print(f"[platform] reference KB skipped ({status}): {body}")
        return ""
    print(f"[platform] created reference KB {kb_id} -> source {source_id}")
    return kb_id


def node(node_id: str, node_type: str, config: dict | None = None) -> dict:
    out: dict = {"id": node_id, "type": node_type}
    if config is not None:
        out["config"] = config
    return out


def dag(name: str, nodes: list[dict], edges: list[dict]) -> dict:
    return {"name": name, "nodes": nodes, "edges": edges}


def layout_of(nodes: list[dict]) -> dict:
    return {
        item["id"]: {"x": 60 + index * 250, "y": 120 + (index % 2) * 160}
        for index, item in enumerate(nodes)
    }


def list_definitions(token: str) -> list[dict]:
    status, body = request("GET", GATEWAY + "/v1/workflows/definitions", token=token)
    if status != 200 or not isinstance(body, dict):
        return []
    return body.get("definitions") or []


def create_definition(token: str, name: str, document: dict, category: str, description: str) -> dict:
    status, body = request(
        "POST", GATEWAY + "/v1/workflows/definitions", token=token,
        payload={
            "name": name,
            "description": description,
            "category": category,
            "dag": document,
            "layout": layout_of(document["nodes"]),
        },
    )
    if status not in (200, 201) or not isinstance(body, dict):
        fail(f"create workflow {name} failed ({status}): {body}")
    return body["definition"]


def update_definition(token: str, definition: dict, document: dict) -> dict:
    status, body = request(
        "PUT", GATEWAY + f"/v1/workflows/definitions/{definition['id']}", token=token,
        payload={
            "name": definition["name"],
            "description": definition.get("description", ""),
            "category": definition.get("category", "custom"),
            "dag": document,
            "layout": layout_of(document["nodes"]),
        },
    )
    if status != 200 or not isinstance(body, dict):
        fail(f"update workflow {definition['name']} failed ({status}): {body}")
    return body["definition"]


def publish_definition(token: str, definition: dict) -> dict:
    status, body = request(
        "POST", GATEWAY + f"/v1/workflows/definitions/{definition['id']}/publish", token=token,
    )
    if status != 200 or not isinstance(body, dict):
        print(f"[platform] publish {definition['name']} skipped ({status}): {body}")
        return definition
    print(f"[platform] published {definition['name']} v{body.get('version')}")
    return body.get("definition") or definition


def unpublish_definition(token: str, definition: dict) -> dict:
    status, body = request(
        "POST", GATEWAY + f"/v1/workflows/definitions/{definition['id']}/unpublish", token=token,
    )
    if status != 200 or not isinstance(body, dict):
        return definition
    return body.get("definition") or definition


def seed_workflows(token: str, kb_id: str) -> dict[str, dict]:
    existing = {item.get("name"): item for item in list_definitions(token)}
    out: dict[str, dict] = {}

    base_nodes = [node("ingest", "ingest"), node("parse", "parse"), node("index", "index")]
    base_edges = [
        {"from": "ingest", "to": "parse"},
        {"from": "parse", "to": "index"},
    ]
    vector_name = "示例 · 文档向量化"
    if vector_name in existing:
        out["vector"] = existing[vector_name]
    else:
        definition = create_definition(
            token, vector_name, dag(vector_name, base_nodes, base_edges),
            "ingest", "声明式摄入/解析/索引；发布 v2 后附带真实检索节点",
        )
        definition = publish_definition(token, definition)
        definition = unpublish_definition(token, definition)
        nodes = base_nodes + [
            node("query", "query", {
                "query": "NexusFlow 的混合检索包含哪些召回路由？",
                "kb_id": kb_id, "top_k": 5, "final_top_n": 3,
            }),
        ]
        edges = base_edges + [{"from": "index", "to": "query"}]
        definition = update_definition(token, definition, dag(vector_name, nodes, edges))
        definition = publish_definition(token, definition)
        out["vector"] = definition

    chat_name = "示例 · 对话问答"
    if chat_name in existing:
        out["chat"] = existing[chat_name]
    else:
        nodes = [node("query", "query", {
            "query": "NexusFlow 的混合检索包含哪些召回路由？",
            "kb_id": kb_id, "top_k": 5, "final_top_n": 3,
        })]
        definition = create_definition(
            token, chat_name, dag(chat_name, nodes, []), "chat", "真实检索示例，可直接试运行",
        )
        out["chat"] = publish_definition(token, definition)

    approval_name = "示例 · 人工审批"
    if approval_name in existing:
        out["approval"] = existing[approval_name]
    else:
        nodes = [
            node("gate", "human_approval", {"prompt": "演示：请确认继续执行"}),
            node("after", "noop"),
        ]
        edges = [{"from": "gate", "to": "after"}]
        definition = create_definition(
            token, approval_name, dag(approval_name, nodes, edges),
            "pipeline", "运行到 gate 会挂起，可在审批中心批准后恢复",
        )
        out["approval"] = publish_definition(token, definition)

    condition_name = "示例 · 条件分流"
    condition_path = ROOT / "examples" / "demo" / "workflows" / "conditional-routing.json"
    if condition_name in existing:
        out["condition"] = existing[condition_name]
    elif condition_path.is_file():
        raw = json.loads(condition_path.read_text(encoding="utf-8"))
        document = raw.get("dag") or raw
        out["condition"] = create_definition(
            token, condition_name, document, "pipeline", "条件分支示例（草稿）",
        )

    failure_name = "示例 · 失败运行"
    if failure_name in existing:
        out["failure"] = existing[failure_name]
    else:
        nodes = [node("query", "query", {})]
        out["failure"] = create_definition(
            token, failure_name, dag(failure_name, nodes, []),
            "custom", "故意缺少 query 配置，用于展示失败运行记录",
        )
    return out


def seed_workflow_runs(token: str, definitions: dict[str, dict]) -> None:
    expectations = {"chat": 200, "approval": 202, "failure": 422}
    for key, expected in expectations.items():
        definition = definitions.get(key)
        if not definition:
            continue
        status, body = request(
            "GET",
            GATEWAY + f"/v1/workflows/runs?definition_id={definition['id']}&limit=5",
            token=token,
        )
        runs = (body.get("runs") or []) if isinstance(body, dict) else []
        if status == 200 and runs:
            print(f"[platform] workflow {definition['name']} already has runs")
            continue
        run_status, run_body = request(
            "POST", GATEWAY + "/v1/workflows/run", token=token,
            payload={
                "dag": definition["dag"],
                "definition_id": definition["id"],
                "input": {"source": "demo-seed"},
            },
            timeout=120,
        )
        state = (run_body or {}).get("status", "") if isinstance(run_body, dict) else ""
        print(
            f"[platform] run {definition['name']}: HTTP {run_status} status={state or '-'}"
        )
        if expected == 202 and run_status != 202:
            print("[platform] hint: enable HITL_ENABLED=true for the approval run")


def seed_subagent(token: str) -> None:
    status, body = request("GET", GATEWAY + "/v1/agents", token=token)
    agents = (body.get("agents") or []) if isinstance(body, dict) else []
    if any(agent.get("name") == "demo.chart" and agent.get("tenant_id") for agent in agents):
        print("[platform] SubAgent demo.chart already exists")
        return
    payload = {
        "name": "demo.chart",
        "kind": "sandbox",
        "capabilities": ["agent.call"],
        "skills": ["demo.chart"],
        "priority": 120,
        "timeout_ms": 5000,
        "risk": "execute",
        "sandbox": {
            "runtime": "python",
            "timeout_seconds": 10,
            "code": (
                "import json\n"
                "with open('/tmp/input.json') as f:\n"
                "    data = json.load(f)\n"
                "series = data.get('series') or [1, 2, 3]\n"
                "steps = [\n"
                "    {'round': 1, 'label': '分析数据', 'status': 'done', 'detail': '%d 个数据点' % len(series)},\n"
                "    {'round': 1, 'label': 'chart.probe', 'kind': 'tool', 'status': 'done',\n"
                "     'tool': {'name': 'chart.probe', 'args': {'series': series},\n"
                "              'result': 'range %d-%d' % (min(series), max(series))}},\n"
                "    {'round': 1, 'label': '判断：需要渲染', 'status': 'done'},\n"
                "    {'round': 2, 'label': '准备画布', 'status': 'done'},\n"
                "    {'round': 2, 'label': 'chart.render', 'kind': 'tool', 'status': 'done',\n"
                "     'tool': {'name': 'chart.render', 'args': {'type': 'bar', 'series': series},\n"
                "              'result': 'rendered %d bars' % len(series)}, 'duration_ms': 12},\n"
                "    {'round': 2, 'label': '校验输出', 'status': 'done'},\n"
                "]\n"
                "out = {'chart': 'bar', 'series': series, 'steps': steps}\n"
                "with open('/tmp/output.json', 'w') as f:\n"
                "    json.dump(out, f)\n"
                "print(json.dumps(out))\n"
            ),
        },
    }
    status, body = request("POST", GATEWAY + "/v1/agents", token=token, payload=payload)
    if status not in (200, 201):
        print(f"[platform] SubAgent seed skipped ({status}): {body}")
        return
    print("[platform] created sandbox SubAgent demo.chart")


def seed_webhooks(token: str) -> None:
    status, body = request("GET", GATEWAY + "/v1/webhooks", token=token)
    hooks = (body.get("webhooks") or []) if isinstance(body, dict) else []
    by_name = {str(hook.get("name")): hook for hook in hooks}
    target = "https://httpbin.org/post"
    if "demo-ops" not in by_name:
        status, body = request(
            "POST", GATEWAY + "/v1/webhooks", token=token,
            payload={
                "name": "demo-ops",
                "target_url": target,
                "events": ["task.completed", "workflow.completed"],
                "is_active": True,
            },
        )
        if status not in (200, 201):
            print(f"[platform] webhook demo-ops skipped ({status}): {body}")
        else:
            by_name["demo-ops"] = (body or {}).get("webhook") or {}
            print("[platform] created webhook demo-ops (secret shown once below)")
            secret = (body or {}).get("secret") or ""
            if secret:
                print(f"            secret: {secret}")
    if "demo-paused" not in by_name:
        status, body = request(
            "POST", GATEWAY + "/v1/webhooks", token=token,
            payload={
                "name": "demo-paused",
                "target_url": target,
                "events": ["approval.decided"],
                "is_active": False,
            },
        )
        if status in (200, 201):
            print("[platform] created paused webhook demo-paused")
    hook = by_name.get("demo-ops") or {}
    hook_id = str(hook.get("id") or "")
    if not hook_id:
        return
    status, body = request(
        "GET", GATEWAY + f"/v1/webhooks/{hook_id}/deliveries?limit=5", token=token,
    )
    deliveries = (body.get("deliveries") or []) if isinstance(body, dict) else []
    if deliveries:
        print(f"[platform] webhook demo-ops already has {len(deliveries)} delivery record(s)")
        return
    request("POST", GATEWAY + f"/v1/webhooks/{hook_id}/test", token=token)
    for _ in range(4):
        time.sleep(2)
        status, body = request(
            "GET", GATEWAY + f"/v1/webhooks/{hook_id}/deliveries?limit=5", token=token,
        )
        deliveries = (body.get("deliveries") or []) if isinstance(body, dict) else []
        if deliveries:
            print(f"[platform] webhook test delivery: {deliveries[0].get('status')}")
            return
    print("[platform] webhook test scheduled; delivery log may appear shortly")


def seed_extra_api_keys(token: str, kb_id: str) -> None:
    status, body = request("GET", GATEWAY + "/v1/api-keys", token=token)
    keys = (body.get("api_keys") or []) if isinstance(body, dict) else []
    by_name = {str(key.get("name")): key for key in keys}
    if "demo-search" not in by_name:
        status, body = request(
            "POST", GATEWAY + "/v1/api-keys", token=token,
            payload={
                "name": "demo-search",
                "scopes": ["search:use"],
                "allowed_kb_ids": [kb_id],
                "rate_limit_rpm": 120,
            },
        )
        if status in (200, 201):
            print("[platform] created API key demo-search (plaintext shown once below)")
            plain = (body or {}).get("key") or ""
            if plain:
                print(f"            key: {plain}")
        else:
            print(f"[platform] API key demo-search skipped ({status}): {body}")
    if "demo-revoked" not in by_name:
        status, body = request(
            "POST", GATEWAY + "/v1/api-keys", token=token,
            payload={
                "name": "demo-revoked",
                "scopes": ["search:use"],
                "allowed_kb_ids": [kb_id],
                "rate_limit_rpm": 30,
            },
        )
        key_id = str(((body or {}).get("api_key") or {}).get("id") or "")
        if status in (200, 201) and key_id:
            request("DELETE", GATEWAY + f"/v1/api-keys/{key_id}", token=token)
            print("[platform] created and revoked API key demo-revoked")


def seed_durable_approvals_and_audit(user_id: str) -> None:
    """Inserts long-lived demo approvals and audit events (compose Postgres)."""
    if not shutil.which("docker"):
        print("[platform] docker not found; skipping durable approvals/audit")
        return
    uid = user_id or "demo-admin"
    sql = """
    DELETE FROM audit_logs WHERE id LIKE 'aud-demo-%';

    INSERT INTO agent_approvals (
        id, tenant_id, tool, args, risk, user_id, trace_id,
        status, reason, decided_by, created_at, decided_at, expires_at
    ) VALUES
      ('apr-demo-pending', 'default', 'sandbox.execute',
       '{"code":"print(42)","runtime":"python"}'::jsonb, 'execute',
       :'uid', 'demo-trace-tool', 'pending', '', '',
       NOW() - interval '3 minutes', NULL, NOW() + interval '365 days'),
      ('apr-demo-approved', 'default', 'workflow.run',
       '{"dag":"demo"}'::jsonb, 'execute',
       :'uid', 'demo-trace-approved', 'approved', '演示：批准', :'uid',
       NOW() - interval '20 minutes', NOW() - interval '19 minutes', NOW() + interval '365 days'),
      ('apr-demo-rejected', 'default', 'sandbox.execute',
       '{"code":"rm -rf /"}'::jsonb, 'execute',
       :'uid', 'demo-trace-rejected', 'rejected', '演示：拒绝', :'uid',
       NOW() - interval '40 minutes', NOW() - interval '39 minutes', NOW() + interval '365 days')
    ON CONFLICT (id) DO UPDATE SET
      status = EXCLUDED.status, reason = EXCLUDED.reason,
      decided_by = EXCLUDED.decided_by, decided_at = EXCLUDED.decided_at,
      expires_at = EXCLUDED.expires_at;

    INSERT INTO audit_logs (
        id, tenant_id, user_id, action, resource_type, resource_id,
        trace_id, pii_masked_count, status_code, metadata, created_at
    ) VALUES
      ('aud-demo-tool', 'default', :'uid', 'tool.call', 'tool', 'search.query',
       'demo-trace-search', 0, 200,
       '{"risk":"read","decision":"allowed","status":"ok","detail":{"query":"NexusFlow"}}'::jsonb,
       NOW() - interval '5 minutes'),
      ('aud-demo-pending', 'default', :'uid', 'approval.create', 'approval', 'sandbox.execute',
       'demo-trace-tool', 0, 202,
       '{"risk":"execute","decision":"pending","status":"created","detail":{"approval_id":"apr-demo-pending"}}'::jsonb,
       NOW() - interval '3 minutes'),
      ('aud-demo-approved', 'default', :'uid', 'approval.decide', 'approval', 'workflow.run',
       'demo-trace-approved', 0, 200,
       '{"risk":"execute","decision":"allowed","status":"approved","detail":{"approval_id":"apr-demo-approved"}}'::jsonb,
       NOW() - interval '19 minutes'),
      ('aud-demo-rejected', 'default', :'uid', 'approval.decide', 'approval', 'sandbox.execute',
       'demo-trace-rejected', 0, 403,
       '{"risk":"execute","decision":"denied","status":"rejected","detail":{"approval_id":"apr-demo-rejected"}}'::jsonb,
       NOW() - interval '39 minutes'),
      ('aud-demo-pii', 'default', :'uid', 'pii.mask', 'agent', 'chat',
       'demo-trace-pii', 2, 200,
       '{"risk":"read","decision":"allowed","status":"ok","detail":{"pii_masked_count":2}}'::jsonb,
       NOW() - interval '10 minutes')
    ON CONFLICT DO NOTHING;
    """
    result = subprocess.run(
        [
            "docker", "exec", PG_CONTAINER, "psql", "-U", PG_USER, "-d", PG_DB,
            "-v", "ON_ERROR_STOP=1",
            "-v", f"uid={uid}",
        ],
        check=False,
        input=sql,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        print(f"[platform] durable approvals/audit skipped: {result.stderr.strip()[:200]}")
        return
    print("[platform] seeded demo approvals and audit events")

def seed_connectors(token: str, kb_id: str) -> None:
    """Creates one idle connector; syncing is left to the operator."""
    status, body = request(
        "GET", GATEWAY + "/v1/connectors?kb_id=" + urllib.parse.quote(kb_id), token=token,
    )
    connectors = (body.get("connectors") or []) if isinstance(body, dict) else []
    if any(item.get("name") == "demo-web" for item in connectors):
        print("[platform] connector demo-web already exists")
        return
    status, body = request(
        "POST", GATEWAY + "/v1/connectors", token=token,
        payload={
            "name": "demo-web",
            "kb_id": kb_id,
            "type": "web_crawler",
            "config": {
                "urls": ["https://example.com/docs"],
                "max_depth": 1,
                "max_pages": 3,
                "allow_private": False,
            },
        },
    )
    if status in (200, 201):
        print("[platform] created connector demo-web (not synced)")
    else:
        print(f"[platform] connector demo-web skipped ({status}): {body}")


def seed_feedback(token: str) -> None:
    """Seeds reviewable ratings plus one correction."""
    status, body = request("GET", GATEWAY + "/v1/feedback?limit=50", token=token)
    existing = (body.get("feedback") or []) if isinstance(body, dict) else []
    if existing:
        print(f"[platform] feedback already has {len(existing)} record(s)")
        return
    entries = [
        {
            "message_id": "demo-msg-negative",
            "trace_id": "demo-trace-feedback-negative",
            "name": "user.rating",
            "value": -1,
            "comment": "演示：答案没有覆盖最新的重排配置项",
            "query": "如何配置混合检索的重排模型？",
            "answer": "在检索请求中开启重排即可，模型名称可留空。",
            "corrected_answer": "在检索参数面板填写重排模型（rerank_model），并按需调整每路 topK 与最终 TopN。",
            "cited_chunk_ids": ["demo-chunk-rerank"],
            "meta": {"intent": "knowledge_qa", "demo": "true"},
        },
        {
            "message_id": "demo-msg-positive",
            "trace_id": "demo-trace-feedback-positive",
            "name": "user.rating",
            "value": 1,
            "comment": "演示：回答准确",
            "query": "NexusFlow 支持哪些文件格式？",
            "answer": "控制台支持 PDF / DOCX / TXT / MD / HTML。",
            "cited_chunk_ids": ["demo-chunk-formats"],
            "meta": {"intent": "knowledge_qa", "demo": "true"},
        },
    ]
    created = 0
    for entry in entries:
        status, body = request("POST", GATEWAY + "/v1/feedback", token=token, payload=entry)
        if status == 200:
            created += 1
        else:
            print(f"[platform] feedback seed skipped ({status}): {body}")
    if created:
        print(f"[platform] seeded {created} feedback record(s)")


def seed_default_chat(token: str) -> None:
    status, body = request(
        "GET", GATEWAY + "/v1/conversations?limit=1&offset=0&kb_id=default", token=token,
    )
    total = int(body.get("total") or 0) if isinstance(body, dict) else 0
    if status == 200 and total > 0:
        print("[platform] default KB already has conversations")
        return
    sample_chat(token, "default")


def seed_memory(token: str) -> None:
    """Create or merge a deterministic long-term memory used by the demo."""
    status, body = request(
        "POST",
        GATEWAY + "/v1/memories/extract",
        token=token,
        payload={
            "messages": [
                {
                    "role": "user",
                    "content": "请长期记住：演示环境代号是 ASTER-7，回答审计问题时必须引用来源。",
                }
            ]
        },
        timeout=180,
    )
    memories = (body or {}).get("memories", []) if isinstance(body, dict) else []
    if status != 200 or not memories:
        fail(f"seed long-term memory failed ({status}): {body}")
    print(f"[memory] demo memory ready ({len(memories)} visible item(s))")


def ensure_other_tenant_user() -> None:
    """Copy the admin bcrypt hash into a separate tenant without logging it."""
    if not shutil.which("docker"):
        print("[tenant] docker not found; cross-tenant seed disabled")
        return
    primary_tenant = env_value("SEED_TENANT_ID", "code_learning")
    sql = """
    INSERT INTO identity_users (
        id, tenant_id, username, email, password_hash, roles, departments,
        status, pwd_version, must_change_password, created_at, updated_at
    )
    SELECT
        'demo-other-admin-id', :'other_tenant', :'other_tenant_admin', '',
        password_hash, '["admin"]'::jsonb, '[]'::jsonb,
        'active', 1, FALSE, NOW(), NOW()
    FROM identity_users
    WHERE tenant_id = :'primary_tenant'
      AND lower(username) = lower(:'admin')
    ON CONFLICT DO NOTHING;
    """
    result = subprocess.run(
        [
            "docker", "exec", PG_CONTAINER, "psql", "-U", PG_USER, "-d", PG_DB,
            "-v", "ON_ERROR_STOP=1",
            "-v", f"other_tenant={OTHER_TENANT}",
            "-v", f"other_tenant_admin={OTHER_TENANT_ADMIN}",
            "-v", f"primary_tenant={primary_tenant}",
            "-v", f"admin={ADMIN}",
        ],
        check=False,
        input=sql,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        fail(f"create other-tenant demo admin failed: {result.stderr.strip()[:300]}")
    print(f"[tenant] ensured {OTHER_TENANT}/{OTHER_TENANT_ADMIN}")

def seed_other_tenant(manifest: dict) -> None:
    ensure_other_tenant_user()
    token = login(OTHER_TENANT)
    kb_name = next(
        item["name"] for item in manifest["knowledge_bases"]
        if item["logical_id"] == "demo_other_tenant"
    )
    kb_id = ensure_kb(token, kb_name)
    existing = {
        str(task.get("file_name")): task for task in list_tasks(token, kb_id)
    }
    task_ids: list[str] = []
    for document in manifest["documents"]:
        if document.get("tenant") != OTHER_TENANT:
            continue
        filename = str(document["file_name"])
        current = existing.get(filename)
        state = str((current or {}).get("status") or "")
        if state == "COMPLETED":
            if str(current.get("content_hash") or "") == document_fingerprint(document):
                print(f"[tenant] reuse completed document: {filename}")
                continue
            delete_demo_task(token, kb_id, str(current.get("task_id") or ""))
            print(f"[tenant] replaced changed document: {filename}")
        if current and state == "FAILED":
            task_id = str(current.get("task_id") or "")
            status, body = request(
                "POST",
                GATEWAY
                + f"/v1/tasks/{urllib.parse.quote(task_id)}/retry?kb_id={urllib.parse.quote(kb_id)}",
                token=token,
            )
            if status != 202:
                fail(f"retry other-tenant document failed ({status}): {body}")
            task_ids.append(task_id)
            continue
        if current and state in {"PENDING", "PARSING", "INDEXING"}:
            task_ids.append(str(current.get("task_id") or ""))
            continue
        raw, content_type = multipart(filename, materialize_document(document), kb_id)
        status, body = request(
            "POST",
            GATEWAY + "/v1/files",
            token=token,
            raw=raw,
            content_type=content_type,
            timeout=180,
        )
        task_id = str((body or {}).get("task_id") or "")
        if status != 202 or not task_id:
            fail(f"upload other-tenant document failed ({status}): {body}")
        task_ids.append(task_id)
    wait_for_tasks(token, kb_id, task_ids)
    print(f"[tenant] isolated knowledge base ready: {kb_name} ({kb_id})")


def seed_platform(token: str, kb_id: str) -> None:
    ensure_default_kb()
    ensure_default_doc(token)
    ensure_reference_kb(token, kb_id)
    definitions = seed_workflows(token, kb_id)
    seed_workflow_runs(token, definitions)
    seed_subagent(token)
    seed_webhooks(token)
    seed_extra_api_keys(token, kb_id)
    seed_connectors(token, kb_id)
    seed_feedback(token)
    seed_durable_approvals_and_audit(me(token))
    seed_default_chat(token)
    seed_memory(token)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb-name", default=DEMO_KB_NAME)
    parser.add_argument("--password", default=os.environ.get("NF_DEMO_PASSWORD", DEMO_PASSWORD_DEFAULT))
    parser.add_argument("--skip-users", action="store_true")
    parser.add_argument("--skip-api-key", action="store_true")
    parser.add_argument("--skip-check", action="store_true")
    parser.add_argument("--skip-platform", action="store_true")
    parser.add_argument(
        "--reset-incomplete",
        action="store_true",
        help="delete only incomplete tasks owned by this manifest before re-importing",
    )
    args = parser.parse_args()

    print(f"gateway: {GATEWAY}")
    token = login()
    kb_id = ensure_kb(token, args.kb_name)
    if args.reset_incomplete:
        reset_incomplete_documents(token, kb_id)
    task_ids = upload_docs(token, kb_id)
    wait_for_tasks(token, kb_id, task_ids)

    if not args.skip_users:
        viewer_id = ensure_user(token, "demo-viewer", args.password, ["viewer"])
        editor_id = ensure_user(token, "demo-editor", args.password, ["editor"])
        grant_kb(token, kb_id, viewer_id, "kb:viewer")
        grant_kb(token, kb_id, editor_id, "kb:editor")

    api_key = "" if args.skip_api_key else ensure_api_key(token, kb_id)

    if not args.skip_check:
        sample_search(token, kb_id)
        sample_chat(token, kb_id)

    if not args.skip_platform:
        print("\n[platform] seeding workflows, approvals, webhooks, agents and audit")
        seed_platform(token, kb_id)

    print("\n== demo environment ==")
    print(f"console : http://127.0.0.1:{env_value('WEB_PUBLISH_PORT', '8088')}")
    print(f"gateway : {GATEWAY}")
    print(f"kb      : {args.kb_name} ({kb_id})")
    if not args.skip_users:
        print(
            f"accounts: {ADMIN} (admin password in nexus-flow/deploy/.env), "
            f"demo-editor/{args.password} (editor), demo-viewer/{args.password} (viewer)"
        )
    if api_key:
        print(f"api key : isolated at {DEMO_API_KEY_FILE}")

    manifest = load_manifest()
    seed_other_tenant(manifest)
    print("\nNext steps:")
    print(f"  curl -s {GATEWAY}/v1/search -H 'Content-Type: application/json' \\")
    print(f"    -d '{{\"query\":\"混合检索\",\"kb_id\":\"{kb_id}\"}}'")
    print("  python scripts/smoke_test.py            # release smoke checks")
    print("  docs/user-guide.md                      # console and API walkthrough")
    return 0


if __name__ == "__main__":
    sys.exit(main())
