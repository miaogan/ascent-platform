"""N1 人格创建向导路由：LLM 起草六段、形象检索/生图/候选/选定、完成度。

helper（模板/草稿合并/候选目录）与请求模型留 main.py，router 经 ``api.``
访问；外观双写、magic-byte 判定等共用 helper 也保持单一落点。
"""
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from services.api import _app_ctx as api

router = APIRouter()


@router.post("/persona/wizard/draft")
def persona_wizard_draft(req: api.PersonaWizardDraftRequest, request: Request) -> dict[str, Any]:
    """「让 LLM 帮我补全」：起草六段，不落盘。

    没配 LLM / 调用失败 / 返回不是合法 JSON 时退回模板（source=template），
    向导不会因为模型不可用而卡住。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    name = (req.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="先填名称，再让 LLM 补全")

    base = api._wizard_template(name, req.tagline, req.style)
    draft, source, note = base, "template", "未调用 LLM，已用模板补全，可继续手动修改。"
    cortex = api._state.get("cortex")
    if cortex is not None:
        try:
            result = cortex.run(api._wizard_prompt(name, req.tagline, req.style))
            parsed = api._extract_json_object(getattr(result, "response_text", "") or "")
            if parsed:
                merged = api._merge_wizard_draft(base, parsed)
                if merged == base:
                    # LLM 不可用时启发式会把整段 prompt 回显，被抠出来的正是 prompt 里
                    # 那份 {"self_description": "..."} 示例——全占位符等于没起草。
                    # 这种时候必须如实说"用了模板"，不能谎报 source=llm（否则用户保存的是
                    # 一份六段全 "..." 的空壳人格，2026-11-21 实测踩到）。
                    note = ("LLM 只回显了字段示例（没有有效内容），已用模板补全，可继续手动修改。")
                else:
                    draft, source = merged, "llm"
                    note = "LLM 已起草六段，请逐条过目后保存。"
            else:
                note = "LLM 返回的不是合法 JSON，已退回模板。"
        except Exception as e:                              # noqa: BLE001
            note = f"LLM 补全失败，已退回模板：{e}"
    return {"ok": True, "source": source, "draft": draft, "note": note}


@router.post("/persona/{persona_id}/art/search")
def persona_art_search(persona_id: str, req: api.ArtSearchRequest,
                       request: Request) -> dict[str, Any]:
    """网络检索「已有 IP 角色」原型（admin）。

    只保留可商用/明确授权的素材，并落地成本地候选；检索服务没配或下载
    失败都不是错误——返回空候选 + 原因，前端引导用户改走 AI 生图。
    """
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    folder = api._wizard_folder(persona_id)
    from libs import art_source

    res = art_source.search_art(req.query, limit=req.limit)
    saved: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for cand in res.get("candidates") or []:
        try:
            data = art_source.fetch_image(str(cand.get("image_url") or ""))
            saved.append(art_source.save_candidate(persona_id, folder, data, {
                "title": cand.get("title", ""),
                "source": cand.get("source", ""),
                "source_url": cand.get("page_url") or cand.get("image_url", ""),
                "license": cand.get("license", "未标注"),
                "commercial_ok": True,
                "ai_generated": False,
                "origin": "search",
            }))
        except Exception as e:                              # noqa: BLE001
            skipped.append({"title": str(cand.get("title") or ""), "reason": str(e)})
    return {
        "ok": bool(saved), "query": req.query, "provider": res.get("provider", ""),
        "candidates": saved, "skipped": skipped,
        "reason": "" if saved else (res.get("reason")
                                    or "检索到素材但都下载失败，可改用 AI 生图"),
    }


@router.post("/persona/{persona_id}/art/generate")
def persona_art_generate(persona_id: str, req: api.ArtGenerateRequest,
                         request: Request) -> dict[str, Any]:
    """AI 生图（admin）。真实服务不可用时退到本地占位图，流程不中断。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    folder = api._wizard_folder(persona_id)
    from libs import art_source, image_gen

    res = image_gen.generate(req.prompt, size=req.size, n=req.n)
    saved: list[dict[str, Any]] = []
    for cand in res.get("candidates") or []:
        try:
            saved.append(art_source.save_candidate(persona_id, folder, cand["data"], {
                "title": (req.prompt or "").strip()[:40] or "AI 生图",
                "source": cand.get("provider", "") or res.get("provider", ""),
                "source_url": "", "license": "AI 生成",
                "commercial_ok": False,          # AI 生成不默认等同「可商用授权素材」
                "ai_generated": True,
                "origin": "ai",
                "provider": cand.get("provider", "") or res.get("provider", ""),
                "note": cand.get("note", ""),
            }))
        except Exception as e:                              # noqa: BLE001
            api.log.warning("AI 生图候选落盘失败: %s", e)
    return {"ok": bool(saved), "provider": res.get("provider", ""),
            "candidates": saved, "reason": res.get("reason", "")}


