"""精调流水线 · PostgreSQL 后端

职责
----
- voice_model CRUD + 状态机校验（draft→training→ready→published→archived）
- voice_train_job 任务生命周期（queued→preparing→training→evaluating→done|failed|cancelled）
- 审计写入 voice_model_audit

权限边界
--------
本层不做 RBAC——只负责数据存取和状态合法性。权限在 services/api/main.py
的端点里用 require_role 强制。

与 RBAC 配套的辅助方法（owner 校验用）：
    get(model_id) -> VoiceModel | None       # 含 account_id，调用方判 owner
    is_owner(model_id, account_id) -> bool
"""
from __future__ import annotations

import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from libs import pg_probe
from libs.persona_pg import PGConfig

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- 常量
# 状态机：允许的状态转移
VOICE_MODEL_STATES = ("draft", "training", "ready", "published", "archived")
VOICE_MODEL_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"training", "archived"},
    "training": {"ready", "draft", "archived"},  # 训练失败可回 draft
    "ready": {"published", "archived", "training"},  # 可重训
    "published": {"archived"},  # 已发布只能归档（不能回 ready）
    "archived": set(),  # 终态
}

TRAIN_JOB_STATUSES = ("queued", "preparing", "training", "evaluating",
                      "done", "failed", "cancelled")
TRAIN_JOB_ACTIVE = ("queued", "preparing", "training", "evaluating")

BASE_ENGINES = ("cosyvoice2", "soulx_singer", "gpt_sovits", "rvc")
TRAIN_MODES = ("quick", "full")  # quick: 5~10min 素材；full: 30min+

# executor = 真正跑训练的执行器。rvc 走本机 RVC 训练流水线（GPU）；
# placeholder 只登记任务不落权重（历史占位，保留兼容）。
EXECUTORS = ("local_lora", "cloud_gpu", "rvc", "placeholder")


# ---------------------------------------------------------------- 异常
class VoiceModelError(Exception):
    """精调流水线基础异常。"""


class VoiceModelNotFound(VoiceModelError):
    """模型不存在。"""


class InvalidStateTransition(VoiceModelError):
    """非法状态转移。"""


class InsufficientMaterial(VoiceModelError):
    """素材不达标（时长/转录缺失等）。"""


# ---------------------------------------------------------------- 数据类
@dataclass(frozen=True)
class VoiceModel:
    model_id: str
    account_id: str
    persona_id: str | None
    name: str
    description: str
    state: str
    base_engine: str
    train_mode: str
    ref_audio_path: str | None
    ref_audio_duration_s: float | None
    ref_text: str | None
    extra_samples: list[dict]
    ckpt_path: str | None
    train_meta: dict
    demo_audio_path: str | None
    demo_text: str
    published_at: Any
    published_by: str | None
    created_at: Any
    updated_at: Any


# ---------------------------------------------------------------- 连接
def _connect(cfg: PGConfig | None = None):
    cfg = cfg or PGConfig.from_env()
    # 同 persona_pg：先做 0.3s TCP 预检，端口不通直接判离线，
    # 避免 PG 离线时列表接口白等 4s 连接超时。
    if not pg_probe.tcp_reachable(cfg.host, cfg.port):
        raise VoiceModelError(
            f"PostgreSQL 未连接（{cfg.host}:{cfg.port} 端口不可达）")
    return psycopg2.connect(
        host=cfg.host, port=cfg.port, user=cfg.user,
        password=cfg.password, dbname=cfg.dbname,
        connect_timeout=int(os.getenv("LDT_PG_CONNECT_TIMEOUT", "2")),
        cursor_factory=RealDictCursor,
    )


def _now_ms() -> int:
    return int(time.time() * 1000)


def _gen_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


_PERSONA_COLUMN_READY = False
_PERSONA_COLUMN_FAILED = False


