"""Exercise the fused NexusFlow boundary against a running local platform.

Required environment:
  NEXUSFLOW_JWT, NEXUSFLOW_ACCOUNT_ID, NEXUSFLOW_TENANT_ID
Optional:
  NEXUSFLOW_BASE_URL, NEXUSFLOW_MARKER
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.config import NexusFlowConfig  # noqa: E402
from libs.nexusflow import NexusFlowClient, request_scope  # noqa: E402


def main() -> int:
    account = os.environ["NEXUSFLOW_ACCOUNT_ID"]
    tenant = os.environ["NEXUSFLOW_TENANT_ID"]
    marker = os.environ.get("NEXUSFLOW_MARKER", "ERIS8-SMOKE")
    cfg = NexusFlowConfig(
        enabled=True,
        base_url=os.environ.get("NEXUSFLOW_BASE_URL", "http://127.0.0.1:18080"),
        tenant_id=tenant,
        account_id=account,
        persona_id="eris8-persona",
        team_id="eris8-team",
        jwt=os.environ["NEXUSFLOW_JWT"],
        timeout_s=60,
        stream_timeout_s=60,
        max_retries=1,
    )
    client = NexusFlowClient(cfg)
    health = client.health()
    with request_scope(
        account_id=account,
        persona_id="eris8-persona",
        team_id="eris8-team",
        trace_id="eris8-e2e",
    ):
        vectors = client.embed(["alt cunningham nexusflow e2e"])
        complete = client.complete([
            {"role": "system", "content": "Reply with exactly OK and no other text."},
            {"role": "user", "content": "Health check"},
        ], max_tokens=16)
        streamed = "".join(client.stream([
            {"role": "system", "content": "Reply with exactly STREAM and no other text."},
            {"role": "user", "content": "Streaming health check"},
        ], max_tokens=16))
        extracted = client.memory_extract([
            {"role": "user", "content": f"Please remember my project marker is {marker}."},
            {"role": "assistant", "content": "I will remember that marker."},
        ])
        listed = client.memory_list(limit=20)
        probe = next(
            (
                str(item.get("content") or "")
                for item in listed
                if marker in str(item.get("content") or "")
            ),
            str(listed[0].get("content") or "project marker") if listed else marker,
        )
        hits = client.memory_search(probe or marker, top_k=5)
        knowledge = client.knowledge_search("NexusFlow", top_k=2)
        trace = client.capability_calls_me(limit=20)
        deleted = 0
        for item in hits:
            if item.get("id"):
                deleted += int(client.memory_delete(str(item["id"])))

    result = {
        "health_ready": health.get("ready"),
        "health_authenticated": health.get("authenticated"),
        "embedding_dim": len(vectors[0]) if vectors else 0,
        "complete_ok": bool(complete),
        "stream_ok": bool(streamed),
        "memory_created": extracted.get("created", 0),
        "memory_merged": extracted.get("merged", 0),
        "memory_listed": len(listed),
        "memory_hits": len(hits),
        "memory_deleted": deleted,
        "knowledge_ok": isinstance(knowledge, list),
        "trace_calls": len(trace),
        "trace_capabilities": sorted({
            str(item.get("capability") or "") for item in trace
        }),
        "marker": marker,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    checks = (
        result["health_ready"],
        result["health_authenticated"],
        result["embedding_dim"] > 0,
        result["complete_ok"],
        result["stream_ok"],
        result["memory_created"] + result["memory_merged"] >= 1,
        result["memory_hits"] >= 1,
        result["memory_deleted"] >= 1,
        result["knowledge_ok"],
        result["trace_calls"] >= 1,
    )
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
