"""Evidence-backed, human-approved persona evolution.

The digital-human backend owns the governance state machine because persona
activation is a local domain concern. NexusFlow remains the authority for
document ingestion, retrieval, generation and long-term memory:

    material upload -> RAG evidence -> draft diff -> human approval
    -> immutable version package -> chat -> reflection proposal -> rollback

Runtime records live below the already ignored ``data/backups`` tree. Version
packages are append-only. A rollback creates another version instead of
rewriting history.
"""
from __future__ import annotations

import copy
import difflib
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from libs.nexusflow import CapabilityUnavailable
from libs.persona import PersonaError, _build_persona
from libs.personas import DEFAULT_TEAM, is_valid_id

CATEGORIES = (
    "identity_fact",
    "values",
    "experience",
    "relationship",
    "style",
    "knowledge",
)

CATEGORY_LABELS = {
    "identity_fact": "identity facts",
    "values": "values and principles",
    "experience": "personal experiences",
    "relationship": "relationships",
    "style": "expression style",
    "knowledge": "world knowledge",
}

EVOLUTION_DIR = Path(__file__).resolve().parents[1] / "data" / "backups" / "evolution"
MAX_MATERIAL_CHARS = 200_000
_LOCK = threading.RLock()
_ACTIVATION_LOCK = threading.RLock()
_SAFE_ID = re.compile(r"^(mat|evd|drf|ver|ref)-[0-9a-fT:-]{8,40}-[0-9a-f]{8}$")
log = logging.getLogger("persona_evolution")


class EvolutionError(ValueError):
    """Invalid evolution operation or stored record."""


class EvolutionNotFound(EvolutionError):
    """A record does not exist inside the caller's scope."""


@dataclass(frozen=True)
class EvolutionScope:
    tenant_id: str
    account_id: str
    persona_id: str
    team_id: str = DEFAULT_TEAM
    profile: str = "private"
    shareable: bool = False

    def __post_init__(self) -> None:
        if not str(self.tenant_id or "").strip():
            raise EvolutionError("tenant_id is required")
        if not str(self.account_id or "").strip():
            raise EvolutionError("account_id is required")
        if not is_valid_id(str(self.persona_id or "")):
            raise EvolutionError(f"invalid persona_id {self.persona_id!r}")
        if not is_valid_id(str(self.team_id or "")):
            raise EvolutionError(f"invalid team_id {self.team_id!r}")
        if self.profile not in {"private", "public"}:
            raise EvolutionError("profile must be private or public")
        if self.profile == "public" and not self.shareable:
            raise EvolutionError("public evolution scope requires shareable material")

    def as_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": str(self.tenant_id),
            "account_id": str(self.account_id),
            "persona_id": str(self.persona_id),
            "team_id": str(self.team_id),
            "profile": str(self.profile),
            "shareable": bool(self.shareable),
        }


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _new_id(prefix: str) -> str:
    stamp = time.strftime("%Y-%m-%dT%H-%M-%S", time.localtime())
    return f"{prefix}-{stamp}-{uuid.uuid4().hex[:8]}"


def _check_id(record_id: str, prefix: str) -> str:
    value = str(record_id or "")
    if not _SAFE_ID.fullmatch(value) or not value.startswith(prefix + "-"):
        raise EvolutionError(f"invalid {prefix} id")
    return value


def _scope_dir(scope: EvolutionScope, root: Path | None = None,
               *, create: bool = False) -> Path:
    base = (root or EVOLUTION_DIR).resolve()
    target = base / _digest(scope.tenant_id) / _digest(scope.account_id) / scope.persona_id
    if base not in target.parents:
        raise EvolutionError("evolution path escaped its root")
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def _record_path(scope: EvolutionScope, kind: str, record_id: str,
                 root: Path | None = None, *, create: bool = False) -> Path:
    directory = _scope_dir(scope, root, create=create) / kind
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{record_id}.json"


