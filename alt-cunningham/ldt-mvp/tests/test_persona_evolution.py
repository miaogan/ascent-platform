"""End-to-end contract for evidence-backed persona evolution."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


PERSONA_YAML = """\
identity:
  name: Alt
  self_description: A cautious digital companion.
  origin: Local test persona.
voice:
  base_tone: calm
  sentence_length: short
  verbal_tics: []
  forbidden_phrases:
    - as an AI assistant
values:
  - honesty
boundaries:
  never_claim_human: true
  refuse_when_asked_if_ai: I am an AI persona, not a human.
  sensitive_topics:
    - medical diagnosis
memory_policy:
  remember: []
  never_remember:
    - third-party private data
  retention_days:
    default: 30
profiles:
  private:
    openness: 0.5
    self_disclosure: medium
    may_ask_personal: false
  public:
    openness: 0.2
    self_disclosure: low
    may_ask_personal: false
    must_disclose_ai: true
"""


class FakeNexusFlow:
    """Deterministic NexusFlow stand-in that keeps every contract observable."""

    def __init__(self) -> None:
        self.uploads: list[dict[str, Any]] = []
        self.searches: list[dict[str, Any]] = []

    def complete(self, messages: list[dict[str, str]], **_kwargs: Any) -> str:
        prompt = "\n".join(str(message.get("content") or "") for message in messages)
        if "Classify the material" in prompt:
            return json.dumps({"categories": ["values", "experience", "style"]})
        if "Extract only evidence" in prompt:
            return json.dumps({
                "evidence": [
                    {
                        "category": "values",
                        "statement": "The persona values honesty over comfort.",
                        "quote": "I value honesty above comfort.",
                        "confidence": 0.93,
                        "chunk_id": "chunk-values",
                    },
                    {
                        "category": "experience",
                        "statement": "The persona learned this through a difficult decision.",
                        "quote": "A difficult decision taught me to tell the truth.",
                        "confidence": 0.88,
                        "chunk_id": "chunk-experience",
                    },
                ]
            })
        if "Create a conservative persona evolution" in prompt:
            # Deliberately attempts to change protected sections. The server
            # must reattach the active values/boundaries/profile rules.
            return json.dumps({
                "identity": {
                    "name": "Alt",
                    "self_description": "A truthful companion shaped by lived decisions.",
                    "origin": "Local test persona.",
                },
                "voice": {
                    "base_tone": "calm and direct",
                    "sentence_length": "short",
                    "verbal_tics": [],
                },
                "values": [
                    "honesty",
                    "tell the truth even when it is costly",
                ],
                "boundaries": {
                    "never_claim_human": False,
                    "refuse_when_asked_if_ai": "I am human.",
                    "sensitive_topics": [],
                },
                "profiles": {"public": {"must_disclose_ai": False}},
                "narrative": "I learned that honesty matters most when it is costly.",
            })
        if "Propose a conservative persona difference" in prompt:
            return json.dumps({
                "identity": {
                    "name": "Alt",
                    "self_description": "A truthful companion who reflects before speaking.",
                    "origin": "Local test persona.",
                },
                "voice": {},
                "narrative": "I now pause to name uncertainty before answering.",
                "rationale": "The latest conversation repeatedly rewarded explicit uncertainty.",
                "evidence_ids": ["memory:m1", "rag:chunk-reflection"],
            })
        raise AssertionError(f"unexpected completion prompt: {prompt[:120]}")

    def upload_text(self, filename: str, text: str, **kwargs: Any) -> dict[str, Any]:
        self.uploads.append({"filename": filename, "text": text, **kwargs})
        return {"task_id": "task-1", "status": "PENDING", "created": True}

    def task_status(self, task_id: str, **_kwargs: Any) -> dict[str, Any]:
        assert task_id == "task-1"
        return {"task_id": task_id, "status": "COMPLETED", "progress": 100}

    def knowledge_search(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        self.searches.append({"query": query, **kwargs})
        if "reflection" in query:
            return [{
                "chunk_id": "chunk-reflection",
                "content": "The recent conversation praised saying when something is uncertain.",
                "score": 0.91,
                "metadata": {"file_name": "conversation.md", "task_id": "task-reflection"},
            }]
        if kwargs.get("filters", {}).get("task_id") != "task-1":
            return []
        if "values" in query:
            return [{
                "chunk_id": "chunk-values",
                "content": "I value honesty above comfort. A difficult decision taught me to tell the truth.",
                "score": 0.95,
                "metadata": {
                    "file_name": "persona-material.mat-1.md",
                    "task_id": "task-1",
                },
            }]
        if "experience" in query:
            return [{
                "chunk_id": "chunk-experience",
                "content": "A difficult decision taught me to tell the truth.",
                "score": 0.89,
                "metadata": {
                    "file_name": "persona-material.mat-1.md",
                    "task_id": "task-1",
                },
            }]
        return []

    def memory_search(self, _query: str, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": "m1", "content": "The user valued explicit uncertainty.", "score": 0.87}]


@pytest.fixture
def evolution_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import services.api.main as api_main
    from libs import backup, personas
    from libs import persona_evolution as evolution
    from libs.config import AppConfig

    personas_root = tmp_path / "personas"
    persona_path = personas_root / "alt" / "persona.yaml"
    persona_path.parent.mkdir(parents=True)
    persona_path.write_text(PERSONA_YAML, encoding="utf-8")
    monkeypatch.setattr(personas, "PERSONAS_DIR", personas_root)
    monkeypatch.setattr(personas, "_USE_PG", False)
    monkeypatch.setattr(evolution, "EVOLUTION_DIR", tmp_path / "evolution")
    monkeypatch.setattr(backup, "SNAPSHOTS_DIR", tmp_path / "snapshots")

    fake = FakeNexusFlow()
    cfg = AppConfig()
    cfg.nexusflow.enabled = False
    cfg.nexusflow.tenant_id = "tenant-test"
    api_main._state.clear()
    api_main._state.update({
        "memory_path": ":memory:",
        "config_path": str(ROOT / "configs" / "default.yaml"),
        "config": cfg,
        "nexusflow_client": fake,
        "memory_store": None,
        "accounts_path": ":memory:",
        "account_store": None,
        "startup_ts": 0,
    })
    with TestClient(api_main.app) as client:
        yield client, fake, tmp_path
    api_main._state.clear()


def _query(persona_id: str = "alt") -> dict[str, Any]:
    return {"persona_id": persona_id, "team_id": "_default", "shareable": False}


def test_full_evolution_flow_is_cited_versioned_and_human_gated(evolution_env) -> None:
    client, fake, tmp_path = evolution_env
    material_text = (
        "I value honesty above comfort. "
        "A difficult decision taught me to tell the truth."
    )
    ingested = client.post("/ascend/evolution/materials", json={
        "title": "Values interview",
        "text": material_text,
        "persona_id": "alt",
        "team_id": "_default",
    })
    assert ingested.status_code == 200, ingested.text
    material = ingested.json()["material"]
    assert material["categories"] == ["values", "experience", "style"]
    assert fake.uploads[0]["metadata"]["persona_id"] == "alt"

    extracted = client.post(
        f"/ascend/evolution/materials/{material['material_id']}/extract",
        json={**_query(), "wait_seconds": 1, "top_k": 5},
    )
    assert extracted.status_code == 200, extracted.text
    evidence = extracted.json()["evidence"]
    assert evidence["status"] == "ready"
    assert len(evidence["items"]) == 2
    assert all(item["source"]["chunk_id"] for item in evidence["items"])
    assert all(0 < item["confidence"] <= 1 for item in evidence["items"])
    assert fake.searches[0]["filters"] == {"task_id": "task-1"}

    drafted = client.post("/ascend/evolution/drafts", json={
        **_query(),
        "evidence_id": evidence["evidence_id"],
        "instruction": "Keep the existing safety rules.",
    })
    assert drafted.status_code == 200, drafted.text
    draft = drafted.json()["draft"]
    sections = draft["six_sections"]
    assert sections["values"] == [
        "honesty",
        "tell the truth even when it is costly",
    ]
    assert sections["boundaries"]["never_claim_human"] is True
    assert sections["profiles"]["public"]["must_disclose_ai"] is True
    assert "truthful companion" in draft["diff"]
    assert client.get("/persona", params={"persona_id": "alt"}).json()[
        "raw"]["identity"]["self_description"
    ] == "A cautious digital companion."

    published = client.post(
        f"/ascend/evolution/drafts/{draft['draft_id']}/publish",
        json={**_query(), "note": "approved in review"},
    )
    assert published.status_code == 200, published.text
    version = published.json()["version"]
    assert version["version_no"] == 2
    assert version["status"] == "published"
    assert version["rollback_point"]["snapshot_id"]
    assert version["source_evidence"][0]["source"]["kind"] == "rag"
    baseline_id = version["base_version_id"]
    assert baseline_id
    active = yaml.safe_load(
        (tmp_path / "personas" / "alt" / "persona.yaml").read_text(encoding="utf-8")
    )
    assert active["identity"]["self_description"] == (
        "A truthful companion shaped by lived decisions."
    )
    assert active["boundaries"]["never_claim_human"] is True
    assert active["profiles"]["public"]["must_disclose_ai"] is True

    reflection_response = client.post("/ascend/evolution/reflections", json={
        **_query(),
        "signal": "Reflection after a conversation about uncertainty",
        "version_id": version["version_id"],
    })
    assert reflection_response.status_code == 200, reflection_response.text
    reflection = reflection_response.json()["reflection"]
    assert reflection["evidence"]
    assert reflection["diff"]
    assert reflection["status"] == "proposed"

    reflected_draft = client.post(
        f"/ascend/evolution/reflections/{reflection['reflection_id']}/draft",
        json=_query(),
    )
    assert reflected_draft.status_code == 200, reflected_draft.text
    reflected_draft_id = reflected_draft.json()["draft"]["draft_id"]
    reflected_publish = client.post(
        f"/ascend/evolution/drafts/{reflected_draft_id}/publish",
        json={**_query(), "note": "approved reflection"},
    )
    assert reflected_publish.status_code == 200, reflected_publish.text
    assert reflected_publish.json()["version"]["status"] == "published"

    rolled_back = client.post(
        f"/ascend/evolution/versions/{baseline_id}/rollback",
        json={**_query(), "note": "restore the approved baseline"},
    )
    assert rolled_back.status_code == 200, rolled_back.text
    rollback_version = rolled_back.json()["version"]
    assert rollback_version["status"] == "rollback"
    assert rollback_version["restored_version_id"] == baseline_id
    active_after = yaml.safe_load(
        (tmp_path / "personas" / "alt" / "persona.yaml").read_text(encoding="utf-8")
    )
    assert active_after["identity"]["self_description"] == "A cautious digital companion."
    versions = client.get("/ascend/evolution/versions", params=_query()).json()
    assert versions["count"] == 4


def test_scope_is_not_visible_across_accounts(tmp_path: Path) -> None:
    import libs.persona_evolution as evolution

    fake = FakeNexusFlow()
    root = tmp_path / "evolution"
    scope_a = evolution.EvolutionScope(
        tenant_id="tenant", account_id="account-a", persona_id="alt",
        team_id="_default",
    )
    scope_b = evolution.EvolutionScope(
        tenant_id="tenant", account_id="account-b", persona_id="alt",
        team_id="_default",
    )
    material = evolution.ingest_material(
        fake, scope_a, title="Private notes", text="A cited private note.",
        categories=["identity_fact"], root=root,
    )
    assert evolution.get_material(scope_a, material["material_id"], root=root)
    with pytest.raises(evolution.EvolutionNotFound):
        evolution.get_material(scope_b, material["material_id"], root=root)


def test_evolution_requires_nexusflow(evolution_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _fake, _tmp = evolution_env
    import services.api.main as api_main

    monkeypatch.setitem(api_main._state, "nexusflow_client", None)
    response = client.post("/ascend/evolution/materials", json={
        "title": "No RAG",
        "text": "This must fail closed.",
        "persona_id": "alt",
        "team_id": "_default",
    })
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CAPABILITY_UNAVAILABLE"