def ensure_schema() -> None:
    """给老库补 ``voice_model.persona_id`` 列（幂等，进程内只跑一次）。

    与 libs/persona_pg 的 appearance 列同一纪律：DDL 后必须 commit，
    否则事务快照会长期持锁。

    补列失败（库只读/PG 离线）**不能**当作就绪：仅告警一次，之后本进程内
    所有读写都按「无 persona_id 列」降级（见 create/list_models/set_persona），
    否则带该列的 SQL 会抛 UndefinedColumn 变成 500。
    """
    global _PERSONA_COLUMN_READY, _PERSONA_COLUMN_FAILED
    if _PERSONA_COLUMN_READY or _PERSONA_COLUMN_FAILED:
        return
    try:
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE voice_model ADD COLUMN IF NOT EXISTS persona_id TEXT")
            conn.commit()
        _PERSONA_COLUMN_READY = True
    except Exception as e:                                   # noqa: BLE001
        _PERSONA_COLUMN_FAILED = True
        log.warning(
            "voice_model.persona_id 补列失败（库只读/无 DDL 权限？）：%s；"
            "本进程内按无该列降级", e)


def _persona_column_ok() -> bool:
    """persona_id 列可用？（会先尝试补列，失败则本进程内降级）。"""
    ensure_schema()
    return _PERSONA_COLUMN_READY


# ---------------------------------------------------------------- 行→对象
def _row_to_model(row: dict) -> VoiceModel:
    return VoiceModel(
        model_id=row["model_id"],
        account_id=row["account_id"],
        persona_id=row.get("persona_id"),
        name=row["name"],
        description=row["description"],
        state=row["state"],
        base_engine=row["base_engine"],
        train_mode=row["train_mode"],
        ref_audio_path=row["ref_audio_path"],
        ref_audio_duration_s=row["ref_audio_duration_s"],
        ref_text=row["ref_text"],
        extra_samples=row["extra_samples"] or [],
        ckpt_path=row["ckpt_path"],
        train_meta=row["train_meta"] or {},
        demo_audio_path=row["demo_audio_path"],
        demo_text=row["demo_text"],
        published_at=row["published_at"],
        published_by=row["published_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


# ---------------------------------------------------------------- 审计
def _audit(conn, model_id: str, action: str, actor: str,
           old_state: str | None = None, new_state: str | None = None,
           detail: dict | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO voice_model_audit (ts, model_id, action, actor, "
            " old_state, new_state, detail) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (_now_ms(), model_id, action, actor, old_state, new_state,
             Json(detail or {})),
        )


# ---------------------------------------------------------------- CRUD
def create(account_id: str, name: str, description: str = "",
           base_engine: str = "cosyvoice2", train_mode: str = "quick",
           persona_id: str | None = None) -> VoiceModel:
    """新建音色模型（draft 状态）。"""
    if not name.strip():
        raise VoiceModelError("name 不能为空")
    if base_engine not in BASE_ENGINES:
        raise VoiceModelError(f"base_engine 必须是 {BASE_ENGINES} 之一")
    if train_mode not in TRAIN_MODES:
        raise VoiceModelError(f"train_mode 必须是 {TRAIN_MODES} 之一")

    has_persona = _persona_column_ok()
    if persona_id and not has_persona:
        log.warning("voice_model.persona_id 列不可用，新建模型 %s 的 persona 绑定被丢弃",
                    name)
    model_id = _gen_id("vm")
    with _connect() as conn:
        with conn.cursor() as cur:
            if has_persona:
                cur.execute(
                    "INSERT INTO voice_model (model_id, account_id, persona_id, name, "
                    " description, base_engine, train_mode) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (model_id, account_id, (persona_id or "").strip() or None,
                     name.strip(), description.strip(), base_engine, train_mode),
                )
            else:
                cur.execute(
                    "INSERT INTO voice_model (model_id, account_id, name, "
                    " description, base_engine, train_mode) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (model_id, account_id, name.strip(), description.strip(),
                     base_engine, train_mode),
                )
        _audit(conn, model_id, "create", account_id,
               new_state="draft",
               detail={"name": name, "engine": base_engine,
                       "persona_id": persona_id})
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


def get(model_id: str) -> VoiceModel | None:
    """按 model_id 取模型（不存在返回 None）。"""
    ensure_schema()
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM voice_model WHERE model_id=%s", (model_id,))
            row = cur.fetchone()
            return _row_to_model(row) if row else None