@router.get("/persona/{persona_id}/art/candidates")
def persona_art_candidates(persona_id: str) -> dict[str, Any]:
    """列出该人格的候选图 + 已选定立绘的来源标记。"""
    from libs.personas import PersonaIdError
    from libs import art_source
    try:
        folder = api._persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    items = art_source.list_candidates(persona_id, folder)
    return {"items": items, "selected": art_source.read_art_meta(folder),
            "count": len(items)}


@router.get("/persona/{persona_id}/art/candidates/{candidate_id}")
def persona_art_candidate_get(persona_id: str, candidate_id: str) -> FileResponse:
    """读取候选图（公开，仅供向导预览）。"""
    from libs.personas import PersonaIdError
    from libs import art_source
    try:
        folder = api._persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))
    got = art_source.get_candidate(folder, candidate_id)
    if got is None:
        raise HTTPException(status_code=404, detail="候选图不存在或已过期")
    path, rec = got
    return FileResponse(path, media_type=rec.get("content_type") or "application/octet-stream",
                        headers={"Cache-Control": "no-store"})


@router.post("/persona/{persona_id}/art/select")
def persona_art_select(persona_id: str, req: api.ArtSelectRequest,
                       request: Request) -> dict[str, Any]:
    """选定候选图 → 落成正式立绘，并统一过 prepare_portrait 的检查。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    folder = api._wizard_folder(persona_id)
    from libs import art_source, portrait_check

    got = art_source.get_candidate(folder, req.candidate_id)
    if got is None:
        raise HTTPException(status_code=404, detail="候选图不存在或已过期")
    path, rec = got
    data = path.read_bytes()
    ext = api._sniff_image(data)
    if ext is None:
        raise HTTPException(status_code=415, detail="候选图格式不受支持")

    for old_ext in api._ART_FILE_TYPES:                          # 换格式时清掉旧文件
        old = folder / f"art.{old_ext}"
        if old.is_file():
            old.unlink()
    (folder / f"art.{ext}").write_bytes(data)

    art_url = f"/persona/{persona_id}/art"
    api._update_persona_appearance(persona_id, {"art": art_url})

    check = portrait_check.check_image(data)
    art_source.save_art_meta(folder, {
        "origin": rec.get("origin") or ("ai" if rec.get("ai_generated") else "search"),
        "title": rec.get("title", ""),
        "source": rec.get("source", ""),
        "source_url": rec.get("source_url", ""),
        "license": rec.get("license", ""),
        "commercial_ok": bool(rec.get("commercial_ok", False)),
        "ai_generated": bool(rec.get("ai_generated", False)),
        "provider": rec.get("provider", ""),
        "note": rec.get("note", ""),
        "selected_ms": int(time.time() * 1000),
        "check": {k: check.get(k) for k in ("ok", "score", "reason")},
    })
    api.log.info("向导选定立绘: %s ← 候选 %s（origin=%s，检查=%s）",
                 persona_id, req.candidate_id, rec.get("origin"), check.get("ok"))
    return {"ok": True, "art": art_url, "selected": art_source.to_public(persona_id, rec),
            "check": check}


@router.post("/persona/{persona_id}/art/check")
def persona_art_check(persona_id: str, request: Request) -> dict[str, Any]:
    """对已落盘的立绘跑一遍 prepare_portrait 检查（上传后补检查用）。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    folder = api._wizard_folder(persona_id)
    from libs import art_source, portrait_check

    for ext in api._ART_FILE_TYPES:
        path = folder / f"art.{ext}"
        if not path.is_file():
            continue
        check = portrait_check.check_image(path.read_bytes())
        meta = art_source.read_art_meta(folder)
        meta["check"] = {k: check.get(k) for k in ("ok", "score", "reason")}
        meta["checked_ms"] = int(time.time() * 1000)
        art_source.save_art_meta(folder, meta)
        return {"ok": True, "check": check}
    raise HTTPException(status_code=404, detail="还没有立绘可检查")