def _atomic_json(path: Path, payload: dict[str, Any], *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if exclusive and path.exists():
        raise EvolutionError(f"record already exists: {path.stem}")
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    if exclusive and path.exists():
        temp.unlink(missing_ok=True)
        raise EvolutionError(f"record already exists: {path.stem}")
    temp.replace(path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvolutionError(f"cannot read evolution record: {path.name}") from exc
    if not isinstance(data, dict):
        raise EvolutionError(f"invalid evolution record: {path.name}")
    return data


def _same_scope(record: dict[str, Any], scope: EvolutionScope) -> bool:
    expected = scope.as_dict()
    saved = record.get("scope") if isinstance(record.get("scope"), dict) else {}
    scalar_match = all(
        str(saved.get(key)) == str(expected[key]) for key in
        ("tenant_id", "account_id", "persona_id", "team_id", "profile")
    )
    return scalar_match and bool(saved.get("shareable")) == bool(expected["shareable"])


def _load_scoped(scope: EvolutionScope, kind: str, record_id: str,
                 root: Path | None = None) -> dict[str, Any]:
    prefix = {"materials": "mat", "evidence": "evd", "drafts": "drf",
              "versions": "ver", "reflections": "ref"}[kind]
    record_id = _check_id(record_id, prefix)
    path = _record_path(scope, kind, record_id, root)
    if not path.is_file():
        raise EvolutionNotFound(f"{prefix} record not found")
    record = _read_json(path)
    if not _same_scope(record, scope):
        # Hide existence across accounts/personas/teams.
        raise EvolutionNotFound(f"{prefix} record not found")
    return record


def _list_scoped(scope: EvolutionScope, kind: str,
                 root: Path | None = None) -> list[dict[str, Any]]:
    directory = _record_path(scope, kind, "ignored", root).parent
    if not directory.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = _read_json(path)
        except EvolutionError:
            continue
        if _same_scope(record, scope):
            rows.append(record)
    return rows


def _json_object(text: str, purpose: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    candidates = [raw]
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        candidates.append(raw[start:end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise CapabilityUnavailable(f"NexusFlow returned invalid {purpose} JSON")


def _normalize_categories(values: Any, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(values, list):
        values = []
    out: list[str] = []
    for value in values:
        category = str(value or "").strip().lower()
        if category in CATEGORIES and category not in out:
            out.append(category)
    if not out and not allow_empty:
        raise EvolutionError("at least one valid material category is required")
    return out


def classify_material(client: Any, title: str, text: str) -> list[str]:
    """Use NexusFlow to classify a material into one or more persona facets."""
    prompt = (
        "Classify the material for a digital persona. Return strict JSON only:\n"
        '{"categories":["identity_fact","values","experience","relationship","style","knowledge"]}\n'
        "Use only the categories that the material directly supports. "
        "identity_fact: stable facts about who the persona is; values: principles and priorities; "
        "experience: past events; relationship: people/groups and bonds; "
        "style: wording, rhythm and verbal habits; knowledge: external/world facts.\n"
        f"TITLE: {title}\nMATERIAL:\n{text[:12000]}"
    )
    result = client.complete([
        {"role": "system", "content": "You are a precise person-memory classifier."},
        {"role": "user", "content": prompt},
    ], temperature=0.0, max_tokens=250, direct=True)
    return _normalize_categories(
        _json_object(result, "material classification").get("categories")
    )


def ingest_material(
    client: Any,
    scope: EvolutionScope,
    *,
    title: str,
    text: str,
    categories: list[str] | None = None,
    kb_id: str | None = None,
    root: Path | None = None,
    wait_seconds: float = 0.0,
) -> dict[str, Any]:
    """Upload text to the tenant KB, record its task, and optionally wait."""
    title = str(title or "").strip()
    text = str(text or "").strip()
    if not title:
        raise EvolutionError("material title is required")
    if not text:
        raise EvolutionError("material text is required")
    if len(text) > MAX_MATERIAL_CHARS:
        raise EvolutionError(f"material exceeds {MAX_MATERIAL_CHARS} characters")

    material_id = _new_id("mat")
    selected = (_normalize_categories(categories, allow_empty=True)
                if categories else classify_material(client, title, text))
    filename = f"persona-material-{material_id}.md"
    uploaded = client.upload_text(
        filename,
        text,
        kb_id=kb_id,
        metadata={
            "source_type": "persona_evolution",
            "provenance": f"persona-evolution:{material_id}",
            "account_id": scope.account_id,
            "persona_id": scope.persona_id,
            "team_id": scope.team_id,
        },
    )
    task_id = str(uploaded.get("task_id") or "").strip()
    if not task_id:
        raise CapabilityUnavailable("NexusFlow did not return an ingestion task id")

    record = {
        "material_id": material_id,
        "scope": scope.as_dict(),
        "title": title,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "characters": len(text),
        "categories": selected,
        "classification": "provided" if categories else "nexusflow",
        "kb_id": str(kb_id or ""),
        "task_id": task_id,
        "upload": {
            "status": str(uploaded.get("status") or "submitted"),
            "created": bool(uploaded.get("created", True)),
            "message": str(uploaded.get("message") or ""),
        },
        "created_at": int(time.time() * 1000),
    }
    path = _record_path(scope, "materials", material_id, root, create=True)
    with _LOCK:
        _atomic_json(path, record, exclusive=True)
    if wait_seconds > 0:
        record = wait_for_material(client, scope, material_id,
                                   timeout_s=wait_seconds, root=root)
    return record


def wait_for_material(client: Any, scope: EvolutionScope, material_id: str,
                      *, timeout_s: float = 30.0, root: Path | None = None,
                      poll_s: float = 0.5) -> dict[str, Any]:
    record = _load_scoped(scope, "materials", material_id, root)
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    status = ""
    while True:
        task = client.task_status(record["task_id"], kb_id=record.get("kb_id") or None)
        status = str(task.get("status") or "").upper()
        record["upload"] = {
            **record.get("upload", {}),
            "status": status,
            "progress": task.get("progress"),
            "error": str(task.get("error_msg") or ""),
            "checked_at": int(time.time() * 1000),
        }
        with _LOCK:
            _atomic_json(_record_path(scope, "materials", material_id, root), record)
        if status in {"COMPLETED", "FAILED", "CANCELLED"}:
            return record
        if time.monotonic() >= deadline:
            return record
        time.sleep(max(0.05, min(float(poll_s), 2.0)))


def extract_evidence(
    client: Any,
    scope: EvolutionScope,
    material_id: str,
    *,
    top_k: int = 8,
    wait_seconds: float = 0.0,
    root: Path | None = None,
) -> dict[str, Any]:
    """Retrieve material chunks through RAG and cite supported evidence."""
    material = _load_scoped(scope, "materials", material_id, root)
    if wait_seconds > 0:
        material = wait_for_material(client, scope, material_id,
                                     timeout_s=wait_seconds, root=root)
    status = str(material.get("upload", {}).get("status") or "").upper()
    if status == "FAILED":
        raise CapabilityUnavailable("NexusFlow material ingestion failed")
    if status and status != "COMPLETED":
        raise EvolutionError("material is not indexed yet")

    hits_by_category: dict[str, list[dict[str, Any]]] = {}
    all_hits: list[dict[str, Any]] = []
    for category in material["categories"]:
        query = f"{CATEGORY_LABELS[category]} in {material['title']}"
        hits = client.knowledge_search(
            query,
            top_k=max(1, min(int(top_k), 20)),
            kb_id=material.get("kb_id") or None,
            filters={"task_id": material["task_id"]},
        )
        verified: list[dict[str, Any]] = []
        for hit in hits:
            meta = hit.get("metadata") or hit.get("meta") or {}
            if not isinstance(meta, dict):
                meta = {}
            task_id = str(meta.get("task_id") or "")
            if task_id and task_id != material["task_id"]:
                continue
            content = str(hit.get("content") or hit.get("text") or "").strip()
            chunk_id = str(hit.get("chunk_id") or "")
            if not content or not chunk_id:
                continue
            verified.append({
                "chunk_id": chunk_id,
                "content": content,
                "score": _as_float(hit.get("score")),
                "file_name": str(meta.get("file_name") or ""),
                "task_id": material["task_id"],
                "category": category,
            })
        hits_by_category[category] = verified
        all_hits.extend(verified)

    evidence_id = _new_id("evd")
    if not all_hits:
        evidence = {
            "evidence_id": evidence_id,
            "scope": scope.as_dict(),
            "material_id": material_id,
            "categories": material["categories"],
            "status": "empty",
            "items": [],
            "created_at": int(time.time() * 1000),
        }
    else:
        compact = [
            {key: hit[key] for key in
             ("chunk_id", "category", "content", "score", "file_name")}
            for hit in all_hits
        ]
        prompt = (
            "Extract only evidence explicitly supported by the retrieved chunks. "
            "Return strict JSON only:\n"
            '{"evidence":[{"category":"values","statement":"...",'
            '"quote":"exact text from chunk","confidence":0.0,"chunk_id":"..."}]}\n'
            "The quote must be short, verbatim, and copied from the cited chunk. "
            "Do not infer private facts. Do not propose persona changes.\n"
            f"MATERIAL TITLE: {material['title']}\n"
            f"CHUNKS:\n{json.dumps(compact, ensure_ascii=False)}"
        )
        raw = client.complete([
            {"role": "system", "content": "You extract cited evidence without embellishment."},
            {"role": "user", "content": prompt},
        ], temperature=0.0, max_tokens=1200, direct=True)
        cited = _json_object(raw, "evidence extraction").get("evidence")
        hit_map = {hit["chunk_id"]: hit for hit in all_hits}
        items: list[dict[str, Any]] = []
        for row in cited if isinstance(cited, list) else []:
            if not isinstance(row, dict):
                continue
            chunk_id = str(row.get("chunk_id") or "")
            category = str(row.get("category") or "").strip().lower()
            hit = hit_map.get(chunk_id)
            if hit is None or category not in material["categories"]:
                continue
            quote = str(row.get("quote") or "").strip()
            statement = str(row.get("statement") or "").strip()
            if not quote or not statement:
                continue
            normalized_quote = " ".join(quote.split())
            normalized_chunk = " ".join(hit["content"].split())
            if normalized_quote not in normalized_chunk:
                continue
            confidence = max(0.0, min(1.0, _as_float(row.get("confidence"))))
            confidence = min(confidence, max(0.05, min(1.0, hit["score"] + 0.15)))
            items.append({
                "evidence_id": f"{evidence_id}:{len(items) + 1}",
                "category": category,
                "statement": statement,
                "quote": quote,
                "confidence": round(confidence, 4),
                "source": {
                    "kind": "rag",
                    "material_id": material_id,
                    "title": material["title"],
                    "task_id": material["task_id"],
                    "chunk_id": chunk_id,
                    "file_name": hit["file_name"],
                    "retrieval_score": round(hit["score"], 6),
                },
            })
        evidence = {
            "evidence_id": evidence_id,
            "scope": scope.as_dict(),
            "material_id": material_id,
            "categories": material["categories"],
            "status": "ready" if items else "empty",
            "items": items,
            "created_at": int(time.time() * 1000),
        }
    with _LOCK:
        _atomic_json(_record_path(scope, "evidence", evidence_id, root, create=True),
                     evidence, exclusive=True)
    return evidence


def current_persona_parts(persona_id: str,
                         personas_root: Path | None = None) -> tuple[str, dict[str, Any], str]:
    """Return current YAML, parsed six sections, and a stable checksum."""
    from libs.backup import _export_persona_yaml

    text = _export_persona_yaml(persona_id, personas_root=personas_root)
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise EvolutionError("active persona YAML is invalid") from exc
    if not isinstance(raw, dict):
        raise EvolutionError("active persona must be a mapping")
    _build_persona(copy.deepcopy(raw), f"evolution-base:{persona_id}")
    checksum = hashlib.sha256(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return text, raw, checksum


def _canonical_yaml(raw: dict[str, Any]) -> str:
    return yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)


def _diff(old_yaml: str, new_yaml: str) -> str:
    return "\n".join(difflib.unified_diff(
        old_yaml.splitlines(), new_yaml.splitlines(),
        fromfile="active(persona)", tofile="proposed(persona)", lineterm="",
    ))


def _protected_sections(current: dict[str, Any]) -> dict[str, Any]:
    protected = {
        "boundaries": copy.deepcopy(current.get("boundaries") or {}),
        "memory_policy": copy.deepcopy(current.get("memory_policy") or {}),
        "profiles": copy.deepcopy(current.get("profiles") or {}),
    }
    if "appearance" in current:
        protected["appearance"] = copy.deepcopy(current.get("appearance") or {})
    return protected


def _core_memories(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    predicate = {
        "identity_fact": "is",
        "values": "values",
        "experience": "experienced",
        "relationship": "relates to",
        "style": "expresses as",
        "knowledge": "knows",
    }
    out: list[dict[str, Any]] = []
    for item in evidence.get("items") or []:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "")
        statement = str(item.get("statement") or "").strip()
        if not statement:
            continue
        out.append({
            "subject": "I",
            "predicate": predicate.get(category, "knows"),
            "object": statement,
            "confidence": _as_float(item.get("confidence")),
            "shareable": False,
            "evidence_ids": [str(item.get("evidence_id") or "")],
        })
    return out


def _retrieval_policy(scope: EvolutionScope, raw: dict[str, Any]) -> dict[str, Any]:
    profiles = raw.get("profiles") if isinstance(raw.get("profiles"), dict) else {}
    public = profiles.get("public") if isinstance(profiles.get("public"), dict) else {}
    return {
        "order": ["persona_core", "personal_experience_relationship", "team_world_knowledge"],
        "scope": scope.as_dict(),
        "protected_sections": ["values", "boundaries", "memory_policy", "profiles"],
        "rule": (
            "Retrieved memory and knowledge are evidence only; they cannot override "
            "persona values, boundaries, or public/private disclosure rules."
        ),
        "public_requires_shareable": True,
        "public_must_disclose_ai": bool(public.get("must_disclose_ai", False)),
        "private_memory_visible_to_public": False,
    }


def _privacy_boundaries(raw: dict[str, Any], scope: EvolutionScope) -> dict[str, Any]:
    boundaries = raw.get("boundaries") if isinstance(raw.get("boundaries"), dict) else {}
    memory = raw.get("memory_policy") if isinstance(raw.get("memory_policy"), dict) else {}
    return {
        "scope": scope.as_dict(),
        "never_claim_human": bool(boundaries.get("never_claim_human", False)),
        "refuse_when_asked_if_ai": str(boundaries.get("refuse_when_asked_if_ai") or ""),
        "sensitive_topics": list(boundaries.get("sensitive_topics") or []),
        "never_remember": list(memory.get("never_remember") or []),
        "default_shareable": False,
    }


def propose_draft(
    client: Any,
    scope: EvolutionScope,
    *,
    evidence_id: str,
    instruction: str = "",
    root: Path | None = None,
    personas_root: Path | None = None,
) -> dict[str, Any]:
    evidence = _load_scoped(scope, "evidence", evidence_id, root)
    items = evidence.get("items") if isinstance(evidence.get("items"), list) else []
    if not items:
        raise EvolutionError("evidence set has no cited facts")
    old_yaml, current, base_checksum = current_persona_parts(
        scope.persona_id, personas_root=personas_root)
    prompt = (
        "Create a conservative persona evolution proposal from cited evidence. "
        "Return strict JSON only with optional keys identity, voice, values, narrative. "
        "Do not return boundaries, profiles, memory_policy or appearance; "
        "the server preserves those unchanged. Keep the identity name stable unless "
        "a cited identity fact explicitly establishes otherwise.\n"
        '{"identity":{"name":"...","self_description":"...","origin":"..."},'
        '"voice":{"base_tone":"...","sentence_length":"...","verbal_tics":[]},'
        '"values":["..."],"narrative":"..."}\n'
        f"CURRENT PERSONA:\n{yaml.safe_dump(current, allow_unicode=True, sort_keys=False)}\n"
        f"CITED EVIDENCE:\n{json.dumps(items, ensure_ascii=False)}\n"
        f"USER INSTRUCTION: {instruction or 'Make only changes supported by evidence.'}"
    )
    raw = client.complete([
        {"role": "system", "content": "You revise personas only within cited evidence."},
        {"role": "user", "content": prompt},
    ], temperature=0.2, max_tokens=1600, direct=True)
    proposal = _json_object(raw, "persona draft")
    candidate = copy.deepcopy(current)
    if isinstance(proposal.get("identity"), dict):
        identity = dict(candidate.get("identity") or {})
        for key in ("name", "self_description", "origin"):
            if key in proposal["identity"]:
                identity[key] = str(proposal["identity"][key] or "")
        candidate["identity"] = identity
    if isinstance(proposal.get("voice"), dict):
        voice = dict(candidate.get("voice") or {})
        for key in ("base_tone", "sentence_length", "verbal_tics",
                    "forbidden_phrases", "examples"):
            if key in proposal["voice"]:
                voice[key] = proposal["voice"][key]
        candidate["voice"] = voice
    if isinstance(proposal.get("values"), list):
        values = [
            str(value).strip() for value in proposal["values"]
            if str(value or "").strip()
        ]
        if values:
            candidate["values"] = values[:20]
    candidate.update(_protected_sections(current))
    try:
        _build_persona(copy.deepcopy(candidate), f"evolution-draft:{scope.persona_id}")
    except PersonaError as exc:
        raise EvolutionError(f"draft failed persona safety validation: {exc}") from exc

    narrative = str(proposal.get("narrative") or "").strip()
    if not narrative:
        narrative = " ".join(str(item.get("statement") or "") for item in items).strip()
    new_yaml = _canonical_yaml(candidate)
    if new_yaml == old_yaml:
        raise EvolutionError("evidence did not produce a persona difference")
    draft_id = _new_id("drf")
    draft = {
        "draft_id": draft_id,
        "scope": scope.as_dict(),
        "evidence_id": evidence_id,
        "status": "draft",
        "base_sha256": base_checksum,
        "old_yaml": old_yaml,
        "six_sections": candidate,
        "new_yaml": new_yaml,
        "diff": _diff(old_yaml, new_yaml),
        "source_evidence": items,
        "core_memories": _core_memories(evidence),
        "self_narrative": narrative,
        "retrieval_permissions": _retrieval_policy(scope, candidate),
        "privacy_boundaries": _privacy_boundaries(candidate, scope),
        "created_at": int(time.time() * 1000),
        "created_by": scope.account_id,
    }
    with _LOCK:
        _atomic_json(_record_path(scope, "drafts", draft_id, root, create=True),
                     draft, exclusive=True)
    return draft


def _next_version_no(scope: EvolutionScope, root: Path | None = None) -> int:
    return len(_list_scoped(scope, "versions", root)) + 1


def _version_package(
    scope: EvolutionScope,
    *,
    raw: dict[str, Any],
    source_evidence: list[dict[str, Any]],
    core_memories: list[dict[str, Any]],
    narrative: str,
    base_version_id: str,
    rollback_point: dict[str, Any],
    diff: str,
    status: str = "published",
    restored_version_id: str = "",
    root: Path | None = None,
) -> dict[str, Any]:
    version_id = _new_id("ver")
    package: dict[str, Any] = {
        "schema_version": 1,
        "version_id": version_id,
        "version_no": _next_version_no(scope, root),
        "status": status,
        "scope": scope.as_dict(),
        "six_sections": copy.deepcopy(raw),
        "source_evidence": copy.deepcopy(source_evidence),
        "core_memories": copy.deepcopy(core_memories),
        "self_narrative": str(narrative or ""),
        "retrieval_permissions": _retrieval_policy(scope, raw),
        "privacy_boundaries": _privacy_boundaries(raw, scope),
        "base_version_id": str(base_version_id or ""),
        "rollback_point": copy.deepcopy(rollback_point),
        "diff": str(diff or ""),
        "created_at": int(time.time() * 1000),
        "created_by": scope.account_id,
    }
    if restored_version_id:
        package["restored_version_id"] = str(restored_version_id)
    canonical = json.dumps(package, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode("utf-8")
    package["sha256"] = hashlib.sha256(canonical).hexdigest()
    return package


def _latest_version(scope: EvolutionScope, root: Path | None = None) -> dict[str, Any] | None:
    versions = _list_scoped(scope, "versions", root)
    if not versions:
        return None
    return max(versions, key=lambda item: (int(item.get("version_no") or 0),
                                            int(item.get("created_at") or 0)))


def _restore_persona_or_raise(scope: EvolutionScope, raw: dict[str, Any],
                              personas_root: Path | None) -> None:
    from libs.backup import _restore_persona

    text = _canonical_yaml(raw)
    if not _restore_persona(scope.persona_id, text, personas_root=personas_root):
        raise EvolutionError("failed to write the approved persona")


def _restore_snapshot_safely(snapshot_id: str, memory_store: Any,
                             snapshots_root: Path | None,
                             personas_root: Path | None,
                             context: str) -> None:
    from libs.backup import restore_snapshot

    try:
        restore_snapshot(snapshot_id, memory_store,
                         snapshots_root, personas_root=personas_root)
    except Exception:
        log.exception("persona evolution restore failed after %s", context)


def _write_memories(scope: EvolutionScope, memories: list[dict[str, Any]],
                    narrative: str, memory_store: Any) -> dict[str, int]:
    written = rejected = 0
    for memory in memories:
        result = memory_store.add_fact(
            str(memory.get("subject") or "I"),
            str(memory.get("predicate") or "knows"),
            str(memory.get("object") or ""),
            confidence=float(memory.get("confidence") or 0.5),
            evidence=",".join(str(x) for x in memory.get("evidence_ids") or []),
            shareable=False,
            actor="persona_evolution",
            account_id=scope.account_id,
            persona_id=scope.persona_id,
            team_id=scope.team_id,
        )
        if getattr(result, "status", "") == "rejected":
            rejected += 1
        else:
            written += 1
    if narrative:
        memory_store.set_self_narrative(narrative, persona_id=scope.persona_id)
    return {"facts_written": written, "facts_rejected": rejected,
            "narrative_written": int(bool(narrative))}


def publish_draft(
    scope: EvolutionScope,
    draft_id: str,
    *,
    memory_store: Any,
    root: Path | None = None,
    personas_root: Path | None = None,
    snapshots_root: Path | None = None,
    note: str = "",
) -> dict[str, Any]:
    with _ACTIVATION_LOCK:
        return _publish_draft(
            scope,
            draft_id,
            memory_store=memory_store,
            root=root,
            personas_root=personas_root,
            snapshots_root=snapshots_root,
            note=note,
        )


def _publish_draft(
    scope: EvolutionScope,
    draft_id: str,
    *,
    memory_store: Any,
    root: Path | None = None,
    personas_root: Path | None = None,
    snapshots_root: Path | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Human-approved publish: snapshot, validate, apply, and append a version."""
    draft = _load_scoped(scope, "drafts", draft_id, root)
    if draft.get("status") != "draft":
        raise EvolutionError("only a draft can be published")
    _old_yaml, current, checksum = current_persona_parts(
        scope.persona_id, personas_root=personas_root)
    if checksum != draft.get("base_sha256"):
        raise EvolutionError("active persona changed after draft creation; regenerate the diff")
    raw = draft.get("six_sections")
    if not isinstance(raw, dict):
        raise EvolutionError("draft has no persona sections")
    try:
        _build_persona(copy.deepcopy(raw), f"evolution-publish:{scope.persona_id}")
    except PersonaError as exc:
        raise EvolutionError(f"draft failed persona safety validation: {exc}") from exc

    from libs.backup import create_snapshot
    snapshot = create_snapshot(
        scope.persona_id, memory_store, snapshots_root,
        note=f"persona-evolution:{draft_id}:{note}".strip(":"),
        personas_root=personas_root,
    )
    with _LOCK:
        if _latest_version(scope, root) is None:
            relational = memory_store.relational(persona_id=scope.persona_id)
            baseline = _version_package(
                scope,
                raw=current,
                source_evidence=[],
                core_memories=[],
                narrative=str(relational.get("self_narrative") or ""),
                base_version_id="",
                rollback_point={
                    "snapshot_id": snapshot["snapshot_id"],
                    "previous_version_id": "",
                    "previous_yaml": _old_yaml,
                },
                diff="",
                status="baseline",
                root=root,
            )
            _atomic_json(
                _record_path(scope, "versions", baseline["version_id"], root, create=True),
                baseline, exclusive=True,
            )
    try:
        _restore_persona_or_raise(scope, raw, personas_root)
        memories = _write_memories(
            scope, list(draft.get("core_memories") or []),
            str(draft.get("self_narrative") or ""), memory_store,
        )
        with _LOCK:
            previous = _latest_version(scope, root)
            package = _version_package(
                scope,
                raw=raw,
                source_evidence=list(draft.get("source_evidence") or []),
                core_memories=list(draft.get("core_memories") or []),
                narrative=str(draft.get("self_narrative") or ""),
                base_version_id=str(previous.get("version_id") or "") if previous else "",
                rollback_point={
                    "snapshot_id": snapshot["snapshot_id"],
                    "previous_version_id": (
                        str(previous.get("version_id") or "") if previous else ""
                    ),
                    "previous_yaml": current,
                },
                diff=str(draft.get("diff") or ""),
                root=root,
            )
            _atomic_json(
                _record_path(scope, "versions", package["version_id"], root, create=True),
                package, exclusive=True,
            )
    except Exception:
        _restore_snapshot_safely(
            snapshot["snapshot_id"], memory_store, snapshots_root, personas_root,
            "publish failure",
        )
        raise

    try:
        draft["status"] = "published"
        draft["published_version_id"] = package["version_id"]
        draft["published_at"] = package["created_at"]
        with _LOCK:
            _atomic_json(_record_path(scope, "drafts", draft_id, root), draft)
    except Exception:
        # The immutable version is authoritative and already active. Keep the
        # publish successful even if the mutable draft index cannot be updated.
        log.exception("persona evolution draft status update failed: %s", draft_id)
    return {"draft_id": draft_id, "version": package, "snapshot": snapshot,
            "memory": memories}


def propose_reflection(
    client: Any,
    scope: EvolutionScope,
    *,
    signal: str,
    instruction: str = "",
    version_id: str | None = None,
    top_k: int = 6,
    root: Path | None = None,
    personas_root: Path | None = None,
) -> dict[str, Any]:
    """Turn a post-conversation reflection into a cited, non-applied diff."""
    signal = str(signal or "").strip()
    if not signal:
        raise EvolutionError("reflection signal is required")
    version = (_load_scoped(scope, "versions", version_id, root)
               if version_id else _latest_version(scope, root))
    if version is None:
        raise EvolutionNotFound("no published persona version exists")
    _old_yaml, current, base_checksum = current_persona_parts(
        scope.persona_id, personas_root=personas_root)

    memories = client.memory_search(signal, top_k=max(1, min(int(top_k), 20)))
    knowledge = client.knowledge_search(signal, top_k=max(1, min(int(top_k), 20)))
    evidence: list[dict[str, Any]] = []
    for row in memories:
        evidence.append({
            "evidence_id": f"memory:{row.get('id') or len(evidence) + 1}",
            "kind": "memory",
            "text": str(row.get("content") or row.get("text") or ""),
            "score": _as_float(row.get("score")),
            "source": {"id": str(row.get("id") or ""), "kind": "memory"},
        })
    for row in knowledge:
        meta = row.get("metadata") or row.get("meta") or {}
        if not isinstance(meta, dict):
            meta = {}
        evidence.append({
            "evidence_id": f"rag:{row.get('chunk_id') or len(evidence) + 1}",
            "kind": "knowledge",
            "text": str(row.get("content") or row.get("text") or ""),
            "score": _as_float(row.get("score")),
            "source": {
                "id": str(row.get("chunk_id") or ""),
                "kind": "rag",
                "file_name": str(meta.get("file_name") or ""),
                "task_id": str(meta.get("task_id") or ""),
            },
        })
    if not evidence:
        raise EvolutionError("reflection has no cited retrieval evidence")
    prompt = (
        "Propose a conservative persona difference after a conversation. Return strict JSON only:\n"
        '{"identity":{},"voice":{},"narrative":"","rationale":"","evidence_ids":["..."]}\n'
        "Only use evidence_ids supplied below. You may propose identity, voice, values "
        "and narrative. Do not return boundaries, profiles, memory_policy or appearance; "
        "the server keeps those unchanged. If the evidence does not justify a change, "
        "return empty identity/voice objects and omit values.\n"
        f"CURRENT PERSONA:\n{yaml.safe_dump(current, allow_unicode=True, sort_keys=False)}\n"
        f"REFLECTION: {signal}\n"
        f"USER INSTRUCTION: {instruction or 'Propose only changes justified by cited evidence.'}\n"
        f"CITED RETRIEVAL:\n{json.dumps(evidence, ensure_ascii=False)}"
    )
    result = client.complete([
        {"role": "system", "content": "You propose persona diffs only from cited evidence."},
        {"role": "user", "content": prompt},
    ], temperature=0.1, max_tokens=1400, direct=True)
    proposal = _json_object(result, "reflection proposal")
    evidence_map = {item["evidence_id"]: item for item in evidence}
    cited_ids = [str(x) for x in proposal.get("evidence_ids") or []]
    cited = [evidence_map[x] for x in cited_ids if x in evidence_map]
    if not cited:
        raise EvolutionError("reflection proposal did not cite valid evidence")

    candidate = copy.deepcopy(current)
    if isinstance(proposal.get("identity"), dict):
        identity = dict(candidate.get("identity") or {})
        for key in ("name", "self_description", "origin"):
            if key in proposal["identity"]:
                identity[key] = str(proposal["identity"][key] or "")
        candidate["identity"] = identity
    if isinstance(proposal.get("voice"), dict):
        voice = dict(candidate.get("voice") or {})
        for key in ("base_tone", "sentence_length", "verbal_tics",
                    "forbidden_phrases", "examples"):
            if key in proposal["voice"]:
                voice[key] = proposal["voice"][key]
        candidate["voice"] = voice
    if isinstance(proposal.get("values"), list):
        values = [
            str(value).strip() for value in proposal["values"]
            if str(value or "").strip()
        ]
        if values:
            candidate["values"] = values[:20]
    candidate.update(_protected_sections(current))
    try:
        _build_persona(copy.deepcopy(candidate), f"evolution-reflection:{scope.persona_id}")
    except PersonaError as exc:
        raise EvolutionError(f"reflection failed persona safety validation: {exc}") from exc
    new_yaml = _canonical_yaml(candidate)
    if new_yaml == _canonical_yaml(current):
        raise EvolutionError("reflection did not produce a persona difference")
    reflection_id = _new_id("ref")
    record = {
        "reflection_id": reflection_id,
        "scope": scope.as_dict(),
        "version_id": version["version_id"],
        "status": "proposed",
        "signal": signal,
        "rationale": str(proposal.get("rationale") or ""),
        "evidence": cited,
        "base_sha256": base_checksum,
        "six_sections": candidate,
        "self_narrative": str(proposal.get("narrative") or ""),
        "diff": _diff(_old_yaml, new_yaml),
        "created_at": int(time.time() * 1000),
        "created_by": scope.account_id,
    }
    with _LOCK:
        _atomic_json(_record_path(scope, "reflections", reflection_id, root, create=True),
                     record, exclusive=True)
    return record


def reflection_to_draft(
    scope: EvolutionScope,
    reflection_id: str,
    *,
    root: Path | None = None,
    personas_root: Path | None = None,
) -> dict[str, Any]:
    reflection = _load_scoped(scope, "reflections", reflection_id, root)
    if reflection.get("status") != "proposed":
        raise EvolutionError("reflection is no longer proposable")
    _old_yaml, current, checksum = current_persona_parts(
        scope.persona_id, personas_root=personas_root)
    if checksum != reflection.get("base_sha256"):
        raise EvolutionError("active persona changed after this reflection")
    raw = reflection.get("six_sections")
    if not isinstance(raw, dict):
        raise EvolutionError("reflection has no persona sections")
    source = list(reflection.get("evidence") or [])
    evidence_items = [
        {
            "evidence_id": str(item.get("evidence_id") or ""),
            "category": "knowledge" if item.get("kind") == "knowledge" else "experience",
            "statement": str(item.get("text") or ""),
            "quote": str(item.get("text") or ""),
            "confidence": _as_float(item.get("score")),
            "source": dict(item.get("source") or {}),
        }
        for item in source if isinstance(item, dict)
    ]
    old_yaml = _canonical_yaml(current)
    new_yaml = _canonical_yaml(raw)
    draft_id = _new_id("drf")
    draft = {
        "draft_id": draft_id,
        "scope": scope.as_dict(),
        "reflection_id": reflection_id,
        "evidence_id": "",
        "status": "draft",
        "base_sha256": checksum,
        "old_yaml": old_yaml,
        "six_sections": raw,
        "new_yaml": new_yaml,
        "diff": _diff(old_yaml, new_yaml),
        "source_evidence": evidence_items,
        "core_memories": _core_memories({"items": evidence_items}),
        "self_narrative": str(reflection.get("self_narrative") or ""),
        "retrieval_permissions": _retrieval_policy(scope, raw),
        "privacy_boundaries": _privacy_boundaries(raw, scope),
        "created_at": int(time.time() * 1000),
        "created_by": scope.account_id,
    }
    with _LOCK:
        _atomic_json(_record_path(scope, "drafts", draft_id, root, create=True),
                     draft, exclusive=True)
    return draft


def rollback_version(
    scope: EvolutionScope,
    version_id: str,
    *,
    memory_store: Any,
    root: Path | None = None,
    personas_root: Path | None = None,
    snapshots_root: Path | None = None,
    note: str = "",
) -> dict[str, Any]:
    with _ACTIVATION_LOCK:
        return _rollback_version(
            scope,
            version_id,
            memory_store=memory_store,
            root=root,
            personas_root=personas_root,
            snapshots_root=snapshots_root,
            note=note,
        )


def _rollback_version(
    scope: EvolutionScope,
    version_id: str,
    *,
    memory_store: Any,
    root: Path | None = None,
    personas_root: Path | None = None,
    snapshots_root: Path | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Restore an earlier persona package and append a rollback version."""
    target = _load_scoped(scope, "versions", version_id, root)
    raw = target.get("six_sections")
    if not isinstance(raw, dict):
        raise EvolutionError("target version has no persona sections")
    try:
        _build_persona(copy.deepcopy(raw), f"evolution-rollback:{scope.persona_id}")
    except PersonaError as exc:
        raise EvolutionError(f"target version failed safety validation: {exc}") from exc
    _old_yaml, current, _checksum = current_persona_parts(
        scope.persona_id, personas_root=personas_root)

    from libs.backup import create_snapshot
    snapshot = create_snapshot(
        scope.persona_id, memory_store, snapshots_root,
        note=f"persona-evolution-rollback:{version_id}:{note}".strip(":"),
        personas_root=personas_root,
    )
    try:
        _restore_persona_or_raise(scope, raw, personas_root)
        memory_store.set_self_narrative(
            str(target.get("self_narrative") or ""), persona_id=scope.persona_id)
        with _LOCK:
            previous = _latest_version(scope, root)
            package = _version_package(
                scope,
                raw=raw,
                source_evidence=list(target.get("source_evidence") or []),
                core_memories=list(target.get("core_memories") or []),
                narrative=str(target.get("self_narrative") or ""),
                base_version_id=str(previous.get("version_id") or "") if previous else "",
                rollback_point={
                    "snapshot_id": snapshot["snapshot_id"],
                    "previous_version_id": (
                        str(previous.get("version_id") or "") if previous else ""
                    ),
                    "previous_yaml": current,
                    "restored_version_id": version_id,
                },
                diff=_diff(_old_yaml, _canonical_yaml(raw)),
                status="rollback",
                restored_version_id=version_id,
                root=root,
            )
            _atomic_json(
                _record_path(scope, "versions", package["version_id"], root, create=True),
                package, exclusive=True,
            )
    except Exception:
        _restore_snapshot_safely(
            snapshot["snapshot_id"], memory_store, snapshots_root, personas_root,
            "rollback failure",
        )
        raise

    return {"restored_version_id": version_id, "version": package,
            "snapshot": snapshot}


def list_materials(scope: EvolutionScope, root: Path | None = None) -> list[dict[str, Any]]:
    return list(reversed(_list_scoped(scope, "materials", root)))


def get_material(scope: EvolutionScope, record_id: str,
                 root: Path | None = None) -> dict[str, Any]:
    return _load_scoped(scope, "materials", record_id, root)


def list_evidence(scope: EvolutionScope, root: Path | None = None) -> list[dict[str, Any]]:
    return list(reversed(_list_scoped(scope, "evidence", root)))


def get_evidence(scope: EvolutionScope, record_id: str,
                 root: Path | None = None) -> dict[str, Any]:
    return _load_scoped(scope, "evidence", record_id, root)


def list_drafts(scope: EvolutionScope, root: Path | None = None) -> list[dict[str, Any]]:
    return list(reversed(_list_scoped(scope, "drafts", root)))


def get_draft(scope: EvolutionScope, record_id: str,
              root: Path | None = None) -> dict[str, Any]:
    return _load_scoped(scope, "drafts", record_id, root)


def list_versions(scope: EvolutionScope, root: Path | None = None) -> list[dict[str, Any]]:
    rows = sorted(
        _list_scoped(scope, "versions", root),
        key=lambda item: (int(item.get("version_no") or 0),
                          int(item.get("created_at") or 0)),
        reverse=True,
    )
    return rows


def get_version(scope: EvolutionScope, record_id: str,
                root: Path | None = None) -> dict[str, Any]:
    return _load_scoped(scope, "versions", record_id, root)


def list_reflections(scope: EvolutionScope, root: Path | None = None) -> list[dict[str, Any]]:
    return list(reversed(_list_scoped(scope, "reflections", root)))


def get_reflection(scope: EvolutionScope, record_id: str,
                   root: Path | None = None) -> dict[str, Any]:
    return _load_scoped(scope, "reflections", record_id, root)


__all__ = [
    "CATEGORIES",
    "EvolutionError",
    "EvolutionNotFound",
    "EvolutionScope",
    "classify_material",
    "current_persona_parts",
    "extract_evidence",
    "get_draft",
    "get_evidence",
    "get_material",
    "get_reflection",
    "get_version",
    "ingest_material",
    "list_drafts",
    "list_evidence",
    "list_materials",
    "list_reflections",
    "list_versions",
    "propose_draft",
    "propose_reflection",
    "publish_draft",
    "reflection_to_draft",
    "rollback_version",
    "wait_for_material",
]