def list_models(account_id: str | None = None, state: str | None = None,
                published_only: bool = False,
                persona_id: str | None = None) -> list[VoiceModel]:
    """列表查询。

    - account_id 非空：只看该账号的（user 视角）
    - state 过滤状态
    - published_only=True：只看已发布（guest 视角）
    - persona_id 非空：只看绑定该人格的
    """
    if persona_id and not _persona_column_ok():
        raise VoiceModelError(
            "voice_model.persona_id 列不可用（补列失败），无法按人格过滤")
    sql = "SELECT * FROM voice_model WHERE 1=1"
    params: list[Any] = []
    if published_only:
        sql += " AND state='published'"
    elif account_id:
        sql += " AND account_id=%s"
        params.append(account_id)
    if state:
        sql += " AND state=%s"
        params.append(state)
    if persona_id:
        sql += " AND persona_id=%s"
        params.append(persona_id)
    sql += " ORDER BY updated_at DESC"
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return [_row_to_model(r) for r in cur.fetchall()]


def is_owner(model_id: str, account_id: str) -> bool:
    """是否属主（RBAC 辅助）。"""
    m = get(model_id)
    return m is not None and m.account_id == account_id


def set_persona(model_id: str, persona_id: str | None, actor: str) -> VoiceModel:
    """绑定/解绑人格（persona_id=None 解绑）。"""
    m = get(model_id)
    if not m:
        raise VoiceModelNotFound(f"model {model_id} 不存在")
    if not _persona_column_ok():
        raise VoiceModelError(
            "voice_model.persona_id 列不可用（补列失败），无法绑定人格")
    pid = (persona_id or "").strip() or None
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE voice_model SET persona_id=%s, updated_at=NOW()"
                " WHERE model_id=%s", (pid, model_id))
        _audit(conn, model_id, "bind_persona", actor,
               detail={"persona_id": pid})
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


# ---------------------------------------------------------------- 素材上传
def upload_ref(model_id: str, actor: str, ref_audio_path: str,
               duration_s: float, ref_text: str,
               extra_samples: list[dict] | None = None) -> VoiceModel:
    """上传参考音素材。仅 draft 状态可改（ready 后想改先归档重建）。

    素材门槛校验（按 train_mode）：
      - quick: 5~10min（300~600s）单参考音即可
      - full:  ≥30min（1800s）+ 必须有逐字转录
    """
    m = get(model_id)
    if not m:
        raise VoiceModelNotFound(f"model {model_id} 不存在")
    if m.state != "draft":
        raise InvalidStateTransition(
            f"当前状态 {m.state} 不可改素材（仅 draft 可改）")

    if not ref_text.strip():
        raise InsufficientMaterial("参考音必须附逐字转录（零样本/精调都要）")

    if m.train_mode == "quick":
        if duration_s < 5 or duration_s > 600:
            raise InsufficientMaterial(
                f"quick 模式素材时长 5s~600s，当前 {duration_s:.1f}s")
    else:  # full
        if duration_s < 1800:
            raise InsufficientMaterial(
                f"full 模式素材时长 ≥1800s（30min），当前 {duration_s:.1f}s")

    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE voice_model SET ref_audio_path=%s, ref_audio_duration_s=%s, "
                " ref_text=%s, extra_samples=%s, updated_at=NOW() WHERE model_id=%s",
                (ref_audio_path, duration_s, ref_text.strip(),
                 Json(extra_samples or []), model_id),
            )
        _audit(conn, model_id, "upload", actor,
               detail={"duration_s": duration_s, "samples": len(extra_samples or [])})
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


