"""自迭代提案路由（5 端点，从「CLI 才看得见」搬到界面上）。

为什么需要这一层
----------------
提案流水线跑通之后，裁决仍然只能读 `out/proposals/*.json` 和 diff 文件——
也就是说「明天档」只有写代码的人看得见。要让这套东西成为产品的一部分，
提案必须能被列出来、点开看 diff、再按一下决定合入还是丢弃。

状态机（终态不可逆）
--------------------
    ready ──apply──► applied
      └───discard──► discarded
    rejected / tests_failed / review_rejected ──discard──► discarded

`ready` 是唯一允许合入的状态。预审否决（review_rejected）的提案**不能**被
这里的接口救回来——要推翻预审得重新跑一笔提案，而不是绕过裁决。这是故意的：
给"否决后一键覆盖"的能力，等于把预审变成装饰。

RBAC：全部 admin。提案改动的是项目本身，不是某个用户的资源。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from libs.code_proposal import Proposal, apply_proposal, discard_proposal
from services.api import _app_ctx as api

router = APIRouter()

# 允许合入的状态；其余只能丢弃
_APPLICABLE = ("ready",)
_TERMINAL = ("applied", "rolled_back", "discarded")


def _dir() -> Path:
    # 与 CLI 共用同一个落盘目录（libs.code_proposal.PROPOSAL_DIR）。
    # 以前 API 和脚本各写一处字符串，改路径时必然漏一边。
    from libs.code_proposal import PROPOSAL_DIR
    return PROPOSAL_DIR


def _load(proposal_id: str) -> dict[str, Any]:
    p = _dir() / f"{proposal_id}.json"
    if not p.is_file():
        raise HTTPException(status_code=404, detail=f"提案不存在: {proposal_id}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"提案文件损坏: {e}")


def _save(data: dict[str, Any]) -> None:
    p = _dir() / f"{data['proposal_id']}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _to_proposal(d: dict[str, Any]) -> Proposal:
    """从落盘 JSON 重建对象（apply/discard 需要 worktree 与 files）。"""
    return Proposal(
        proposal_id=d.get("proposal_id", ""),
        persona_id=d.get("persona_id", ""),
        stance=d.get("stance", "?"),
        task=d.get("task", ""),
        worktree=d.get("worktree", ""),
        files=tuple(d.get("files") or ()),
        added=int(d.get("added") or 0),
        removed=int(d.get("removed") or 0),
        diff=d.get("diff", ""),
        gate_ok=bool(d.get("gate_ok", True)),
        gate_reasons=tuple(d.get("gate_reasons") or ()),
        intent_change=bool(d.get("intent_change", False)),
        intent_files=tuple(d.get("intent_files") or ()),
        risks=tuple(d.get("risks") or ()),
        review=dict(d.get("review") or {}),
        snapshot_id=d.get("snapshot_id", ""),
        status=d.get("status", "draft"),
    )


def _summary(d: dict[str, Any]) -> dict[str, Any]:
    """列表用的摘要：不含 diff 全文（一笔 400 行 diff 会把列表撑爆）。"""
    tests = d.get("tests") or {}
    return {
        "proposal_id": d.get("proposal_id"),
        "persona_id": d.get("persona_id"),
        "stance": d.get("stance"),
        "task": (d.get("task") or "")[:160],
        "status": d.get("status"),
        "files": d.get("files") or [],
        "added": d.get("added", 0),
        "removed": d.get("removed", 0),
        "gate_ok": d.get("gate_ok", True),
        "intent_change": d.get("intent_change", False),
        "intent_files": d.get("intent_files") or [],
        "tests_green": bool(tests.get("green")),
        "tests_summary": tests.get("summary", ""),
        "review_verdict": (d.get("review") or {}).get("verdict", ""),
        "risk_count": len(d.get("risks") or []),
        "created_ts": d.get("created_ts", 0),
    }


@router.get("/proposal/list")
def proposal_list(request: Request, limit: int = 50,
                  persona_id: str = "", status: str = "") -> dict[str, Any]:
    """列出提案（admin）。按创建时间倒序；可按人格 / 状态过滤。"""
    api.require_role(request, api.ROLE_ADMIN)
    d = _dir()
    if not d.is_dir():
        return {"ok": True, "items": [], "total": 0}
    rows: list[dict[str, Any]] = []
    for f in d.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001
            continue                                       # 坏文件跳过，不影响列表
        if persona_id and data.get("persona_id") != persona_id:
            continue
        if status and data.get("status") != status:
            continue
        rows.append(_summary(data))
    rows.sort(key=lambda r: r.get("created_ts") or 0, reverse=True)
    return {"ok": True, "items": rows[:max(1, min(limit, 200))], "total": len(rows)}


@router.get("/proposal/{proposal_id}")
def proposal_detail(proposal_id: str, request: Request) -> dict[str, Any]:
    """提案详情（admin）：含 diff 全文、门禁、测试输出、预审裁决、风险。"""
    api.require_role(request, api.ROLE_ADMIN)
    d = _load(proposal_id)
    return {
        "ok": True, **d,
        "can_apply": d.get("status") in _APPLICABLE,
        "can_discard": d.get("status") not in _TERMINAL,
        "worktree_alive": bool(d.get("worktree")) and Path(d["worktree"]).is_dir(),
    }


@router.post("/proposal/{proposal_id}/apply")
def proposal_apply(proposal_id: str, request: Request) -> dict[str, Any]:
    """合入工作区（admin）。只允许 ready；失败整笔不生效（git apply 原子）。

    合入后**不会**自动 commit——改动停在工作区，等人工 review 再提交。
    """
    api.require_role(request, api.ROLE_ADMIN)
    d = _load(proposal_id)
    if d.get("status") in _TERMINAL:
        raise HTTPException(status_code=400, detail=f"提案已是终态 {d['status']}，不能重复操作")
    prop = _to_proposal(d)
    ok, msg = apply_proposal(prop)
    if not ok:
        # 失败不改状态：让用户能修好（比如清理工作区）后重试
        raise HTTPException(status_code=409, detail=msg)
    d["status"] = "applied"
    # snapshot_id 由 apply_proposal 打在提案对象上，必须落回 JSON——否则回滚时
    # 找不到快照（实测：apply 成功、快照也打了，回滚却说"没有快照记录"）。
    d["snapshot_id"] = prop.snapshot_id
    _save(d)
    return {"ok": True, "detail": msg, "proposal_id": proposal_id,
            "status": "applied", "snapshot_id": prop.snapshot_id}


@router.post("/proposal/{proposal_id}/discard")
def proposal_discard(proposal_id: str, request: Request) -> dict[str, Any]:
    """丢弃提案（admin）：删 worktree，主工作区本来就没被碰过。"""
    api.require_role(request, api.ROLE_ADMIN)
    d = _load(proposal_id)
    if d.get("status") in _TERMINAL:
        raise HTTPException(status_code=400, detail=f"提案已是终态 {d['status']}")
    prop = _to_proposal(d)
    discard_proposal(prop)
    d["status"] = "discarded"
    _save(d)
    return {"ok": True, "proposal_id": proposal_id, "status": "discarded"}


@router.get("/proposal/policy/{persona_id}")
def proposal_policy(persona_id: str, request: Request) -> dict[str, Any]:
    """某人格的工程策略（admin）：界面用来解释「为什么它只能改这么大」。"""
    api.require_role(request, api.ROLE_ADMIN)
    from libs.engineering_policy import load as load_policy
    try:
        p = load_policy(persona_id)
    except Exception as e:                                 # noqa: BLE001
        raise HTTPException(status_code=404, detail=f"人格不可用: {e}")
    return {"ok": True, **p.to_dict()}


# ---------------------------------------------------------------- 异步生成
# 请求体模型定义在 main.py（ProposalCreateBody）：router 模块级写
# ``class X(api.BaseModel)`` 会在导入时求值，那时 main 还没加载完 → RuntimeError。


def _make_runner():
    """构造后台执行器：LLM → create_proposal → 落盘。

    在**线程里**跑，所以这里不能碰 request；需要的东西都在 params 里。
    LLM 单独放大输出预算——对话档 1024 tokens 连半个文件都写不完（实测）。
    """
    import logging
    from dataclasses import replace

    from libs.backends import BackendChain, backend_config_from_dialogue
    from libs.code_proposal import (ProposalError, apply_text_patches,
                                    build_generation_prompt, create_proposal,
                                    parse_patches, strip_fence)
    from libs.engineering_policy import load as load_policy
    from libs.persona import load_persona_by_id

    cfg = api._state.get("config")
    if cfg is None:
        raise ProposalError("配置未就绪，先等 API 启动完成")
    bc = backend_config_from_dialogue(cfg.dialogue)
    eps = [replace(e, max_tokens=8000) for e in bc.llm_endpoints()]
    if not eps:
        raise ProposalError("没有可用的 LLM 配置，无法生成提案")
    chain = BackendChain("code", [e.build() for e in eps],
                         logger=logging.getLogger("proposal"))

    def runner(params: dict[str, Any]) -> str:
        persona_id = params["persona_id"]
        task = params["task"]
        files = params["files"]
        persona = load_persona_by_id(persona_id)
        policy = load_policy(persona_id)

        def generate(rel_path: str, old: str, pol):
            msgs = build_generation_prompt(persona, pol, rel_path, old, task,
                                           params["patch"])
            raw = "".join(chain.invoke_stream("stream", msgs))
            if params["patch"]:
                return apply_text_patches(old, parse_patches(raw))
            return strip_fence(raw)

        prop = create_proposal(
            persona_id=persona_id, task=task, target_files=files,
            generate_fn=generate, policy=policy,
            test_targets=params.get("tests") or None,
            keep_worktree=True,
        )
        # 落盘：界面靠这个 JSON 生存
        d = prop.to_dict()
        d["policy"] = policy.to_dict()
        _dir().mkdir(parents=True, exist_ok=True)
        (_dir() / f"{prop.proposal_id}.json").write_text(
            json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        return prop.proposal_id

    return runner


@router.post("/proposal/create")
def proposal_create(req: api.ProposalCreateBody, request: Request) -> dict[str, Any]:
    """发起一笔提案（admin，异步）。

    立刻返回 job_id；生成 + 门禁 + 测试在后台跑，前端轮询 `/proposal/job/{id}`。
    同步做会让 HTTP 挂几十秒，而且客户端一断就白跑。
    """
    api.require_role(request, api.ROLE_ADMIN)
    from libs import proposal_jobs
    from libs.code_proposal import ProposalError

    task = (req.task or "").strip()
    if len(task) < 6:
        raise HTTPException(status_code=400, detail="任务描述太短，至少一句话说清要改什么")
    try:
        files = [proposal_jobs.safe_target(f) for f in req.files if f.strip()]
    except proposal_jobs.JobError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not files:
        raise HTTPException(status_code=400, detail="至少要指定一个目标文件")
    if proposal_jobs.busy():
        raise HTTPException(status_code=429, detail="已有提案在生成，等它跑完再来（生成要几十秒）")

    try:
        runner = _make_runner()
    except Exception as e:                                 # noqa: BLE001
        # 配置缺失 / 没有可用 LLM 都走这里：503 比 500 诚实，说明是依赖问题不是代码 bug
        raise HTTPException(status_code=503, detail=f"生成器不可用: {e}")

    job_id = proposal_jobs.submit(
        {"persona_id": req.persona_id, "task": task, "files": files,
         "tests": req.tests or None, "patch": bool(req.patch)},
        runner)
    return {"ok": True, "job_id": job_id, "status": "queued",
            "note": "已排队。生成 + 门禁 + 测试要十几到几十秒，轮询 /proposal/job/{job_id}。"}


@router.get("/proposal/job/{job_id}")
def proposal_job(job_id: str, request: Request) -> dict[str, Any]:
    """查生成进度（admin）。done 时 `proposal_id` 可直接拿去详情页。"""
    api.require_role(request, api.ROLE_ADMIN)
    from libs import proposal_jobs
    j = proposal_jobs.get(job_id)
    if j is None:
        raise HTTPException(status_code=404, detail="任务不存在（进程重启后会丢，提案本身已落盘）")
    return {"ok": True, **j}


# ---------------------------------------------------------------- 昨天档：快照与回滚
# 路径用两段（/proposal/snapshot/...）是故意的：``/proposal/{proposal_id}`` 会吃掉
# 一切单段路径，写成 ``/proposal/snapshots`` 永远命中详情端点。
@router.get("/proposal/snapshot/list")
def proposal_snapshot_list(request: Request, limit: int = 30) -> dict[str, Any]:
    """最近的合入前快照（admin）。表现为「昨天」：每一笔都是一次可退回的落点。"""
    api.require_role(request, api.ROLE_ADMIN)
    from libs import snapshots
    items = [s.to_dict() for s in snapshots.list_all(max(1, min(limit, 100)))]
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/proposal/today/state")
def proposal_today(request: Request) -> dict[str, Any]:
    """「今天」：当前基线 + 待办概况（admin）。

    三档里「今天」本来不是新能力——git、健康检查、提案列表都已经有了，
    缺的是把它们放在同一个视野里。所以这里只做**聚合**，不引入任何新来源：
    免得同一件事有两个说法。

    只做只读查询：不跑测试（那要 80 秒）、不改任何状态。
    """
    api.require_role(request, api.ROLE_ADMIN)
    import subprocess
    import time as _t

    from libs import snapshots

    def git(*args: str) -> str:
        p = subprocess.run(["git", *args], cwd=str(api.ROOT.parent),
                           capture_output=True, text=True)
        return p.stdout.strip() if p.returncode == 0 else ""

    porcelain = [ln for ln in git("status", "--porcelain").splitlines() if ln.strip()]
    # 前两位是 index/worktree 状态：第一位非空 = 已 staged
    staged = [ln for ln in porcelain if ln[:1].strip()]
    head = git("rev-parse", "--short", "HEAD")
    branch = git("rev-parse", "--abbrev-ref", "HEAD")

    ready = applied = 0
    if _dir().is_dir():
        for f in _dir().glob("*.json"):
            try:
                st = json.loads(f.read_text(encoding="utf-8")).get("status")
            except Exception:                              # noqa: BLE001
                continue
            if st == "ready":
                ready += 1
            elif st == "applied":
                applied += 1

    snaps = snapshots.list_all(1)
    startup = api._state.get("startup_ts") or 0

    # 测试基线读 conftest 落的盘（pytest 结束时写一次），不在这里跑测试——
    # 全量 80 秒，每次开页面都跑是不可接受的。age_h 让前端能标注"这是多久前的"。
    baseline = None
    bp = api.ROOT / "data" / "pytest_baseline.json"
    if bp.is_file():
        try:
            b = json.loads(bp.read_text(encoding="utf-8"))
            age_h = (int(_t.time() * 1000) - int(b.get("ts") or 0)) / 3_600_000
            baseline = {**b, "age_h": round(age_h, 1), "stale": age_h > 24}
        except Exception:                                  # noqa: BLE001
            baseline = None

    return {
        "ok": True,
        "code": {"branch": branch, "head": head,
                 "dirty_files": len(porcelain), "staged_files": len(staged)},
        "proposals": {"ready": ready, "applied_uncommitted": applied},
        "snapshots": {"count": len(snapshots.list_all(200)),
                      "latest_ts": snaps[0].ts if snaps else 0},
        "tests": baseline,
        "runtime": {"uptime_s": int(_t.time()) - startup if startup else 0,
                    "autonomy_enabled": bool(getattr(
                        api._state.get("config"), "autonomy", None)
                        and api._state["config"].autonomy.enabled)},
    }


@router.post("/proposal/{proposal_id}/rollback")
def proposal_rollback(proposal_id: str, request: Request) -> dict[str, Any]:
    """回滚一次已合入的改动（admin）。

    只动这笔提案碰过的文件——你手上别的未提交改动一根毛都不碰（这正是当初要
    单独做快照、而不是用 ``git checkout`` 的原因）。
    """
    api.require_role(request, api.ROLE_ADMIN)
    from libs import snapshots
    d = _load(proposal_id)
    if d.get("status") != "applied":
        raise HTTPException(status_code=400,
                            detail=f"只有 applied 的提案能回滚（当前 {d.get('status')}）")
    snap_id = d.get("snapshot_id") or ""
    if not snap_id:
        raise HTTPException(status_code=400, detail="这笔提案没有快照记录，无法回滚")
    snap = snapshots.find(snap_id)
    if snap is None:
        raise HTTPException(status_code=404, detail=f"快照不存在或已清理: {snap_id}")
    ok, msg = snapshots.restore(snap)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    d["status"] = "rolled_back"
    d["rollback"] = {"snap_id": snap_id, "ts": int(time.time() * 1000),
                     "detail": msg}
    _save(d)
    return {"ok": True, "detail": msg, "status": "rolled_back", "snap_id": snap_id}
