"""记忆检索/统计/列举/删除路由（5 端点，从 main.py 拆出）。

- /memory/recall        给模型看的语义召回（拼好文本）
- /memory/recall/detail 同一次召回的逐条明细（解释"为什么是它"）
- /memory/stats         记忆库统计
- /memory/list          给人看的按时间倒序全量列举
- DELETE /memory/{table}/{row_id}  手动删一条（写错/隐私，删后不记得但审计留痕）

memory 属个人数据 → user+（guest 不可见）。团队三路检索：私密 ∪ 团队共享 ∪ 全局。

_recall_scope helper 只在本域使用，随路由一起搬。共享符号（_mem / _active_scope /
_load_state / require_role / ROLE_*）走 api. 前缀以保住 monkeypatch 与测试直接访问。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from libs.nexusflow import NexusFlowError, request_scope
from services.api import _app_ctx as api

router = APIRouter()


def _recall_scope(persona_id: str | None, team_id: str | None,
                  all_scopes: bool) -> tuple[str | None, str | None]:
    """把「显式 persona/team / 缺省激活人格 / 全范围」收成一对 (pid, tid)。"""
    if all_scopes:
        return None, None
    if persona_id is None and team_id is None:
        return api._active_scope()
    from libs import personas as _ps
    from libs.memory import DEFAULT_TEAM
    pid = persona_id
    # 只给了 persona 没给 team → 带上它所属团队（三路并集更全）
    if team_id is not None:
        tid = team_id
    elif pid:
        tid = _ps.team_of(pid)
    else:
        tid = DEFAULT_TEAM
    return pid, tid


@router.get("/memory/recall")
def memory_recall(request: Request, query: str, top_k: int = 5,
                  persona_id: str | None = None, team_id: str | None = None,
                  all_scopes: bool = False) -> dict[str, Any]:
    """记忆检索（给模型看，按相关度取）。记忆属个人数据 → user+（guest 不可见）。"""
    api._load_state()
    account, _ = api.require_role(request, api.ROLE_USER)
    pid, tid = _recall_scope(persona_id, team_id, all_scopes)
    try:
        cfg = api._state.get("config")
        with request_scope(
            account_id=account,
            persona_id=pid,
            team_id=tid,
            profile=getattr(cfg.dialogue, "profile", "private") if cfg else "private",
        ):
            res = api._mem().recall(
                query=query, top_k=top_k, persona_id=pid, team_id=tid
            )
        return {"text": res.text, "truncated": res.truncated,
                "elapsed_ms": round(res.elapsed_ms, 1),
                "scope": {"persona_id": pid, "team_id": tid}}
    except NexusFlowError:
        raise
    except Exception as e:                    # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/memory/recall/detail")
def memory_recall_detail(request: Request, query: str, top_k: int = 5,
                         persona_id: str | None = None, team_id: str | None = None,
                         all_scopes: bool = False) -> dict[str, Any]:
    """同一次召回的**逐条明细**：为什么是它、多少分、多久以前。"""
    api._load_state()
    account, _ = api.require_role(request, api.ROLE_USER)
    pid, tid = _recall_scope(persona_id, team_id, all_scopes)
    try:
        cfg = api._state.get("config")
        with request_scope(
            account_id=account,
            persona_id=pid,
            team_id=tid,
            profile=getattr(cfg.dialogue, "profile", "private") if cfg else "private",
        ):
            res = api._mem().recall(
                query=query, top_k=top_k, persona_id=pid, team_id=tid
            )
    except NexusFlowError:
        raise
    except Exception as e:                    # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(e))

    now_ms = int(time.time() * 1000)
    items: list[dict[str, Any]] = []
    for it in list(res.episodes) + list(res.facts):
        reasons = list(getattr(it, "reasons", ()) or ())
        bits = list(reasons)
        if it.score:
            bits.append(f"相似度 {it.score:.3f}")
        if it.salience:
            bits.append(f"显著度 {it.salience:.2f}")
        if it.confidence < 1.0:
            bits.append(f"置信度 {it.confidence:.2f}")
        items.append({
            "kind": it.kind,
            "row_id": it.row_id,
            "ts": it.ts,
            "age_days": round(max(0, now_ms - it.ts) / 86_400_000, 1),
            "text": it.text,
            "score": round(float(it.score), 4),
            "salience": round(float(it.salience), 3),
            "confidence": round(float(it.confidence), 3),
            "reasons": reasons,
            "why": " · ".join(bits),
        })

    # 汇总：先说「几条靠语义、几条靠近年显著度」，页面不必自己猜
    by_reason: dict[str, int] = {}
    for it in items:
        for r in it["reasons"] or ["其他"]:
            by_reason[r] = by_reason.get(r, 0) + 1
    return {
        "query": query,
        "elapsed_ms": round(res.elapsed_ms, 1),
        "truncated": res.truncated,
        "scope": {"persona_id": pid, "team_id": tid},
        "counts": {
            "episodic": len(res.episodes),
            "semantic": len(res.facts),
            "total": len(items),
        },
        "summary": [f"{k} {v} 条" for k, v in sorted(by_reason.items(), key=lambda kv: -kv[1])],
        "items": items,
        "relational": dict(res.relational),
    }


@router.get("/memory/stats")
def memory_stats(request: Request) -> dict[str, Any]:
    api._load_state()
    account, _ = api.require_role(request, api.ROLE_USER)
    try:
        pid, tid = api._active_scope()
        with request_scope(account_id=account, persona_id=pid, team_id=tid):
            return api._mem().stats()
    except NexusFlowError:
        raise
    except Exception as e:                    # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/memory/list")
def memory_list(request: Request, kind: str = "all", limit: int = 50,
                include_archived: bool = False) -> dict[str, Any]:
    """按时间倒序列出记忆（记忆浏览器用）。**不过滤 shareable**。

    v2.0 记忆隔离：admin 见全部账户的记忆，user 只见自己 account_id 的，guest 403。
    """
    api._load_state()
    account, role = api.require_role(request, api.ROLE_USER)
    if kind not in ("all", "episodic", "semantic"):
        raise HTTPException(status_code=400, detail="kind 只能是 all/episodic/semantic")
    try:
        # admin 看全部（account_id=None）；user 只看自己
        scope = None if role == api.ROLE_ADMIN else account
        pid, tid = api._active_scope()
        with request_scope(account_id=account, persona_id=pid, team_id=tid):
            items = api._mem().list_memories(
                kind=kind,
                limit=max(1, min(limit, 200)),
                include_archived=include_archived,
                account_id=scope,
            )
        return {"items": items, "count": len(items), "kind": kind,
                "scope": ("all" if scope is None else account)}
    except NexusFlowError:
        raise
    except Exception as e:                    # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/memory/{table}/{row_id}")
def memory_delete(table: str, row_id: str, request: Request) -> dict[str, Any]:
    """手动删除一条记忆（admin）。

    为什么必须有：此前记忆**只能看、不能删**——说错一句「我叫 X」、或误存了
    隐私，就永久留在库里；而存储层 ``delete()``（带审计）一直存在，只是没有
    出口。个人自用时这是最影响信任的一个洞：不能忘，就不敢说真话。

    语义：删了就是"不记得"（检索与列表都不会再出现），但 ``memory_audit``
    保留 delete 痕迹——删除动作本身可追溯（设计文档 §8.1）。
    只允许 ``episodic``（事件）/ ``semantic``（事实）；关系评分不支持单条删。
    """
    api._load_state()
    account, role = api.require_role(request, api.ROLE_ADMIN)
    if table not in ("episodic", "semantic"):
        raise HTTPException(status_code=400,
                            detail="只能删 episodic（事件）或 semantic（事实）")
    cfg = api._state.get("config")
    delete_id: int | str = row_id
    if cfg is None or not cfg.nexusflow.enabled:
        try:
            delete_id = int(row_id)
        except ValueError as e:
            raise HTTPException(status_code=400, detail="row_id 必须是整数") from e
    try:
        with request_scope(account_id=account):
            gone = api._mem().delete(table, delete_id, actor=account)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not gone:
        raise HTTPException(status_code=404,
                            detail=f"{table} 里没有 id={row_id}（可能已被删）")
    return {"ok": True, "table": table, "row_id": row_id, "deleted": True}