# ---------------------------------------------------------------- 训练
def start_train(model_id: str, actor: str, executor: str = "placeholder",
                train_config: dict | None = None) -> str:
    """触发训练：校验状态 + 建 job + 模型状态切到 training。返回 job_id。"""
    if executor not in EXECUTORS:
        raise VoiceModelError(f"executor 必须是 {EXECUTORS} 之一")
    m = get(model_id)
    if not m:
        raise VoiceModelNotFound(f"model {model_id} 不存在")
    if m.state not in ("draft", "ready"):  # ready 可重训
        raise InvalidStateTransition(
            f"当前状态 {m.state} 不可发起训练（仅 draft/ready 可）")
    if not m.ref_audio_path:
        # RVC 训练吃「数据集目录」而不是单条参考音（train_config.dataset_dir），
        # 所以 rvc 执行器不强制先上传 ref_audio。
        if executor == "rvc" and (train_config or {}).get("dataset_dir"):
            pass
        else:
            raise InsufficientMaterial("先上传参考音再训练")

    # 防并发：同一模型不允许有 active job
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS n FROM voice_train_job "
                " WHERE model_id=%s AND status = ANY(%s)",
                (model_id, list(TRAIN_JOB_ACTIVE)),
            )
            if cur.fetchone()["n"] > 0:
                raise InvalidStateTransition(f"模型 {model_id} 已有进行中的训练任务")

            job_id = _gen_id("vtj")
            cur.execute(
                "INSERT INTO voice_train_job (job_id, model_id, account_id, executor, "
                " train_config) VALUES (%s,%s,%s,%s,%s)",
                (job_id, model_id, actor, executor, Json(train_config or {})),
            )
            cur.execute(
                "UPDATE voice_model SET state='training', updated_at=NOW() "
                " WHERE model_id=%s", (model_id,),
            )
        _audit(conn, model_id, "train_start", actor,
               old_state=m.state, new_state="training",
               detail={"job_id": job_id, "executor": executor})
        conn.commit()
    return job_id


def update_train_progress(job_id: str, status: str, progress: float = 0.0,
                          current_step: str = "", log_tail: str = "",
                          error: str | None = None,
                          metrics: dict | None = None) -> None:
    """训练执行器回报进度（executor 进程调）。"""
    if status not in TRAIN_JOB_STATUSES:
        raise VoiceModelError(f"status 必须是 {TRAIN_JOB_STATUSES} 之一")
    with _connect() as conn:
        with conn.cursor() as cur:
            updates = ["status=%s", "progress=%s", "current_step=%s", "log_tail=%s"]
            params: list[Any] = [status, progress, current_step, log_tail[-4096:]]
            if error:
                updates.append("error=%s"); params.append(error)
            if metrics:
                updates.append("metrics=%s"); params.append(Json(metrics))
            if status in ("preparing", "training") and progress == 0:
                updates.append("started_at=COALESCE(started_at, NOW())")
            if status in ("done", "failed", "cancelled"):
                updates.append("finished_at=NOW()")
            params.append(job_id)
            cur.execute(
                f"UPDATE voice_train_job SET {', '.join(updates)} WHERE job_id=%s",
                params,
            )
        conn.commit()


def finish_train(job_id: str, actor: str, ckpt_path: str,
                 demo_audio_path: str | None = None,
                 demo_text: str = "",
                 metrics: dict | None = None) -> VoiceModel:
    """训练完成回写：job=done + model.state=ready + 落 ckpt/demo 路径。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT model_id, status FROM voice_train_job WHERE job_id=%s",
                (job_id,),
            )
            row = cur.fetchone()
            if not row:
                raise VoiceModelNotFound(f"job {job_id} 不存在")
            model_id = row["model_id"]

            cur.execute(
                "UPDATE voice_train_job SET status='done', progress=1.0, "
                " finished_at=NOW(), metrics=%s WHERE job_id=%s",
                (Json(metrics or {}), job_id),
            )
            cur.execute(
                "UPDATE voice_model SET state='ready', ckpt_path=%s, "
                " demo_audio_path=%s, demo_text=%s, train_meta=%s, updated_at=NOW() "
                " WHERE model_id=%s",
                (ckpt_path, demo_audio_path, demo_text,
                 Json(metrics or {}), model_id),
            )
        _audit(conn, model_id, "train_done", actor,
               old_state="training", new_state="ready",
               detail={"job_id": job_id, "ckpt": ckpt_path})
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


def fail_train(job_id: str, actor: str, error: str) -> VoiceModel:
    """训练失败回写：job=failed + model.state=draft（可改素材重试）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT model_id FROM voice_train_job WHERE job_id=%s", (job_id,),
            )
            row = cur.fetchone()
            if not row:
                raise VoiceModelNotFound(f"job {job_id} 不存在")
            model_id = row["model_id"]
            cur.execute(
                "UPDATE voice_train_job SET status='failed', error=%s, "
                " finished_at=NOW() WHERE job_id=%s", (error, job_id),
            )
            cur.execute(
                "UPDATE voice_model SET state='draft', updated_at=NOW() "
                " WHERE model_id=%s", (model_id,),
            )
        _audit(conn, model_id, "train_done", actor,
               old_state="training", new_state="draft",
               detail={"job_id": job_id, "error": error})
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


