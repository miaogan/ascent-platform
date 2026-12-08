"""Human-approved persona evolution workflow API."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


def _client() -> Any:
    api._load_state()
    client = api._state.get("nexusflow_client")
    if client is None:
        from libs.nexusflow import CapabilityUnavailable
        raise CapabilityUnavailable()
    return client


def _tenant_id() -> str:
    cfg = api._state.get("config")
    nexusflow = getattr(cfg, "nexusflow", None)
    return str(getattr(nexusflow, "tenant_id", "") or "default")


def _scope(account: str, *, persona_id: str, team_id: str | None,
           profile: str = "private", shareable: bool = False) -> Any:
    from libs import personas
    from libs.persona_evolution import EvolutionScope

    resolved_team = str(team_id or "").strip()
    if not resolved_team:
        try:
            resolved_team = personas.team_of(persona_id)
        except Exception:                                   # noqa: BLE001
            resolved_team = personas.DEFAULT_TEAM
    return EvolutionScope(
        tenant_id=_tenant_id(),
        account_id=account,
        persona_id=str(persona_id),
        team_id=resolved_team,
        profile=str(profile),
        shareable=bool(shareable),
    )


def _scope_from_query(request: Request, persona_id: str,
                      team_id: str | None = None,
                      profile: str = "private",
                      shareable: bool = False) -> Any:
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    return _scope(account, persona_id=persona_id, team_id=team_id,
                  profile=profile, shareable=shareable)


def _call(fn, *args: Any, **kwargs: Any) -> Any:
    from libs.persona_evolution import EvolutionError, EvolutionNotFound

    try:
        return fn(*args, **kwargs)
    except EvolutionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except EvolutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ascend/evolution/materials")
def evolution_material_ingest(req: api.EvolutionMaterialRequest,
                              request: Request) -> dict[str, Any]:
    """Upload, classify, and enqueue one source document for RAG ingestion."""
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    scope = _scope(account, persona_id=req.persona_id, team_id=req.team_id,
                   profile=req.profile, shareable=req.shareable)
    from libs import persona_evolution as evolution

    record = _call(
        evolution.ingest_material,
        _client(),
        scope,
        title=req.title,
        text=req.text,
        categories=req.categories,
        kb_id=req.kb_id,
        wait_seconds=max(0.0, min(float(req.wait_seconds), 30.0)),
    )
    return {"ok": True, "material": record}


@router.get("/ascend/evolution/materials")
def evolution_material_list(request: Request, persona_id: str,
                            team_id: str | None = None,
                            profile: str = "private",
                            shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    rows = _call(evolution.list_materials, scope)
    return {"materials": rows, "count": len(rows)}


@router.get("/ascend/evolution/materials/{material_id}")
def evolution_material_get(material_id: str, request: Request,
                           persona_id: str,
                           team_id: str | None = None,
                           profile: str = "private",
                           shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    return _call(evolution.get_material, scope, material_id)


@router.post("/ascend/evolution/materials/{material_id}/extract")
def evolution_material_extract(material_id: str,
                               req: api.EvolutionExtractRequest,
                               request: Request) -> dict[str, Any]:
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    scope = _scope(account, persona_id=req.persona_id, team_id=req.team_id,
                   profile=req.profile, shareable=req.shareable)
    from libs import persona_evolution as evolution

    evidence = _call(
        evolution.extract_evidence,
        _client(),
        scope,
        material_id,
        top_k=req.top_k,
        wait_seconds=max(0.0, min(float(req.wait_seconds), 30.0)),
    )
    return {"ok": True, "evidence": evidence}


@router.get("/ascend/evolution/evidence")
def evolution_evidence_list(request: Request, persona_id: str,
                            team_id: str | None = None,
                            profile: str = "private",
                            shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    rows = _call(evolution.list_evidence, scope)
    return {"evidence": rows, "count": len(rows)}


@router.get("/ascend/evolution/evidence/{evidence_id}")
def evolution_evidence_get(evidence_id: str, request: Request,
                           persona_id: str,
                           team_id: str | None = None,
                           profile: str = "private",
                           shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    return _call(evolution.get_evidence, scope, evidence_id)


@router.post("/ascend/evolution/drafts")
def evolution_draft_create(req: api.EvolutionDraftRequest,
                           request: Request) -> dict[str, Any]:
    """Create a validated diff without changing the active persona."""
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    scope = _scope(account, persona_id=req.persona_id, team_id=req.team_id,
                   profile=req.profile, shareable=req.shareable)
    from libs import persona_evolution as evolution

    draft = _call(
        evolution.propose_draft,
        _client(),
        scope,
        evidence_id=req.evidence_id,
        instruction=req.instruction,
    )
    return {"ok": True, "draft": draft}


@router.get("/ascend/evolution/drafts")
def evolution_draft_list(request: Request, persona_id: str,
                         team_id: str | None = None,
                         profile: str = "private",
                         shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    rows = _call(evolution.list_drafts, scope)
    return {"drafts": rows, "count": len(rows)}


@router.get("/ascend/evolution/drafts/{draft_id}")
def evolution_draft_get(draft_id: str, request: Request, persona_id: str,
                        team_id: str | None = None,
                        profile: str = "private",
                        shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    return _call(evolution.get_draft, scope, draft_id)


@router.post("/ascend/evolution/drafts/{draft_id}/publish")
def evolution_draft_publish(draft_id: str, req: api.EvolutionPublishRequest,
                            request: Request) -> dict[str, Any]:
    """Human approval: snapshot, activate, write memories, append a version."""
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    scope = _scope(account, persona_id=req.persona_id, team_id=req.team_id,
                   profile=req.profile, shareable=req.shareable)
    from libs import persona_evolution as evolution

    result = _call(
        evolution.publish_draft,
        scope,
        draft_id,
        memory_store=api._mem(),
        note=req.note,
    )
    api.log.warning("persona evolution published: draft=%s version=%s persona=%s",
                    draft_id, result["version"]["version_id"], req.persona_id)
    return {"ok": True, **result}


@router.get("/ascend/evolution/versions")
def evolution_version_list(request: Request, persona_id: str,
                           team_id: str | None = None,
                           profile: str = "private",
                           shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    rows = _call(evolution.list_versions, scope)
    return {"versions": rows, "count": len(rows)}


@router.get("/ascend/evolution/versions/{version_id}")
def evolution_version_get(version_id: str, request: Request, persona_id: str,
                          team_id: str | None = None,
                          profile: str = "private",
                          shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    return _call(evolution.get_version, scope, version_id)


@router.post("/ascend/evolution/versions/{version_id}/rollback")
def evolution_version_rollback(version_id: str,
                               req: api.EvolutionRollbackRequest,
                               request: Request) -> dict[str, Any]:
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    scope = _scope(account, persona_id=req.persona_id, team_id=req.team_id,
                   profile=req.profile, shareable=req.shareable)
    from libs import persona_evolution as evolution

    result = _call(
        evolution.rollback_version,
        scope,
        version_id,
        memory_store=api._mem(),
        note=req.note,
    )
    api.log.warning("persona evolution rollback: target=%s new=%s persona=%s",
                    version_id, result["version"]["version_id"], req.persona_id)
    return {"ok": True, **result}


@router.post("/ascend/evolution/reflections")
def evolution_reflection_create(req: api.EvolutionReflectionRequest,
                                request: Request) -> dict[str, Any]:
    """Produce a cited persona-difference proposal; never apply it automatically."""
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    scope = _scope(account, persona_id=req.persona_id, team_id=req.team_id,
                   profile=req.profile, shareable=req.shareable)
    from libs import persona_evolution as evolution

    reflection = _call(
        evolution.propose_reflection,
        _client(),
        scope,
        signal=req.signal,
        instruction=req.instruction,
        version_id=req.version_id,
        top_k=req.top_k,
    )
    return {"ok": True, "reflection": reflection}


@router.get("/ascend/evolution/reflections")
def evolution_reflection_list(request: Request, persona_id: str,
                              team_id: str | None = None,
                              profile: str = "private",
                              shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    rows = _call(evolution.list_reflections, scope)
    return {"reflections": rows, "count": len(rows)}


@router.get("/ascend/evolution/reflections/{reflection_id}")
def evolution_reflection_get(reflection_id: str, request: Request,
                             persona_id: str,
                             team_id: str | None = None,
                             profile: str = "private",
                             shareable: bool = False) -> dict[str, Any]:
    scope = _scope_from_query(request, persona_id, team_id, profile, shareable)
    from libs import persona_evolution as evolution

    return _call(evolution.get_reflection, scope, reflection_id)


@router.post("/ascend/evolution/reflections/{reflection_id}/draft")
def evolution_reflection_to_draft(reflection_id: str,
                                  req: api.EvolutionPublishRequest,
                                  request: Request) -> dict[str, Any]:
    """Promote a reflection only into a reviewable draft, still not active."""
    account, _role = api.require_role(request, api.ROLE_ADMIN)
    scope = _scope(account, persona_id=req.persona_id, team_id=req.team_id,
                   profile=req.profile, shareable=req.shareable)
    from libs import persona_evolution as evolution

    draft = _call(evolution.reflection_to_draft, scope, reflection_id)
    return {"ok": True, "draft": draft}