@router.get("/persona/{persona_id}/progress")
def persona_progress(persona_id: str) -> dict[str, Any]:
    """向导完成度：人设 / 形象 / 快速音色 / 精调音色 / 可开聊。

    只读公开信息（名字、完成标记、素材来源），不返回六段全文。
    """
    from libs import personas as _ps
    from libs import art_source
    from libs.personas import PersonaIdError
    try:
        folder = api._persona_dir(persona_id)
    except PersonaIdError as e:
        raise HTTPException(status_code=400, detail=str(e))

    exists = persona_id in _ps.list_personas()
    if not exists:
        return {"persona_id": persona_id, "exists": False, "items": [],
                "missing": ["persona"], "ready_to_chat": False, "card": {}}

    raw = api._read_persona_raw(persona_id)
    idnt = raw.get("identity") or {}
    app = raw.get("appearance") or {}
    name = str(idnt.get("name") or "")
    desc = str(idnt.get("self_description") or "")
    persona_ok = bool(name and desc and (raw.get("values") or []))

    art_meta = art_source.read_art_meta(folder)
    has_art = bool(app.get("art")) or any((folder / f"art.{e}").is_file()
                                          for e in api._ART_FILE_TYPES)

    has_ref, ref_ms = False, 0
    try:
        wav = api._voice_ref_dir(persona_id) / "prompt.wav"
        if wav.is_file():
            has_ref = True
            ref_ms = int(api._wav_duration_s(wav.read_bytes()) * 1000)
    except Exception:                                       # noqa: BLE001
        pass

    models: list[dict[str, Any]] = []
    try:
        from libs import voice_model_pg as _vm
        for m in _vm.list_models(persona_id=persona_id):
            models.append({"model_id": m.model_id, "name": m.name, "state": m.state})
    except Exception:                                       # noqa: BLE001
        models = []
    has_model = any(m["state"] in ("ready", "published") for m in models)
    training_now = sum(1 for m in models if m["state"] == "training")

    items = [
        {"key": "persona", "title": "人设", "required": True, "ok": persona_ok,
         "detail": f"{name}：{desc[:40]}" if name else "还没填名称与一句话定位",
         "hint": "名称 + 一句话定位 + 六段（可让 LLM 补全）"},
        {"key": "art", "title": "形象（可选）", "required": False, "ok": has_art,
         "detail": "已选定立绘" if has_art else "还没选形象",
         "hint": "网络检索 / AI 生图 / 本地上传，三选一"},
        {"key": "voice_ref", "title": "快速音色（可选）", "required": False, "ok": has_ref,
         "detail": f"参考音 {ref_ms / 1000:.1f}s" if has_ref else "还没上传参考音",
         "hint": "3~10s 干声 + 逐字稿，立即可用"},
        {"key": "voice_model", "title": "精调音色（可选）", "required": False, "ok": has_model,
         "detail": ("已就绪" if has_model else
                    (f"训练中（{training_now} 个任务）" if training_now else "还没训练")),
         "hint": "在音色页上传数据集 → 训练 → 发布"},
    ]
    missing = [it["key"] for it in items if not it["ok"]]

    return {
        "persona_id": persona_id, "exists": True, "items": items, "missing": missing,
        "ready_to_chat": persona_ok,
        "card": {
            "persona_id": persona_id, "name": name,
            "tagline": desc[:60], "art": app.get("art", ""),
            "art_meta": art_meta, "has_voice": has_ref or has_model,
            "voice_ref_ms": ref_ms,
        },
        "voice": {"has_ref": has_ref, "ref_ms": ref_ms, "models": models,
                  "training_now": training_now, "queue_position": training_now + 1},
    }