def cancel_train(job_id: str, actor: str, reason: str = "训练已取消") -> VoiceModel:
    """训练被主动取消的回写：job=cancelled + model.state=draft（可改素材重试）。

    与 fail_train 的区别只在 job 状态与审计动作：异常/卡死是 failed，
    用户主动中止是 cancelled——前端要能把两者分开显示。
    """
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT model_id FROM voice_train_job WHERE job_id=%s", (job_id,),
            )
            row = cur.fetchone()
            if not row:
                raise VoiceModelNotFound(f"job {job_id} 不存在")
            model_id = row["model_id"]
            cur.execute(
                "UPDATE voice_train_job SET status='cancelled', error=%s, "
                " finished_at=NOW() WHERE job_id=%s", (reason, job_id),
            )
            cur.execute(
                "UPDATE voice_model SET state='draft', updated_at=NOW() "
                " WHERE model_id=%s", (model_id,),
            )
        _audit(conn, model_id, "train_cancel", actor,
               old_state="training", new_state="draft",
               detail={"job_id": job_id, "reason": reason})
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


def list_train_jobs(model_id: str, limit: int = 20) -> list[dict]:
    """某模型的训练历史（新→旧）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM voice_train_job WHERE model_id=%s "
                " ORDER BY created_at DESC LIMIT %s", (model_id, limit),
            )
            return [dict(r) for r in cur.fetchall()]


def get_active_job(model_id: str) -> dict | None:
    """取模型当前 active 的 job（无则 None）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM voice_train_job WHERE model_id=%s "
                " AND status = ANY(%s) ORDER BY created_at DESC LIMIT 1",
                (model_id, list(TRAIN_JOB_ACTIVE)),
            )
            row = cur.fetchone()
            return dict(row) if row else None


# ---------------------------------------------------------------- 发布/归档/删除
def publish(model_id: str, actor: str) -> VoiceModel:
    """发布：ready → published。published 后 guest 可见可听，TTS 引擎可加载。"""
    m = get(model_id)
    if not m:
        raise VoiceModelNotFound(f"model {model_id} 不存在")
    if m.state != "ready":
        raise InvalidStateTransition(
            f"仅 ready 状态可发布，当前 {m.state}")
    if not m.ckpt_path:
        raise VoiceModelError("ckpt_path 未落盘，不能发布")
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE voice_model SET state='published', published_at=NOW(), "
                " published_by=%s, updated_at=NOW() WHERE model_id=%s",
                (actor, model_id),
            )
        _audit(conn, model_id, "publish", actor,
               old_state="ready", new_state="published")
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


def archive(model_id: str, actor: str) -> VoiceModel:
    """归档：任何非终态 → archived。归档后不再用、不可恢复。"""
    m = get(model_id)
    if not m:
        raise VoiceModelNotFound(f"model {model_id} 不存在")
    if m.state == "archived":
        return m
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE voice_model SET state='archived', updated_at=NOW() "
                " WHERE model_id=%s", (model_id,),
            )
        _audit(conn, model_id, "archive", actor,
               old_state=m.state, new_state="archived")
        conn.commit()
    return get(model_id)  # type: ignore[return-value]


def delete(model_id: str, actor: str) -> None:
    """硬删（含训练 job 级联）。仅归档后可删，防误删已发布模型。"""
    m = get(model_id)
    if not m:
        raise VoiceModelNotFound(f"model {model_id} 不存在")
    if m.state != "archived":
        raise InvalidStateTransition("仅 archived 状态可删除（先归档再删）")
    with _connect() as conn:
        _audit(conn, model_id, "delete", actor,
               old_state="archived", detail={"name": m.name})
        with conn.cursor() as cur:
            cur.execute("DELETE FROM voice_model WHERE model_id=%s", (model_id,))
        conn.commit()


# ---------------------------------------------------------------- 审计查询
def list_audit(model_id: str, limit: int = 50) -> list[dict]:
    """某模型的操作历史（新→旧）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM voice_model_audit WHERE model_id=%s "
                " ORDER BY ts DESC LIMIT %s", (model_id, limit),
            )
            return [dict(r) for r in cur.fetchall()]
