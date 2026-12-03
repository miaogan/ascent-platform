"""唯一 SQL 出口（TECHNICAL §1.4）。

本次 5 个路由器（画像 / 面试 / 笔试 / 报告 / 历史）都读写同一批表：SQL 一旦散在路由层，
字段名、排序口径与 JSON 反序列化就会各写一遍并各自漂移。因此这里集中：

- 所有 `INSERT / SELECT / UPDATE` 只出现在本文件；
- `payload JSON` 列的 `model_validate_json` / `json.loads` 也只在这里；
- **查不到返回 `None`，不抛异常** —— 由路由层翻成 `NOT_FOUND` 中文提示，这是错误映射的唯一分工点。
"""

import json
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core import db as db_errors, redis_cache
from app.core.config import get_settings
from app.core.context import DEFAULT_USER_ID, get_current_user_id
from app.core.db import SQL_NOW_ISO, Connection, active_backend, connection, next_id
from app.schemas import Profile, Report, ResumeMeta, TimelineEvent

RUN_RUNNING = "running"
RUN_COMPLETED = "completed"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _uid() -> str:
    """当前用户 id（`deps.current_user` 写入 ContextVar；默认 `'default'` 供 CLI / 存量数据）。"""
    return get_current_user_id()


def _row_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    payload = json.loads(row["payload"])
    return payload if isinstance(payload, dict) else {}


def _run_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    """runs 行 → 服务层通用字典（payload 已解析，供面试 / 笔试 / 报告 / 历史共用）。"""
    return {
        "id": row["id"],
        "kind": row["kind"],
        "profile_id": row["profile_id"],
        "payload": _row_payload(row),
        "status": row["status"],
        "created_at": row["created_at"],
    }


# --- documents -----------------------------------------------------------


def insert_document(meta: ResumeMeta, text: str, *, mime: str = "application/octet-stream") -> None:
    """抽取正文入库（原文件不落盘）。

    `ResumeMeta` 无 mime 字段，故 mime 由调用方传入，缺省记通用二进制 MIME；
    上传路由传真实 `content_type`，与 `documents.mime` 列口径保持一致。
    """
    with connection() as conn:
        conn.execute(
            "INSERT INTO documents "
            "(id, user_id, file_name, mime, chars, sections, text, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                meta.resume_id,
                _uid(),
                meta.file_name,
                mime,
                meta.chars,
                meta.sections,
                text,
                _now(),
            ),
        )


def get_document(document_id: str) -> dict[str, Any] | None:
    """文档元信息 + 正文：`{text, file_name, created_at}`，查不到 `None`。

    画像合并要「来源文件名 / 抓取时间」写进证据链，润色要正文与文件名 —— 三者同一行，
    故一次读出；`get_document_text` 复用它，读路径因此只有一份 SQL。
    """
    with connection() as conn:
        row = conn.execute(
            "SELECT text, file_name, created_at FROM documents WHERE id = ? AND user_id = ?",
            (document_id, _uid()),
        ).fetchone()
    if row is None:
        return None
    return {
        "text": str(row["text"]),
        "file_name": row["file_name"],
        "created_at": row["created_at"],
    }


def get_document_text(document_id: str) -> str | None:
    document = get_document(document_id)
    return None if document is None else str(document["text"])


def get_document_stats(document_id: str) -> dict[str, Any] | None:
    """文档展示元信息（file_name / chars / sections），查不到 `None`。

    异步画像任务（r30）受理时用它把展示元信息定格进 `profile_jobs` 行，
    轮询响应无需再回查 documents 表。
    """
    with connection() as conn:
        row = conn.execute(
            "SELECT file_name, chars, sections FROM documents WHERE id = ? AND user_id = ?",
            (document_id, _uid()),
        ).fetchone()
    if row is None:
        return None
    return {
        "file_name": str(row["file_name"]),
        "chars": int(row["chars"]),
        "sections": int(row["sections"]),
    }


def get_document_version(document_id: str) -> dict[str, Any] | None:
    """简历版本详情元信息（`get_document_stats` 的补集：含 mime 与上传时间，仍不含正文）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT file_name, mime, chars, sections, created_at FROM documents "
            "WHERE id = ? AND user_id = ?",
            (document_id, _uid()),
        ).fetchone()
    if row is None:
        return None
    return {
        "file_name": str(row["file_name"]),
        "mime": str(row["mime"] or ""),
        "chars": int(row["chars"]),
        "sections": int(row["sections"]),
        "created_at": str(row["created_at"]),
    }


def list_documents(limit: int = 20) -> list[dict[str, Any]]:
    """简历版本列表（上传时间倒序）：只取展示元信息，正文不参与（r60 版本对比）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, file_name, mime, chars, sections, created_at FROM documents "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (_uid(), limit),
        ).fetchall()
    return [
        {
            "resume_id": row["id"],
            "file_name": row["file_name"],
            "mime": str(row["mime"] or ""),
            "chars": int(row["chars"]),
            "sections": int(row["sections"]),
            "created_at": str(row["created_at"]),
        }
        for row in rows
    ]


# --- profiles ------------------------------------------------------------

_PROFILE_UPSERT = (
    "INSERT INTO profiles (id, user_id, document_id, payload, created_at, updated_at) "
    "VALUES (?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at "
    "WHERE profiles.user_id = excluded.user_id"
)


def insert_profile(profile: Profile) -> None:
    now = _now()
    with connection() as conn:
        conn.execute(
            _PROFILE_UPSERT,
            (
                profile.id,
                _uid(),
                profile.resume_id,
                profile.model_dump_json(),
                now,
                profile.updated_at or now,
            ),
        )
    _invalidate_profiles()


def save_profile(profile: Profile) -> None:
    """编辑后覆盖写：`updated_at` 由调用方刷新，payload 以调用方传入为唯一真值。"""
    insert_profile(profile)


def _profile_of(row: Mapping[str, Any]) -> Profile:
    return Profile.model_validate_json(row["payload"])


def _profile_cache_name(profile_id: str) -> str:
    return redis_cache.key("profile", _uid(), profile_id)


def _invalidate_profiles() -> None:
    redis_cache.cache_delete_prefix(redis_cache.key("profile", _uid()))


def get_profile(profile_id: str) -> Profile | None:
    name = _profile_cache_name(profile_id)
    cached = redis_cache.cache_get_json(name)
    if cached is not None:
        return Profile.model_validate(cached)
    with connection() as conn:
        row = conn.execute(
            "SELECT payload FROM profiles WHERE id = ? AND user_id = ?", (profile_id, _uid())
        ).fetchone()
    if row is None:
        return None
    profile = _profile_of(row)
    redis_cache.cache_set_json(
        name, profile.model_dump(mode="json"), get_settings().read_cache_ttl_s
    )
    return profile


def latest_profile() -> Profile | None:
    name = _profile_cache_name("latest")
    cached = redis_cache.cache_get_json(name)
    if cached is not None:
        return Profile.model_validate(cached)
    with connection() as conn:
        row = conn.execute(
            "SELECT payload FROM profiles WHERE user_id = ? ORDER BY updated_at DESC LIMIT 1",
            (_uid(),),
        ).fetchone()
    if row is None:
        return None
    profile = _profile_of(row)
    redis_cache.cache_set_json(
        name, profile.model_dump(mode="json"), get_settings().read_cache_ttl_s
    )
    return profile


def latest_profile_for_document(document_id: str) -> Profile | None:
    """某份简历最近一次生成的画像（r60 版本对比：同一份简历多次重算时取最新）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT payload FROM profiles WHERE user_id = ? AND document_id = ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (_uid(), document_id),
        ).fetchone()
    return None if row is None else _profile_of(row)


# --- profile_jobs（r30 异步画像任务）---------------------------------------


def insert_profile_job(
    job_id: str,
    document_id: str,
    file_name: str,
    chars: int,
    sections: int,
) -> bool:
    """受理一个画像生成后台任务（status=running），返回是否真的新建了任务行。

    受理发生在请求上下文里，`_uid()` 即当前用户；后台任务写状态时显式传
    `user_id`（见 `finish_profile_job` / `fail_profile_job`），不依赖 ContextVar
    在 `asyncio.create_task` 里的隐式传播。

    r42：`(user_id, document_id) WHERE status='running'` 是部分唯一索引，同一简历已有
    在途任务时插入会撞唯一约束 —— 捕获后返回 `False`，由路由层复用既有任务（幂等）。
    """
    try:
        with connection() as conn:
            conn.execute(
                "INSERT INTO profile_jobs "
                "(id, user_id, document_id, file_name, chars, sections, status, error, result, "
                " created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, '', '', ?, ?)",
                (job_id, _uid(), document_id, file_name, chars, sections, "running", _now(), _now()),
            )
        return True
    except db_errors.IntegrityError:
        return False


def find_running_profile_job(document_id: str) -> dict[str, Any] | None:
    """同一份简历当前在途的画像任务（幂等受理用）；没有则 `None`。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, user_id, document_id, file_name, chars, sections, status, error, "
            "result, created_at, updated_at FROM profile_jobs "
            "WHERE user_id = ? AND document_id = ? AND status = 'running' "
            "ORDER BY created_at DESC LIMIT 1",
            (_uid(), document_id),
        ).fetchone()
    return None if row is None else _job_dict(row)


def get_profile_job(job_id: str) -> dict[str, Any] | None:
    """按 id 读任务行（当前用户隔离），查不到 `None`。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, user_id, document_id, file_name, chars, sections, status, error, "
            "result, created_at, updated_at FROM profile_jobs WHERE id = ? AND user_id = ?",
            (job_id, _uid()),
        ).fetchone()
    return None if row is None else _job_dict(row)


def latest_profile_job() -> dict[str, Any] | None:
    """当前用户最近一次画像任务（任意状态）：前端「回到上传页自动接上进度」用。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, user_id, document_id, file_name, chars, sections, status, error, "
            "result, created_at, updated_at FROM profile_jobs "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
            (_uid(),),
        ).fetchone()
    return None if row is None else _job_dict(row)


def expire_stale_profile_jobs(stale_seconds: int) -> int:
    """把停滞的 running 任务行标记为 failed（惰性清扫），返回本次标记的行数。

    后台任务活在进程内存里：uvicorn 重启 / 进程被杀后，没有任何代码会把任务行
    推进到终态，行会永远停在 running —— 前端轮询与重接入都会无限等（r32）。
    读路径上先做一次廉价清扫：`updated_at` 超过 `stale_seconds` 仍 running 的行
    按失败落库（中文原因），轮询与重接入从此拿到确定的 failed 终态。
    """
    cutoff = (datetime.now(UTC) - timedelta(seconds=stale_seconds)).isoformat()
    with connection() as conn:
        cursor = conn.execute(
            "UPDATE profile_jobs SET status = 'failed', error = ?, updated_at = ? "
            "WHERE user_id = ? AND status = 'running' AND updated_at < ?",
            (
                "后台任务长时间没有进展（可能因服务重启而中断），请重新生成画像",
                _now(),
                _uid(),
                cutoff,
            ),
        )
        return cursor.rowcount


def finish_profile_job(job_id: str, result_json: str, *, user_id: str) -> None:
    """后台任务成功：写入 `ProfileWithMerge` JSON（含一次性 merge_summary）。"""
    with connection() as conn:
        conn.execute(
            "UPDATE profile_jobs SET status = 'completed', result = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?",
            (result_json, _now(), job_id, user_id),
        )


def fail_profile_job(job_id: str, error: str, *, user_id: str) -> None:
    """后台任务失败：落中文原因供轮询端展示；任务本身不重试（前端重试=重新受理）。"""
    with connection() as conn:
        conn.execute(
            "UPDATE profile_jobs SET status = 'failed', error = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?",
            (error, _now(), job_id, user_id),
        )


def _job_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "job_id": row["id"],
        "document_id": row["document_id"],
        "file_name": row["file_name"],
        "chars": row["chars"],
        "sections": row["sections"],
        "status": row["status"],
        "error": row["error"],
        "result": str(row["result"]) if row["result"] else "",
        "created_at": row["created_at"],
    }


# --- resume_jobs（r42 图片识别后台任务）--------------------------------------


def insert_resume_job(
    job_id: str,
    file_name: str,
    image_count: int,
    content_hash: str,
) -> bool:
    """受理一个图片识别后台任务（status=running），返回是否真的新建了任务行。

    幂等口径与 `insert_profile_job` 一致：`(user_id, content_hash) WHERE status='running'`
    是部分唯一索引，同一批图片已有在途任务时返回 `False`，由路由层复用既有任务。
    """
    try:
        with connection() as conn:
            conn.execute(
                "INSERT INTO resume_jobs "
                "(id, user_id, file_name, image_count, content_hash, status, error, result, "
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'running', '', '', ?, ?)",
                (job_id, _uid(), file_name, image_count, content_hash, _now(), _now()),
            )
        return True
    except db_errors.IntegrityError:
        return False


def find_running_resume_job(content_hash: str) -> dict[str, Any] | None:
    """同一批图片当前在途的识别任务（幂等受理用）；没有则 `None`。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, user_id, file_name, image_count, content_hash, status, error, result, "
            "created_at, updated_at FROM resume_jobs "
            "WHERE user_id = ? AND content_hash = ? AND status = 'running' "
            "ORDER BY created_at DESC LIMIT 1",
            (_uid(), content_hash),
        ).fetchone()
    return None if row is None else _resume_job_dict(row)


def get_resume_job(job_id: str) -> dict[str, Any] | None:
    """按 id 读图片识别任务行（当前用户隔离），查不到 `None`。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, user_id, file_name, image_count, content_hash, status, error, result, "
            "created_at, updated_at FROM resume_jobs WHERE id = ? AND user_id = ?",
            (job_id, _uid()),
        ).fetchone()
    return None if row is None else _resume_job_dict(row)


def latest_resume_job() -> dict[str, Any] | None:
    """当前用户最近一次图片识别任务（任意状态）：回上传页自动接上进度用。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, user_id, file_name, image_count, content_hash, status, error, result, "
            "created_at, updated_at FROM resume_jobs "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
            (_uid(),),
        ).fetchone()
    return None if row is None else _resume_job_dict(row)


def expire_stale_resume_jobs(stale_seconds: int) -> int:
    """把长期无进展（`updated_at` 超阈值）的 running 识别任务标记为 failed。

    任务每识别完一页写一次 `updated_at`（心跳），因此这里衡量的是「无进展」而不是
    「总耗时」；进程重启 / 被回收后无人推进的行同样会在读路径上被收敛，不留永远进行中。
    """
    cutoff = (datetime.now(UTC) - timedelta(seconds=stale_seconds)).isoformat()
    with connection() as conn:
        cursor = conn.execute(
            "UPDATE resume_jobs SET status = 'failed', error = ?, updated_at = ? "
            "WHERE user_id = ? AND status = 'running' AND updated_at < ?",
            (
                "图片识别长时间没有进展（可能因服务重启而中断），请重新上传图片",
                _now(),
                _uid(),
                cutoff,
            ),
        )
        return cursor.rowcount


def touch_resume_job(job_id: str, *, user_id: str) -> None:
    """一页识别完成后的心跳：推进 `updated_at`，让惰性清扫按「无进展」而非总耗时判死。"""
    with connection() as conn:
        conn.execute(
            "UPDATE resume_jobs SET updated_at = ? WHERE id = ? AND user_id = ? AND status = 'running'",
            (_now(), job_id, user_id),
        )


def finish_resume_job(job_id: str, result_json: str, *, user_id: str) -> None:
    """识别成功：写入 `ResumeMeta` JSON（正文已在此之前入库）。"""
    with connection() as conn:
        conn.execute(
            "UPDATE resume_jobs SET status = 'completed', result = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?",
            (result_json, _now(), job_id, user_id),
        )


def fail_resume_job(job_id: str, error: str, *, user_id: str) -> None:
    """识别失败：落中文原因供轮询端展示；不自动重试（前端重试=重新受理）。"""
    with connection() as conn:
        conn.execute(
            "UPDATE resume_jobs SET status = 'failed', error = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?",
            (error, _now(), job_id, user_id),
        )


def _resume_job_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "job_id": row["id"],
        "file_name": row["file_name"],
        "image_count": row["image_count"],
        "content_hash": row["content_hash"],
        "status": row["status"],
        "error": row["error"],
        "result": str(row["result"]) if row["result"] else "",
        "created_at": row["created_at"],
    }


# --- runs ----------------------------------------------------------------


def insert_run(run_id: str, kind: str, profile_id: str, payload: dict[str, Any]) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO runs (id, user_id, kind, profile_id, payload, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                _uid(),
                kind,
                profile_id,
                json.dumps(payload, ensure_ascii=False),
                RUN_RUNNING,
                _now(),
            ),
        )


def get_run(run_id: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT id, kind, profile_id, payload, status, created_at FROM runs "
            "WHERE id = ? AND user_id = ?",
            (run_id, _uid()),
        ).fetchone()
    return None if row is None else _run_dict(row)


def save_run(run_id: str, payload: dict[str, Any], status: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE runs SET payload = ?, status = ? WHERE id = ? AND user_id = ?",
            (json.dumps(payload, ensure_ascii=False), status, run_id, _uid()),
        )


def list_runs(kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """按创建时间倒序（报告与历史页都依赖这个顺序，调用方不得二次排序）。"""
    sql = "SELECT id, kind, profile_id, payload, status, created_at FROM runs WHERE user_id = ?"
    params: tuple[Any, ...]
    if kind is None:
        sql += " ORDER BY created_at DESC LIMIT ?"
        params = (_uid(), limit)
    else:
        sql += " AND kind = ? ORDER BY created_at DESC LIMIT ?"
        params = (_uid(), kind, limit)
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_run_dict(row) for row in rows]


def _history_kinds(kinds: str | Sequence[str] | None) -> list[str]:
    """归一历史页类型多选：闭集外丢弃；两种类型都选中等价于不筛选（返回空列表）。"""
    picked = [kinds] if isinstance(kinds, str) else list(kinds or [])
    allowed = [kind for kind in picked if kind in ("interview", "exam")]
    return [] if len(set(allowed)) >= 2 else allowed


def history_rows(
    kinds: str | Sequence[str] | None = None, limit: int = 10, offset: int = 0
) -> list[dict[str, Any]]:
    """历史页分页：已完成且 `kind ∈ {interview, exam}` 的 run，倒序（与报告页口径一致）。

    `kinds` 是多选类型（空 = 不筛选 / 全选）；单值字符串仍可用（旧调用方兼容）。
    """
    sql = (
        "SELECT id, kind, profile_id, payload, status, created_at FROM runs"
        " WHERE user_id = ? AND status = ? AND kind IN (?, ?)"
    )
    params: list[Any] = [_uid(), RUN_COMPLETED, "interview", "exam"]
    picked = _history_kinds(kinds)
    if picked:
        sql += " AND kind IN (" + ", ".join("?" for _ in picked) + ")"
        params.extend(picked)
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_run_dict(row) for row in rows]


def count_history_rows(kinds: str | Sequence[str] | None = None) -> int:
    """历史页总数：与 `history_rows` 同一过滤口径，供分页器算总页数。"""
    sql = (
        "SELECT count(*) AS n FROM runs"
        " WHERE user_id = ? AND status = ? AND kind IN (?, ?)"
    )
    params: list[Any] = [_uid(), RUN_COMPLETED, "interview", "exam"]
    picked = _history_kinds(kinds)
    if picked:
        sql += " AND kind IN (" + ", ".join("?" for _ in picked) + ")"
        params.extend(picked)
    with connection() as conn:
        row = conn.execute(sql, params).fetchone()
    return int(row["n"])


def activity_timestamps() -> list[tuple[str, str]]:
    """活跃日原始时间戳（不做时区换算）：测评完成 / 演武作答 / 学堂章节活跃。

    r138：`StreakBadge` 过去只读 `/api/history`（已完成面试/笔试），把「连续学习」
    算成了「连续测评」。这里按账号把三类原始时间一起取出，由 `services.activity`
    统一按调用方时区折算成日键。返回 `(原始值, 来源)`——学堂是毫秒 epoch 整数，
    其余是 ISO8601 串，故不在这里混成同一种类型。
    """
    uid = _uid()
    out: list[tuple[str, str]] = []
    with connection() as conn:
        for row in conn.execute(
            "SELECT created_at FROM runs "
            "WHERE user_id = ? AND status = ? AND kind IN (?, ?)",
            (uid, RUN_COMPLETED, "interview", "exam"),
        ):
            out.append((str(row["created_at"]), "assessment"))
        for row in conn.execute(
            "SELECT answered_at FROM question_attempts WHERE user_id = ? AND source = ?",
            (uid, "practice"),
        ):
            out.append((str(row["answered_at"]), "practice"))
        for row in conn.execute(
            "SELECT updated_at FROM learn_chapters WHERE user_id = ? AND updated_at > 0",
            (uid,),
        ):
            out.append((str(row["updated_at"]), "tutorial"))
    return out


def list_runs_for_document(document_id: str, limit: int = 100) -> list[dict[str, Any]]:
    """某份简历关联的**已完成** run（经 `profiles.document_id` 关联，倒序）。

    r60 版本对比要拿「这个简历版本下的测评成绩」：`runs` 只带 `profile_id`，
    而一份简历可能重算过多次画像，故按 `document_id` 聚合（`r.status` 过滤掉在途卷子）。
    """
    with connection() as conn:
        rows = conn.execute(
            "SELECT r.id, r.kind, r.profile_id, r.payload, r.status, r.created_at "
            "FROM runs r JOIN profiles p ON p.id = r.profile_id "
            "WHERE r.user_id = ? AND p.document_id = ? AND r.status = ? "
            "ORDER BY r.created_at DESC LIMIT ?",
            (_uid(), document_id, RUN_COMPLETED, limit),
        ).fetchall()
    return [_run_dict(row) for row in rows]


# --- reports -------------------------------------------------------------


def insert_report(report: Report) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO reports (id, user_id, payload, created_at) VALUES (?, ?, ?, ?)",
            (report.id, _uid(), report.model_dump_json(), report.generated_at or _now()),
        )
    _invalidate_reports()


def _report_of(row: Mapping[str, Any]) -> Report:
    return Report.model_validate_json(row["payload"])


def _report_cache_name(report_id: str) -> str:
    return redis_cache.key("report", _uid(), report_id)


def _invalidate_reports() -> None:
    """写报告后按前缀失效整片缓存。

    用前缀而不是「删刚写的那个 id」：`latest` 是与 id 无关的另一个 key，新报告进来必须
    让它一起失效，否则首页会继续显示上一份（这是最容易漏的一处）。
    前缀带 `_uid()`，不同账号的缓存互不影响。
    """
    redis_cache.cache_delete_prefix(redis_cache.key("report", _uid()))


def get_report(report_id: str) -> Report | None:
    name = _report_cache_name(report_id)
    cached = redis_cache.cache_get_json(name)
    if cached is not None:
        return Report.model_validate(cached)
    with connection() as conn:
        row = conn.execute(
            "SELECT payload FROM reports WHERE id = ? AND user_id = ?", (report_id, _uid())
        ).fetchone()
    if row is None:
        return None  # 不缓存「不存在」：报告可能紧接着就被创建
    report = _report_of(row)
    redis_cache.cache_set_json(
        name, report.model_dump(mode="json"), get_settings().read_cache_ttl_s
    )
    return report


def latest_report() -> Report | None:
    name = _report_cache_name("latest")
    cached = redis_cache.cache_get_json(name)
    if cached is not None:
        return Report.model_validate(cached)
    with connection() as conn:
        row = conn.execute(
            "SELECT payload FROM reports WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
            (_uid(),),
        ).fetchone()
    if row is None:
        return None
    report = _report_of(row)
    redis_cache.cache_set_json(
        name, report.model_dump(mode="json"), get_settings().read_cache_ttl_s
    )
    return report


def list_reports(limit: int = 2) -> list[Report]:
    """最近 N 份报告（新→旧）。r83 的 `compare_reports` 工具靠它做跨报告对比。

    `brief` 仍只读 `latest_report()`：对比是「用户主动要看」的能力，不该抬高每轮问答的取料成本。
    """
    rows = limit if limit > 0 else 0
    with connection() as conn:
        cursor = conn.execute(
            "SELECT payload FROM reports WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (_uid(), rows),
        )
        fetched = cursor.fetchall()
    return [_report_of(row) for row in fetched]


# --- timeline ------------------------------------------------------------

_TIMELINE_INSERT = (
    "INSERT INTO timeline_events (id, user_id, type, ref_id, occurred_at, payload, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(type, ref_id) DO NOTHING"
)


def insert_timeline_event(event: TimelineEvent) -> bool:
    """幂等写入时间线事件：插入成功 `True`，同 `(type, ref_id)` 已存在 `False`。

    幂等的最终真值是 `db.py` 的 `UNIQUE(type, ref_id)` 索引，`ON CONFLICT DO NOTHING`
    只负责「撞了也不抛」——写入钩子因此不会因为重复调用把业务流打断（AC-3）。
    """
    with connection() as conn:
        cursor = conn.execute(
            _TIMELINE_INSERT,
            (
                event.id,
                _uid(),
                event.type,
                event.ref_id,
                event.occurred_at,
                event.model_dump_json(),
                _now(),
            ),
        )
        return cursor.rowcount > 0


def _timeline_of(row: Mapping[str, Any]) -> TimelineEvent:
    return TimelineEvent.model_validate_json(row["payload"])


def get_timeline_event(event_type: str, ref_id: str) -> TimelineEvent | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT payload FROM timeline_events WHERE type = ? AND ref_id = ? AND user_id = ?",
            (event_type, ref_id, _uid()),
        ).fetchone()
    return None if row is None else _timeline_of(row)


def list_timeline_events(limit: int = 20, event_type: str | None = None) -> list[TimelineEvent]:
    """时间线**唯一排序点**（`occurred_at DESC, created_at DESC`）：服务层与前端不得二次排序。"""
    sql = "SELECT payload FROM timeline_events WHERE user_id = ?"
    params: tuple[Any, ...]
    if event_type is None:
        sql += " ORDER BY occurred_at DESC, created_at DESC LIMIT ?"
        params = (_uid(), limit)
    else:
        sql += " AND type = ? ORDER BY occurred_at DESC, created_at DESC LIMIT ?"
        params = (_uid(), event_type, limit)
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_timeline_of(row) for row in rows]


def previous_timeline_event(
    event_type: str, before: str, exclude_id: str = ""
) -> TimelineEvent | None:
    """同类型里严格早于 `before` 的上一条事件（`exclude_id` 排除本次事件，重试时不自比较）。

    严格 `<` 而非 `<=`：同一时刻的事件不构成「上一次」，避免自身/并列事件被当成对比基准。
    """
    with connection() as conn:
        row = conn.execute(
            "SELECT payload FROM timeline_events "
            "WHERE user_id = ? AND type = ? AND occurred_at < ? AND id != ? "
            "ORDER BY occurred_at DESC, created_at DESC LIMIT 1",
            (_uid(), event_type, before, exclude_id),
        ).fetchone()
    return None if row is None else _timeline_of(row)


# --- questions / attempts（r6 题库与作答事件） -------------------------------


def _json_text(value: Any) -> str:
    """JSON 列的唯一编码口径：list → JSON 文本；已是字符串时原样存（调用方自带序列化）。"""
    if isinstance(value, str):
        return value
    return json.dumps(value if value is not None else [], ensure_ascii=False)


def _json_list(value: Any) -> list[Any]:
    """JSON 列的唯一解码口径：坏值 / 非列表一律退化为 `[]`（查不到不抛异常）。"""
    if isinstance(value, list):
        return value
    if not isinstance(value, str):
        return []
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return []
    return decoded if isinstance(decoded, list) else []


_QUESTION_INSERT = (
    "INSERT INTO questions (id, direction, sub_direction, kind, difficulty, essentiality, prompt, "
    "options, answer, source, language, explanation, runtime, code_template, code_cases, "
    "created_at, updated_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(id) DO NOTHING"
)

_QUESTION_SELECT = (
    "SELECT id, direction, sub_direction, kind, difficulty, essentiality, prompt, options, answer, source, "
    "language, explanation, runtime, code_template, code_cases "
    "FROM questions"
)

#: 存量行「只补空列」的定向 UPDATE（AC-16 / TECHNICAL §2.3）：
#: - `SET` 侧两个 `CASE WHEN col = '' AND ? <> ''` 保证**非空值永不被改写**；
#: - `WHERE` 侧同样要求「该列为空**且**种子给了非空值」，否则 SQLite 会按「匹配到的行」
#:   计 rowcount —— 语言 `''`（通用/算法题）是合法值，缺了这层守卫第二次运行仍会返回 >0，
#:   「幂等（第二次 0 变更）」就不成立。
_QUESTION_FILL = (
    "UPDATE questions SET "
    # r98：每个占位符都标 `::text`。PG 的参数类型由上下文推断，而 `$n <> ''`、`$n IS NOT NULL`
    # 这类写法**给不出类型信息**（SQLite 是动态类型，从不要求），会报
    # `IndeterminateDatatype: could not determine data type of parameter $5`。
    "language = CASE WHEN language = '' AND ?::text <> '' THEN ?::text ELSE language END, "
    "explanation = CASE WHEN explanation = '' AND ?::text <> '' THEN ?::text ELSE explanation END, "
    "sub_direction = CASE WHEN sub_direction IS NULL AND ?::text IS NOT NULL "
    "THEN ?::text ELSE sub_direction END, "
    "updated_at = ?::text "
    "WHERE id = ? "
    "AND ((language = '' AND ?::text <> '') OR (explanation = '' AND ?::text <> '') "
    "OR (sub_direction IS NULL AND ?::text IS NOT NULL))"
)


def _question_insert_row(question: dict[str, Any], now: str) -> tuple[Any, ...]:
    """一条 `questions` 行 → `_QUESTION_INSERT` 的参数元组（单条与批量共用同一形状）。"""
    return (
        question["id"],
        question["direction"],
        question.get("sub_direction"),
        question["kind"],
        question["difficulty"],
        question["essentiality"],
        question["prompt"],
        _json_text(question.get("options")),
        _json_text(question.get("answer")),
        question.get("source") or "seed",
        str(question.get("language") or ""),
        str(question.get("explanation") or ""),
        str(question.get("runtime") or "python"),
        str(question.get("code_template") or ""),
        _json_text(question.get("code_cases")),
        now,
        now,
    )


def insert_question(question: dict[str, Any]) -> bool:
    """幂等导入单题：新增 `True`，同 `id` 已存在 `False`（**绝不覆盖**既有行，AC-1）。

    幂等的最终真值是 `questions.id` 主键 + `ON CONFLICT(id) DO NOTHING`：重复导入既不新增
    也不改写，标签回填只在首次导入那一刻生效。r11 起 `language` / `explanation` 随行写入，
    缺省空串（`language=''` 表示通用/算法题，是闭集里的合法成员而非"未填"）。
    """
    now = _now()
    with connection() as conn:
        cursor = conn.execute(_QUESTION_INSERT, _question_insert_row(question, now))
        return cursor.rowcount > 0


def insert_questions(questions: Sequence[dict[str, Any]]) -> int:
    """批量幂等导入（r43）：一个连接、一个事务，`executemany` 写完全部行，返回新增行数。

    与逐条 `insert_question()` **同 SQL、同语义**（`ON CONFLICT(id) DO NOTHING`，只增不覆盖）：
    冲突行不产生变更，因此 `ROW_COUNT` 就是新增数，重复导入恒 `0`（AC-1 不回退）。
    动机是启动耗时：1088 条逐条写入要 1088 次开连接 / 提事务（实测 11.26s），批量后是亚秒级。

    r98：SQLite 的 `conn.total_changes` 在 psycopg 没有对应物，改用 `executemany` 返回的
    `rowcount`（PG 的 `ROW_COUNT` 只在 `ON CONFLICT DO NOTHING` 真插入时才计数，语义等价）。
    """
    if not questions:
        return 0
    now = _now()
    rows = [_question_insert_row(question, now) for question in questions]
    with connection() as conn:
        cursor = conn.executemany(_QUESTION_INSERT, rows)
        return max(cursor.rowcount, 0)


def _question_of(row: Mapping[str, Any]) -> dict[str, Any]:
    """questions 行 → 组卷字典（`options` / `answer` 就地解码，服务层不再碰 JSON 文本）。"""
    return {
        "id": row["id"],
        "direction": row["direction"],
        "sub_direction": row["sub_direction"],
        "kind": row["kind"],
        "difficulty": row["difficulty"],
        "essentiality": row["essentiality"],
        "prompt": row["prompt"],
        "options": _json_list(row["options"]),
        "answer": _json_list(row["answer"]),
        "source": row["source"],
        "language": str(row["language"] or ""),
        "explanation": str(row["explanation"] or ""),
        "runtime": str(row["runtime"] or "python"),
        "code_template": str(row["code_template"] or ""),
        "code_cases": _json_list(row["code_cases"]),
    }


def fill_empty_question_columns(rows: list[dict[str, Any]]) -> int:
    """把种子的 `language` / `explanation` / `sub_direction` 补到**空单元格**上，返回实际补齐的行数。

    `ON CONFLICT DO NOTHING` 只保证「不新增、不覆盖」，不补列 —— 存量行若不补，
    筛选与解析会全空。这里题面 / 选项 / 答案 / 难度 / 必备度一律不碰（r6 AC-1 不回退）；
    种子给空串的字段跳过（`language=''` 是通用题的合法取值，`sub_direction=None` 是通用兜底）。
    幂等真值：补齐后该列不再为空，第二次调用返回 0。
    """
    if not rows:
        return 0
    now = _now()
    filled = 0
    with connection() as conn:
        for row in rows:
            question_id = row.get("id")
            language = str(row.get("language") or "")
            explanation = str(row.get("explanation") or "")
            sub_direction = row.get("sub_direction")
            if not question_id or not (language or explanation or sub_direction):
                continue
            cursor = conn.execute(
                _QUESTION_FILL,
                (
                    language, language,
                    explanation, explanation,
                    sub_direction, sub_direction,
                    now, question_id,
                    language, explanation, sub_direction,
                ),
            )
            filled += max(cursor.rowcount, 0)
    return filled


_QUESTION_REFRESH = (
    "UPDATE questions SET direction = ?, sub_direction = ?, kind = ?, difficulty = ?, essentiality = ?, "
    "prompt = ?, options = ?, answer = ?, source = ?, language = ?, explanation = ?, "
    "runtime = ?, code_template = ?, code_cases = ?, updated_at = ? "
    "WHERE id = ?"
)


def _normalized_question(question: dict[str, Any]) -> dict[str, Any]:
    """种子行 / 库行 → 可逐字段比对的扁平字典（JSON 列统一按序列化文本比，避免 list/dict 顺序噪声）。"""
    return {
        "direction": str(question.get("direction") or ""),
        "sub_direction": question.get("sub_direction"),
        "kind": str(question.get("kind") or ""),
        "difficulty": str(question.get("difficulty") or ""),
        "essentiality": str(question.get("essentiality") or ""),
        "prompt": str(question.get("prompt") or ""),
        "options": _json_text(question.get("options")),
        "answer": _json_text(question.get("answer")),
        "source": str(question.get("source") or "seed"),
        "language": str(question.get("language") or ""),
        "explanation": str(question.get("explanation") or ""),
        "runtime": str(question.get("runtime") or "python"),
        "code_template": str(question.get("code_template") or ""),
        "code_cases": _json_text(question.get("code_cases")),
    }


def refresh_questions(rows: list[dict[str, Any]]) -> int:
    """把种子行**覆写**到已存在的同 id 行，返回真正发生改写的行数（r14 · P3-1）。

    与 `insert_question()` 的分工：导入只增不覆盖（AC-1），这里只覆盖**已存在**的行、绝不新增，
    由 `question_bank.ensure_seeded()` 在启动时调用 —— 让已部署的 `app.core.db` 也能刷到当前种子
    （选项顺序 / 判断题极性 / 答案）。幂等真值：库内已与种子逐字段一致时返回 `0` 且不写 `updated_at`。
    历史 `question_attempts` 只存 `correct`（不存作答 key），覆写题目行不会让历史判分错位。
    """
    if not rows:
        return 0
    changed = 0
    now = _now()
    with connection() as conn:
        existing = {str(row["id"]): _question_of(row) for row in conn.execute(_QUESTION_SELECT).fetchall()}
        for question in rows:
            question_id = str(question.get("id") or "").strip()
            current = existing.get(question_id)
            if current is None:
                continue
            expected = _normalized_question(question)
            if _normalized_question(current) == expected:
                continue
            conn.execute(
                _QUESTION_REFRESH,
                (
                    expected["direction"],
                    expected["sub_direction"],
                    expected["kind"],
                    expected["difficulty"],
                    expected["essentiality"],
                    expected["prompt"],
                    expected["options"],
                    expected["answer"],
                    expected["source"],
                    expected["language"],
                    expected["explanation"],
                    expected["runtime"],
                    expected["code_template"],
                    expected["code_cases"],
                    now,
                    question_id,
                ),
            )
            changed += 1
    return changed


def refresh_question(question: dict[str, Any]) -> bool:
    """单题版的 `refresh_questions()`：返回是否发生改写（不新增、无差异不写）。"""
    return refresh_questions([question]) > 0


def list_questions() -> list[dict[str, Any]]:
    """全表按 `id` 升序（排序口径单一来源，服务层不得二次排序）。"""
    with connection() as conn:
        rows = conn.execute(_QUESTION_SELECT + " ORDER BY id").fetchall()
    return [_question_of(row) for row in rows]


def get_question(question_id: str) -> dict[str, Any] | None:
    """单题读取（r82 太傅明细）：主键命中即返回，不存在返回 `None`。

    与 `list_questions()` 共用 `_QUESTION_SELECT` / `_question_of()`，
    不改排序口径、不做二次统计 —— 明细层要的只是「这一题原本长什么样」。
    """
    key = str(question_id or "").strip()
    if not key:
        return None
    with connection() as conn:
        row = conn.execute(_QUESTION_SELECT + " WHERE id = ?", (key,)).fetchone()
    return None if row is None else _question_of(row)


def count_questions() -> int:
    """表内行数：幂等断言与「空库自动种子」判定的唯一读取口径。"""
    with connection() as conn:
        row = conn.execute("SELECT COUNT(*) AS total FROM questions").fetchone()
    return 0 if row is None else int(row["total"])


#: r12 整源剔除的唯一删除口径（占位符按来源个数拼，SQL 骨架仍是常量）：
#: 按 `source` 删而不是按 id 前缀 / 逐条 id —— 存量 260 行是 `'seed'`，永远不会被误伤；
#: 没跑过 `question_merge --write` 的库删 0 行，天然幂等。
_QUESTION_DELETE_BY_SOURCE = "DELETE FROM questions WHERE source IN ({placeholders})"


class DatabaseNotInitialized(RuntimeError):
    """库文件不存在 / 为 0 字节（尚未 `init_db()`）：离线运维命令无从执行，由调用方翻中文提示。"""


def _require_questions_table() -> None:
    """库还没建好时抛 `DatabaseNotInitialized`，而不是让离线工具对着空库跑出 0 行。

    r98：判据从「SQLite 文件存在且非 0 字节」换成「`questions` 表存在」——PG 的连通性
    由连接失败体现，这里要区分的是「连得上但没建表」（忘了 `init_db()` 的新库）。
    `to_regclass` 对不存在的对象返回 NULL，且不会因为表名不存在而报错。
    """
    with connection() as conn:
        found = conn.execute("SELECT to_regclass('public.questions') AS name").fetchone()
    if not found or found["name"] is None:
        raise DatabaseNotInitialized("questions 表不存在（数据库尚未初始化）")


def delete_questions_by_source(sources: Sequence[str]) -> int:
    """按来源批量删除题库行，返回实际删除条数（幂等：再跑一次删 0 行）。

    `source` 的写入点只有离线工具 `question_merge`（存量行不写，读侧缺省 `'seed'`），
    读取点只有 `question_bank._row_of()`；离线工具不自己写 SQL 是因为
    `tests/test_engineering_gates.py::test_sql_only_through_repository` 把本文件定为唯一出口。
    空输入直接返回 0（不打扰库、也不生成非法占位符）；库还没建好时抛
    `DatabaseNotInitialized`，而不是让 `sqlite3.connect()` 顺手留下一个 0 字节文件。
    """
    unique = list(dict.fromkeys(str(source) for source in sources if str(source)))
    if not unique:
        return 0
    _require_questions_table()
    placeholders = ", ".join("?" for _ in unique)
    with connection() as conn:
        cursor = conn.execute(_QUESTION_DELETE_BY_SOURCE.format(placeholders=placeholders), unique)
    return max(cursor.rowcount, 0)


_ATTEMPT_INSERT = (
    "INSERT INTO question_attempts (id, user_id, question_id, run_id, correct, answered_at, "
    "created_at, source) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(question_id, run_id) DO NOTHING"
)


def insert_attempts(rows: list[dict[str, Any]]) -> int:
    """单事务批量写作答事件，返回**实际新增**条数。

    幂等真值同样是 `db.py` 的 `UNIQUE(question_id, run_id)`：同卷同题重复提交不会写出
    第二条、也不抛异常；空列表直接返回 0（不打扰库）。
    r11 起每行可带 `source`（'exam' | 'practice'），缺省 `'exam'` —— 读侧一律以列为准。
    """
    if not rows:
        return 0
    with connection() as conn:
        written = 0
        for row in rows:
            cursor = conn.execute(
                _ATTEMPT_INSERT,
                (
                    row["id"],
                    _uid(),
                    row["question_id"],
                    row["run_id"],
                    int(row.get("correct") or 0),
                    row["answered_at"],
                    row.get("created_at") or row["answered_at"],
                    str(row.get("source") or "exam"),
                ),
            )
            written += max(cursor.rowcount, 0)
    return written


def list_attempts() -> list[dict[str, Any]]:
    """全表作答事件，按 `answered_at` 升序（窗口聚合在服务层；同刻用 `created_at`、`id` 定序）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, question_id, run_id, correct, answered_at, created_at, source "
            "FROM question_attempts WHERE user_id = ? "
            "ORDER BY answered_at ASC, created_at ASC, id ASC",
            (_uid(),),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "question_id": row["question_id"],
            "run_id": row["run_id"],
            "correct": int(row["correct"]),
            "answered_at": row["answered_at"],
            "created_at": row["created_at"],
            "source": str(row["source"] or "exam"),
        }
        for row in rows
    ]


_CODE_SUBMISSION_INSERT = (
    "INSERT INTO code_submissions (id, user_id, question_id, run_id, source, runtime, code, "
    "passed, total, correct, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def insert_code_submission(row: dict[str, Any]) -> None:
    """追加一条代码提交（练习 / 笔试正式判分时调用；示例运行不写）。"""
    with connection() as conn:
        conn.execute(
            _CODE_SUBMISSION_INSERT,
            (
                row["id"],
                _uid(),
                row["question_id"],
                row["run_id"],
                str(row.get("source") or "practice"),
                str(row.get("runtime") or "python"),
                str(row.get("code") or ""),
                int(row.get("passed") or 0),
                int(row.get("total") or 0),
                1 if row.get("correct") else 0,
                row.get("created_at") or _now(),
            ),
        )


def insert_code_submissions(rows: list[dict[str, Any]]) -> int:
    """单事务批量写入代码提交（笔试一题一次提交可能多道代码题），返回写入条数。"""
    if not rows:
        return 0
    with connection() as conn:
        for row in rows:
            conn.execute(
                _CODE_SUBMISSION_INSERT,
                (
                    row["id"],
                    _uid(),
                    row["question_id"],
                    row["run_id"],
                    str(row.get("source") or "practice"),
                    str(row.get("runtime") or "python"),
                    str(row.get("code") or ""),
                    int(row.get("passed") or 0),
                    int(row.get("total") or 0),
                    1 if row.get("correct") else 0,
                    row.get("created_at") or _now(),
                ),
            )
    return len(rows)


def list_code_submissions(
    limit: int = 20, page: int = 1, question_id: str = ""
) -> dict[str, Any]:
    """当前账号的代码提交历史（按 `created_at` 倒序，同刻按 id 倒序）。

    返回 `{items, total}`：`total` 是全量条数（不受分页裁剪）；题面信息左连 `questions`，
    题目被下线时字段退化为空串，不影响历史代码的展示。
    """
    size = max(1, min(int(limit), 50))
    offset = (max(1, int(page)) - 1) * size
    filters = ["s.user_id = ?"]
    params: list[Any] = [_uid()]
    target = str(question_id or "").strip()
    if target:
        filters.append("s.question_id = ?")
        params.append(target)
    where = " AND ".join(filters)
    with connection() as conn:
        total_row = conn.execute(
            f"SELECT count(*) AS n FROM code_submissions s WHERE {where}", params
        ).fetchone()
        rows = conn.execute(
            "SELECT s.id, s.question_id, s.run_id, s.source, s.runtime, s.code, s.passed, "
            "s.total, s.correct, s.created_at, q.prompt AS prompt, q.direction AS direction, "
            "q.difficulty AS difficulty, q.kind AS kind "
            "FROM code_submissions s LEFT JOIN questions q ON q.id = s.question_id "
            f"WHERE {where} ORDER BY s.created_at DESC, s.id DESC LIMIT ? OFFSET ?",
            [*params, size, offset],
        ).fetchall()
    items = [
        {
            "id": row["id"],
            "question_id": row["question_id"],
            "run_id": row["run_id"],
            "source": str(row["source"] or "practice"),
            "runtime": str(row["runtime"] or "python"),
            "code": str(row["code"] or ""),
            "passed": int(row["passed"] or 0),
            "total": int(row["total"] or 0),
            "correct": bool(row["correct"]),
            "created_at": str(row["created_at"] or ""),
            "prompt": str(row["prompt"] or ""),
            "direction": str(row["direction"] or ""),
            "difficulty": str(row["difficulty"] or ""),
            "kind": str(row["kind"] or "code"),
        }
        for row in rows
    ]
    return {"items": items, "total": 0 if total_row is None else int(total_row["n"])}


def count_practiced_questions() -> int:
    """有**任何**作答事件的题数（`COUNT(DISTINCT question_id)`，练习 + 笔试都算）。

    `PracticeStats.practiced` 的唯一读取口径（TECHNICAL §5.4 / AC-18 的 m 值）：
    去重按题而非按事件，「同题重练」不会虚增；空库返回 0。
    """
    with connection() as conn:
        row = conn.execute(
            "SELECT COUNT(DISTINCT question_id) AS total FROM question_attempts WHERE user_id = ?",
            (_uid(),),
        ).fetchone()
    return 0 if row is None else int(row["total"])


def list_recent_exam_question_ids(limit: int) -> list[set[str]]:
    """近 `limit` 卷笔试题 id，返回 **newest-first 的 set 列表**（近卷去重的唯一读取口径）。

    只读 `runs.payload.questions[]`，不回查 `questions` 表：去重要对**历史出题事实**生效，
    题库事后改标签不得改写已出过的卷子。`limit <= 0` 返回空列表。
    """
    if limit <= 0:
        return []
    with connection() as conn:
        rows = conn.execute(
            "SELECT payload FROM runs WHERE user_id = ? AND kind = 'exam' "
            "ORDER BY created_at DESC LIMIT ?",
            (_uid(), limit),
        ).fetchall()
    papers: list[set[str]] = []
    for row in rows:
        questions = _row_payload(row).get("questions") or []
        papers.append(
            {
                str(item.get("id"))
                for item in questions
                if isinstance(item, dict) and item.get("id")
            }
        )
    return papers


# --- users / sessions / ai_usage（r23 认证与多用户） --------------------------

_USER_SELECT = (
    "SELECT id, email, password_hash, display_name, role, key_mode, ai_base_url, ai_model, "
    "ai_api_key_enc, ai_json_mode, ai_updated_at, disabled, created_at FROM users"
)


def _user_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "email": row["email"],
        "password_hash": row["password_hash"],
        "display_name": row["display_name"],
        "role": row["role"],
        "key_mode": row["key_mode"],
        "ai_base_url": row["ai_base_url"],
        "ai_model": row["ai_model"],
        "ai_api_key_enc": row["ai_api_key_enc"],
        "ai_json_mode": row["ai_json_mode"],
        "ai_updated_at": row["ai_updated_at"],
        "disabled": bool(row["disabled"]),
        "created_at": row["created_at"],
    }


def create_user(
    *,
    user_id: str,
    email: str,
    password_hash: str,
    display_name: str,
    role: str = "member",
    key_mode: str = "own",
) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO users "
            "(id, email, password_hash, display_name, role, key_mode, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, email, password_hash, display_name, role, key_mode, _now()),
        )


def ensure_user(
    *,
    user_id: str,
    email: str,
    password_hash: str,
    display_name: str,
    role: str = "member",
    key_mode: str = "own",
) -> None:
    """统一身份首次登录时就地补本地档案：同 id 已存在则不动（幂等）。

    与 `create_user()` 的差别只有冲突策略：NexusFlow 已签发的用户可能还没跑过
    用户迁移，首请求补一行即可让 AI 设置 / 本地业务归属正常落库。
    """
    with connection() as conn:
        conn.execute(
            "INSERT INTO users "
            "(id, email, password_hash, display_name, role, key_mode, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO NOTHING",
            (user_id, email, password_hash, display_name, role, key_mode, _now()),
        )


def get_user_by_email(email: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(_USER_SELECT + " WHERE email = ?", (email,)).fetchone()
    return None if row is None else _user_dict(row)


def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(_USER_SELECT + " WHERE id = ?", (user_id,)).fetchone()
    return None if row is None else _user_dict(row)


def list_users() -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(_USER_SELECT + " ORDER BY created_at ASC").fetchall()
    return [_user_dict(row) for row in rows]


def update_user_password(user_id: str, password_hash: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id)
        )


def update_user_ai(
    user_id: str,
    *,
    base_url: str,
    model: str,
    api_key_enc: str,
    json_mode: str,
    updated_at: str,
) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE users SET ai_base_url = ?, ai_model = ?, ai_api_key_enc = ?, "
            "ai_json_mode = ?, ai_updated_at = ? WHERE id = ?",
            (base_url, model, api_key_enc, json_mode, updated_at, user_id),
        )


def update_user_key_mode(user_id: str, key_mode: str) -> None:
    with connection() as conn:
        conn.execute("UPDATE users SET key_mode = ? WHERE id = ?", (key_mode, user_id))


def clear_user_ai_key(user_id: str) -> None:
    """清除自带 Key：保留 Base URL / 模型便于重新填写，能力随之降为 `none`。"""
    with connection() as conn:
        conn.execute(
            "UPDATE users SET ai_api_key_enc = '', ai_updated_at = '' WHERE id = ?",
            (user_id,),
        )


def set_user_disabled(user_id: str, disabled: bool) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE users SET disabled = ? WHERE id = ?", (1 if disabled else 0, user_id)
        )
    if disabled:
        # 停用必须撤销会话而非只靠 disabled 标志挡住请求：否则重新启用后，
        # 数据库行和 Redis 里的旧会话会重新获得访问权限。
        delete_user_sessions(user_id)


def delete_expired_sessions(*, conn: Connection | None = None) -> int:
    """清理过期会话；有事务连接时复用，避免嵌套连接破坏离线日志顺序。"""
    if conn is None:
        with connection() as owned:
            return delete_expired_sessions(conn=owned)
    cursor = conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (_now(),))
    return max(cursor.rowcount, 0)


def create_session(*, token_hash: str, user_id: str, expires_at: str) -> None:
    with connection() as conn:
        delete_expired_sessions(conn=conn)
        prune_ai_call_logs(conn=conn)  # r53：与会话清理同一收口点，避免日志表无限增长
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (token_hash, user_id, _now(), expires_at),
        )


def _session_cache_name(token_hash: str) -> str:
    return redis_cache.key("sess", token_hash)


def _drop_session_cache(token_hashes: Sequence[str]) -> None:
    """删会话缓存：登出 / 改密 / 停用后必须立刻失效，不能等 TTL 自然过期。"""
    redis_cache.cache_delete(*(_session_cache_name(value) for value in token_hashes))


def get_session(token_hash: str) -> dict[str, Any] | None:
    """按 token 摘要取会话；命中 Redis 缓存则不打库。

    **过期判定仍由调用方做**（`deps.current_user` 比对 `expires_at`）：缓存里的记录与库里
    逐字同构，所以缓存只影响「查不查库」，不影响「算不算过期」。TTL 取 60s 量级——它的
    作用是扛住「一次页面加载几十个并发请求」，不是替代数据库。
    """
    cache_name = _session_cache_name(token_hash)
    cached = redis_cache.cache_get_json(cache_name)
    if isinstance(cached, dict):
        return cached
    with connection() as conn:
        row = conn.execute(
            "SELECT token_hash, user_id, created_at, expires_at FROM sessions WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
    if row is None:
        return None
    session = {
        "token_hash": row["token_hash"],
        "user_id": row["user_id"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
    }
    redis_cache.cache_set_json(cache_name, session, get_settings().session_cache_ttl_s)
    return session


def delete_session(token_hash: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
    _drop_session_cache((token_hash,))


def delete_user_sessions(user_id: str) -> None:
    with connection() as conn:
        rows = conn.execute(
            "SELECT token_hash FROM sessions WHERE user_id = ?", (user_id,)
        ).fetchall()
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    _drop_session_cache([str(row["token_hash"]) for row in rows])


def delete_other_sessions(user_id: str, keep_token_hash: str) -> None:
    """自助改密后只保留当前这台设备的会话，其他设备的会话立即失效。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT token_hash FROM sessions WHERE user_id = ? AND token_hash <> ?",
            (user_id, keep_token_hash),
        ).fetchall()
        conn.execute(
            "DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?",
            (user_id, keep_token_hash),
        )
    _drop_session_cache([str(row["token_hash"]) for row in rows])


def count_ai_usage(user_id: str, day: str) -> int:
    with connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS total FROM ai_usage WHERE user_id = ? AND day = ?",
            (user_id, day),
        ).fetchone()
    return 0 if row is None else int(row["total"])


def record_ai_usage(user_id: str, day: str) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO ai_usage (id, user_id, day, created_at) VALUES (?, ?, ?, ?)",
            (uuid.uuid4().hex, user_id, day, _now()),
        )


def consume_ai_usage_quota(user_id: str, day: str, limit: int) -> bool:
    """原子地检查并消费一次内置 Key 配额，返回是否消费成功。

    旧实现是「`count_ai_usage` 读 → 判断 → `record_ai_usage` 写」两次独立事务，
    中间会释放 `_WRITER_LOCK`，并发请求可能同时读到 `used < limit` 后各自写入，
    从而突破每日上限。本函数把三步放进**同一个** `connection()` 事务：整个
    check+insert 期间持有进程级写锁，读到的计数对本次写入有效。

    `limit <= 0` 表示不限量，直接记录返回 True。返回 False 表示已达上限，
    由调用方（user_ai）转成 429 中文提示——数据层不掺业务错误与文案。

    口径边界：项目为单 worker 单进程部署，`_WRITER_LOCK` 是进程级锁，对本进程内
    并发有效；若未来多进程共用同一库，需改用数据库层原子计数（本函数签名不变）。
    """
    with connection() as conn:
        if limit > 0:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM ai_usage WHERE user_id = ? AND day = ?",
                (user_id, day),
            ).fetchone()
            used = 0 if row is None else int(row["total"])
            if used >= limit:
                return False
        conn.execute(
            "INSERT INTO ai_usage (id, user_id, day, created_at) VALUES (?, ?, ?, ?)",
            (uuid.uuid4().hex, user_id, day, _now()),
        )
    return True


# --- 存量数据归属迁移（r23 收口） -------------------------------------------

_USER_DATA_TABLES = (
    "documents",
    "profiles",
    "runs",
    "reports",
    "timeline_events",
    "question_attempts",
)


def adopt_default_data(user_id: str) -> dict[str, int]:
    """把 r23 之前的单用户数据（`user_id='default'`）整体改挂到指定账号。

    返回各表迁移行数；目标 id 不得为空或 `default`。业务 id 全局唯一，
    整行改 `user_id` 不会产生主键冲突。
    """
    migrated: dict[str, int] = {}
    with connection() as conn:
        for table in _USER_DATA_TABLES:
            cursor = conn.execute(
                f"UPDATE {table} SET user_id = ? WHERE user_id = ?",
                (user_id, DEFAULT_USER_ID),
            )
            migrated[table] = max(cursor.rowcount, 0)
    return migrated


# --- epic/blend 数据收口：本地 id → NexusFlow 统一身份 id -------------------

#: 所有按 `user_id` 隔离的业务表。迁移时整行改挂，必须一次列全：
#: 漏一张表，该表的数据在切到 JWT 后就会按新 id 查不到（静默丢数据）。
_USER_SCOPED_TABLES = (
    "documents",
    "profiles",
    "runs",
    "reports",
    "profile_jobs",
    "timeline_events",
    "question_attempts",
    "sessions",
    "ai_usage",
    "resume_jobs",
    "ai_call_logs",
    "learn_progress",
    "learn_chapters",
    "plan_states",
    "radar_jobs",
    "taifu_messages",
    "taifu_threads",
    "taifu_memories",
    "coach_runs",
    "mirror_cards",
    "rag_feedback",
    "wrong_book_dismissals",
    "radar_watchlist",
    "nl2sql_queries",
    "nf_resume_tasks",
)


def count_user_rows(user_id: str) -> dict[str, int]:
    """统计账号在 `users` 与全部业务表中的行数（迁移 dry-run 的展示口径）。"""
    counts: dict[str, int] = {}
    with connection() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM users WHERE id = ?", (user_id,)).fetchone()
        counts["users"] = 0 if row is None else int(row["n"])
        for table in _USER_SCOPED_TABLES:
            row = conn.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ?", (user_id,)
            ).fetchone()
            counts[table] = 0 if row is None else int(row["n"])
    return counts


def list_nf_user_map() -> dict[str, str]:
    """迁移台账（legacy id → identity id），供 CLI 展示 / 幂等判断。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT legacy_user_id, identity_user_id FROM nf_user_map"
        ).fetchall()
    return {str(row["legacy_user_id"]): str(row["identity_user_id"]) for row in rows}


def readonly_role_exists() -> bool:
    """`skillcoach_ro` 是否已存在（融合 PG 里由管理员预建，应用角色未必有 CREATEROLE）。"""
    with connection() as conn:
        return (
            conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'skillcoach_ro'").fetchone()
            is not None
        )


def ensure_readonly_role(
    *, database: str, password: str, rotate_password: bool = False
) -> bool:
    """幂等创建 / 校准 `skillcoach_ro` 只读角色；返回是否为本次新建。

    - 角色不存在：创建并设置密码（需要 CREATEROLE，单机 superuser 满足）；
    - 角色已存在且未要求轮换：只校准权限，**不改密码** —— 融合 PG 里连接角色是
      `skillcoach`（不是 CREATEROLE），每次 ALTER ROLE 都会失败；
    - `rotate_password=True`：显式轮换密码。

    DDL 只住本文件（全仓唯一 SQL 出口）；`database` 由调用方从连接串解析并做过
    标识符校验，口令在这里转义成 SQL 字面量 —— PG 的 `ALTER ROLE` 不接受绑定参数。
    """
    with connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = 'skillcoach_ro'"
        ).fetchone()
        if exists is None or rotate_password:
            # CREATE/ALTER 其他角色需要 CREATEROLE 或超级用户；融合 PG 的连接角色是
            # skillcoach（无该权限），先给出可执行提示，而不是让 psycopg 抛原始 42501。
            can_manage = conn.execute(
                "SELECT rolsuper OR rolcreaterole AS ok FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            if can_manage is None or not can_manage["ok"]:
                raise ValueError(
                    "当前数据库角色没有 CREATEROLE；请用 nexusflow/postgres 超级用户创建或轮换只读角色"
                )
        if exists is None:
            conn.execute("CREATE ROLE skillcoach_ro LOGIN")
        if exists is None or rotate_password:
            if not password:
                raise ValueError("创建或轮换只读角色时必须提供密码")
            literal = password.replace("%", "%%").replace("'", "''")
            conn.execute(f"ALTER ROLE skillcoach_ro WITH LOGIN PASSWORD '{literal}'")
        conn.execute(f'GRANT CONNECT ON DATABASE "{database}" TO skillcoach_ro')
        conn.execute("GRANT USAGE ON SCHEMA public TO skillcoach_ro")
        # 先收回历史权限再统一授予 SELECT：重复执行不会留下写权限。
        conn.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM skillcoach_ro")
        conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO skillcoach_ro")
        conn.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "GRANT SELECT ON TABLES TO skillcoach_ro"
        )
    return exists is None


def rewrite_user_id(legacy_user_id: str, identity_user_id: str) -> dict[str, int]:
    """把一个本地账号及其全部业务行改挂到统一身份 id（单事务、幂等）。

    目标 id 已存在时直接报错而不是合并：两个账号行并存时无法判断邮箱 / 密码 /
    AI Key 以谁为准，静默合并会把其中一份配置丢掉。存量 `default` 数据继续走
    `adopt_default_data`，不在本函数里猜测归属。
    """
    legacy = (legacy_user_id or "").strip()
    target = (identity_user_id or "").strip()
    if not legacy or not target:
        raise ValueError("legacy 与 identity 的 user_id 都不能为空")
    if legacy == target:
        return {}
    migrated: dict[str, int] = {}
    with connection() as conn:
        existing = conn.execute("SELECT 1 FROM users WHERE id = ?", (target,)).fetchone()
        if existing is not None:
            raise ValueError(f"目标身份 id 已存在本地账号行：{target}")
        cursor = conn.execute("UPDATE users SET id = ? WHERE id = ?", (target, legacy))
        migrated["users"] = max(cursor.rowcount, 0)
        for table in _USER_SCOPED_TABLES:
            cursor = conn.execute(
                f"UPDATE {table} SET user_id = ? WHERE user_id = ?", (target, legacy)
            )
            migrated[table] = max(cursor.rowcount, 0)
        conn.execute(
            "INSERT INTO nf_user_map (legacy_user_id, identity_user_id, migrated_at) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(legacy_user_id) DO UPDATE SET "
            "identity_user_id = excluded.identity_user_id, migrated_at = excluded.migrated_at",
            (legacy, target, _now()),
        )
    return migrated


# --- r51 模型调用日志 / 题目全文检索 -----------------------------------------

_AI_LOG_INSERT = (
    "INSERT INTO ai_call_logs "
    "(id, user_id, request_id, provider, model, kind, status_code, elapsed_ms, "
    "attempt, prompt_chars, first_ms, prompt_tokens, completion_tokens, total_tokens, "
    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def insert_ai_call_log(
    *,
    provider: str,
    model: str,
    kind: str,
    elapsed_ms: int,
    status_code: int | None = None,
    attempt: int = 1,
    prompt_chars: int = 0,
    first_ms: int = -1,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0,
    request_id: str = "-",
    created_at: str | None = None,
) -> None:
    """写一条模型调用元数据。**调用方必须 best-effort 包裹**：日志失败不得影响主链路。

    `first_ms=-1` 表示非流式调用没有首包概念；token 计数缺省 0（上游未回 usage 时如实记 0）。
    `created_at` 仅用于离线回放 / 历史回填（评测脚本与保留期测试），正常调用留空。
    """
    with connection() as conn:
        conn.execute(
            _AI_LOG_INSERT,
            (
                uuid.uuid4().hex,
                _uid(),
                request_id,
                provider,
                model,
                kind,
                status_code,
                max(int(elapsed_ms), 0),
                max(int(attempt), 1),
                max(int(prompt_chars), 0),
                max(int(first_ms), -1),
                max(int(prompt_tokens), 0),
                max(int(completion_tokens), 0),
                max(int(total_tokens), 0),
                created_at or _now(),
            ),
        )


#: r53 日志保留期：`ai_call_logs` 是高频写入表，不清理会无限增长（sessions 已有同类收口）。
AI_LOG_RETENTION_DAYS = 90


def prune_ai_call_logs(
    days: int = AI_LOG_RETENTION_DAYS, *, conn: Connection | None = None
) -> int:
    """删除窗口外的模型调用日志，返回实际删除行数。登录时顺带执行。

    与 `ai_call_log_summary()` 用同一 ISO UTC 时间口径；`days` 夹紧到 [1, 365]，
    避免脏配置把刚写入的日志全删光。
    """
    window = max(1, min(int(days), 365))
    cutoff = (datetime.now(UTC) - timedelta(days=window)).isoformat()
    if conn is None:
        with connection() as owned:
            return prune_ai_call_logs(window, conn=owned)
    cursor = conn.execute("DELETE FROM ai_call_logs WHERE created_at < ?", (cutoff,))
    return max(cursor.rowcount, 0)


def _percentile(values: list[int], quantile: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(quantile * len(ordered)) - 1))
    return ordered[index]


def ai_call_log_summary(days: int = 7) -> dict[str, Any]:
    """按当前用户聚合调用日志：SQL 只取窗口内行，指标全在 Python 里算（分母写死）。"""
    window = max(1, min(int(days), 90))
    cutoff = (datetime.now(UTC) - timedelta(days=window)).isoformat()
    with connection() as conn:
        rows = conn.execute(
            "SELECT provider, model, kind, status_code, elapsed_ms, created_at "
            "FROM ai_call_logs WHERE user_id = ? AND created_at >= ?",
            (_uid(), cutoff),
        ).fetchall()
    total = len(rows)
    if total == 0:
        return {
            "window_days": window,
            "total": 0,
            "success_rate": 0.0,
            "p50_ms": 0,
            "p95_ms": 0,
            "by_kind": {},
            "by_model": {},
            "trend": [],
            "notice": "暂无模型调用记录",
        }
    by_kind: dict[str, int] = {}
    by_model: dict[str, dict[str, Any]] = {}
    trend: dict[str, dict[str, int]] = {}
    for row in rows:
        kind = str(row["kind"])
        model = str(row["model"])
        by_kind[kind] = by_kind.get(kind, 0) + 1
        stat = by_model.setdefault(model, {"total": 0, "success": 0, "latencies": []})
        stat["total"] += 1
        stat["success"] += int(kind == "success")
        stat["latencies"].append(int(row["elapsed_ms"]))
        day = str(row["created_at"])[:10]
        bucket = trend.setdefault(day, {"total": 0, "success": 0})
        bucket["total"] += 1
        bucket["success"] += int(kind == "success")
    latencies = [int(row["elapsed_ms"]) for row in rows]
    return {
        "window_days": window,
        "total": total,
        "success_rate": round(by_kind.get("success", 0) / total, 4),
        "p50_ms": _percentile(latencies, 0.5),
        "p95_ms": _percentile(latencies, 0.95),
        "by_kind": by_kind,
        "by_model": {
            model: {
                "total": stat["total"],
                "success_rate": round(stat["success"] / stat["total"], 4),
                "p95_ms": _percentile(stat["latencies"], 0.95),
            }
            for model, stat in by_model.items()
        },
        "trend": [
            {
                "day": day,
                "total": bucket["total"],
                "success_rate": round(bucket["success"] / bucket["total"], 4),
            }
            for day, bucket in sorted(trend.items())
        ],
        "notice": "",
    }


def ai_usage_summary(days: int = 7) -> dict[str, Any]:
    """r156：token 用量与 TTFT 分位（按当前用户聚合，独立于 r51 的 EvalSummary 契约）。

    `first_ms < 0` 的行（非流式整包调用、老数据）不进 TTFT 分位，但 token 仍计入总量；
    分位沿用 `_percentile()` 的 nearest-rank 口径，不在路由层二次统计。
    """
    window = max(1, min(int(days), 90))
    cutoff = (datetime.now(UTC) - timedelta(days=window)).isoformat()
    with connection() as conn:
        rows = conn.execute(
            "SELECT model, kind, first_ms, prompt_tokens, completion_tokens, total_tokens, created_at "
            "FROM ai_call_logs WHERE user_id = ? AND created_at >= ?",
            (_uid(), cutoff),
        ).fetchall()
    total_calls = len(rows)
    if total_calls == 0:
        return {
            "window_days": window,
            "total_calls": 0,
            "success_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "avg_tokens_per_call": 0.0,
            "ttft_samples": 0,
            "ttft_p50_ms": 0,
            "ttft_p95_ms": 0,
            "ttft_p99_ms": 0,
            "by_model": {},
            "trend": [],
            "notice": "暂无模型调用记录",
        }

    prompt_total = 0
    completion_total = 0
    token_total = 0
    success_calls = 0
    ttft: list[int] = []
    by_model: dict[str, dict[str, Any]] = {}
    trend: dict[str, dict[str, Any]] = {}
    for row in rows:
        model = str(row["model"])
        prompt = int(row["prompt_tokens"] or 0)
        completion = int(row["completion_tokens"] or 0)
        tokens = int(row["total_tokens"] or 0)
        first = int(row["first_ms"] if row["first_ms"] is not None else -1)
        prompt_total += prompt
        completion_total += completion
        token_total += tokens
        success = int(str(row["kind"]) == "success")
        success_calls += success
        sample = first if success and first >= 0 else None
        if sample is not None:
            ttft.append(sample)

        stat = by_model.setdefault(
            model,
            {
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "ttft": [],
            },
        )
        stat["calls"] += 1
        stat["prompt_tokens"] += prompt
        stat["completion_tokens"] += completion
        stat["total_tokens"] += tokens
        if sample is not None:
            stat["ttft"].append(sample)

        day = str(row["created_at"])[:10]
        bucket = trend.setdefault(day, {"calls": 0, "total_tokens": 0, "ttft": []})
        bucket["calls"] += 1
        bucket["total_tokens"] += tokens
        if sample is not None:
            bucket["ttft"].append(sample)

    return {
        "window_days": window,
        "total_calls": total_calls,
        "success_calls": success_calls,
        "prompt_tokens": prompt_total,
        "completion_tokens": completion_total,
        "total_tokens": token_total,
        "avg_tokens_per_call": round(token_total / total_calls, 1),
        "ttft_samples": len(ttft),
        "ttft_p50_ms": _percentile(ttft, 0.5),
        "ttft_p95_ms": _percentile(ttft, 0.95),
        "ttft_p99_ms": _percentile(ttft, 0.99),
        "by_model": {
            model: {
                "calls": stat["calls"],
                "prompt_tokens": stat["prompt_tokens"],
                "completion_tokens": stat["completion_tokens"],
                "total_tokens": stat["total_tokens"],
                "ttft_samples": len(stat["ttft"]),
                "ttft_p50_ms": _percentile(stat["ttft"], 0.5),
                "ttft_p95_ms": _percentile(stat["ttft"], 0.95),
            }
            for model, stat in by_model.items()
        },
        "trend": [
            {
                "day": day,
                "calls": bucket["calls"],
                "total_tokens": bucket["total_tokens"],
                "ttft_samples": len(bucket["ttft"]),
                "ttft_p50_ms": _percentile(bucket["ttft"], 0.5),
            }
            for day, bucket in sorted(trend.items())
        ],
        "notice": "",
    }


def rebuild_question_search() -> tuple[str, int]:
    """题库导入后的「重建检索索引」入口（保留签名，调用方无需改动）。

    r98 起没有需要手工重建的索引：PG 的 GIN 索引随 `questions` 的写入自动维护。
    这里只回报当前题量，`mode` 恒为 `like` —— 与检索侧口径一致，避免出现
    「索引说有、检索说没有」的两套状态。
    """
    with connection() as conn:
        total = int(conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"])
    return "like", total


def search_questions(
    query: str,
    directions: Sequence[str] | str | None = None,
    sub_direction: str = "",
    limit: int = 5,
    page: int = 1,
) -> dict[str, Any]:
    """题目检索：`ILIKE` 子串匹配 + `pg_trgm` GIN 索引；答案列永不入响应。

    r98：SQLite 的 FTS5 虚表已移除，检索只剩一条路径。这**不是降级**——trigram 索引
    对中英文子串同样有效，结果集与原来的 LIKE 分支完全一致，所以 `mode` 恒为 `like`、
    `notice` 恒为空（前端不会再看到「未启用全文索引」的提示）。

    `limit` 是每页条数，`page` 从 1 起；`total` 为**命中总数**（不是本页条数），供前端翻页。
    `directions` 是多选方向（空 = 不过滤），SQL 走 `IN (...)`；旧的单值字符串仍可用。
    """
    needle = str(query or "").strip()
    size = max(1, min(int(limit), 20))
    offset = (max(1, int(page)) - 1) * size
    if not needle:
        return {"items": [], "total": 0, "mode": "like", "notice": "请输入检索关键词"}
    picked = [directions] if isinstance(directions, str) else list(directions or [])
    filters: list[str] = []
    params: list[Any] = []
    if picked:
        filters.append("direction IN (" + ", ".join("?" for _ in picked) + ")")
        params.extend(picked)
    if sub_direction:
        filters.append("sub_direction = ?")
        params.append(sub_direction)
    where = (" AND " + " AND ".join(filters)) if filters else ""
    like = "%" + needle + "%"
    with connection() as conn:
        total = conn.execute(
            "SELECT count(*) AS n FROM questions"
            " WHERE (prompt ILIKE ? OR explanation ILIKE ?)" + where,
            [like, like, *params],
        ).fetchone()["n"]
        rows = conn.execute(
            "SELECT id AS question_id, prompt, direction, sub_direction FROM questions "
            "WHERE (prompt ILIKE ? OR explanation ILIKE ?)" + where
            + " ORDER BY id LIMIT ? OFFSET ?",
            [like, like, *params, size, offset],
        ).fetchall()
    items = [
        {
            "question_id": str(row["question_id"]),
            "prompt": str(row["prompt"]),
            "direction": str(row["direction"]),
            "sub_direction": str(row["sub_direction"] or ""),
            "score": 1.0,
        }
        for row in rows
    ]
    return {"items": items, "total": int(total), "mode": "like", "notice": ""}


def _json_map(value: Any) -> dict[str, bool]:
    """JSON 列解码（对象口径）：坏值 / 非对象一律退化为 `{}`。"""
    if isinstance(value, dict):
        return {str(key): bool(flag) for key, flag in value.items()}
    if not isinstance(value, str):
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return {str(key): bool(flag) for key, flag in decoded.items()} if isinstance(decoded, dict) else {}


def get_learn_progress() -> dict[str, Any]:
    """整份阅读进度（r61 上云）：空库返回空状态，由前端把本地进度回推上来。"""
    with connection() as conn:
        meta = conn.execute(
            "SELECT last_chapter_id FROM learn_progress WHERE user_id = ?", (_uid(),)
        ).fetchone()
        rows = conn.execute(
            "SELECT chapter_id, seen, last_section_id, updated_at, heard, listen_section_id, "
            "listen_position_ms FROM learn_chapters "
            "WHERE user_id = ? ORDER BY chapter_id",
            (_uid(),),
        ).fetchall()
    chapters = {
        str(row["chapter_id"]): {
            "seen": [str(item) for item in _json_list(row["seen"])],
            "last_section_id": str(row["last_section_id"]) or None,
            "updated_at": int(row["updated_at"] or 0),
            "heard": [str(item) for item in _json_list(row["heard"])],
            "listen_section_id": str(row["listen_section_id"]) or None,
            "listen_position_ms": int(row["listen_position_ms"] or 0),
        }
        for row in rows
    }
    return {
        "last_chapter_id": (str(meta["last_chapter_id"]) or None) if meta is not None else None,
        "chapters": chapters,
    }


def save_learn_progress(last_chapter_id: str | None, chapters: dict[str, dict[str, Any]]) -> None:
    """整份覆盖写：章节行先清后插（同一条连接内原子生效，章节数上限由服务层夹取）。"""
    with connection() as conn:
        conn.execute(
            "INSERT INTO learn_progress (user_id, last_chapter_id, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET last_chapter_id = excluded.last_chapter_id, "
            "updated_at = excluded.updated_at",
            (_uid(), last_chapter_id or "", _now()),
        )
        conn.execute("DELETE FROM learn_chapters WHERE user_id = ?", (_uid(),))
        conn.executemany(
            "INSERT INTO learn_chapters (user_id, chapter_id, seen, last_section_id, updated_at, "
            "heard, listen_section_id, listen_position_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    _uid(),
                    chapter_id,
                    _json_text(item.get("seen") or []),
                    str(item.get("last_section_id") or ""),
                    int(item.get("updated_at") or 0),
                    _json_text(item.get("heard") or []),
                    str(item.get("listen_section_id") or ""),
                    max(0, int(item.get("listen_position_ms") or 0)),
                )
                for chapter_id, item in chapters.items()
            ],
        )


def get_plan_state(report_id: str) -> dict[str, Any]:
    """某份报告的打卡状态；从未写过时 `updated_at` 为空串（前端据此回推本地记录）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT daily_minutes, done, started_on, updated_at FROM plan_states "
            "WHERE user_id = ? AND report_id = ?",
            (_uid(), report_id),
        ).fetchone()
    if row is None:
        return {
            "report_id": report_id,
            "daily_minutes": 30,
            "done": {},
            "started_on": "",
            "updated_at": "",
        }
    return {
        "report_id": report_id,
        "daily_minutes": int(row["daily_minutes"] or 30),
        "done": _json_map(row["done"]),
        "started_on": str(row["started_on"] or ""),
        "updated_at": str(row["updated_at"]),
    }


def save_plan_state(
    report_id: str, daily_minutes: int, done: dict[str, bool], started_on: str = ""
) -> None:
    """整份覆盖写（打卡 map 最多几十条，无需增量）。

    `started_on` 是 r95 的起始日：它跟着整份状态一起写，所以「顺延 / 重新开始」与
    打卡勾选走同一条路径，不存在两种写语义。
    """
    with connection() as conn:
        conn.execute(
            "INSERT INTO plan_states (user_id, report_id, daily_minutes, done, started_on, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, report_id) DO UPDATE SET "
            "daily_minutes = excluded.daily_minutes, done = excluded.done, "
            "started_on = excluded.started_on, updated_at = excluded.updated_at",
            (_uid(), report_id, int(daily_minutes), _json_text(done), started_on, _now()),
        )


# --- taifu（r77 太傅对话：单账号单线程）-------------------------------------
#
# 只存对话本身：`citations` 是可核对的站内路由，不存画像 / 报告的副本。
# 读路径恒为「本账号最近 N 条」，因此 `list_taifu_messages()` 先倒序取再翻转，
# 保证调用方拿到的时间序与界面展示一致（不在服务层二次排序）。

#: 每账号保留的消息条数上限：超出按时间淘汰最旧，避免常驻件把库撑大。
TAIFU_MESSAGE_LIMIT = 200


def _taifu_message_of(row: Mapping[str, Any]) -> dict[str, Any]:
    """行 → 通用字典；`citations` 坏值一律退化为空列表（不让脏 JSON 把整个线程读崩）。"""
    raw = row["citations"]
    try:
        decoded = json.loads(raw) if isinstance(raw, str) else []
    except json.JSONDecodeError:
        decoded = []
    citations = [
        {"label": str(item.get("label") or ""), "href": str(item.get("href") or "")}
        for item in (decoded if isinstance(decoded, list) else [])
        if isinstance(item, dict)
    ]
    return {
        "id": row["id"],
        "role": str(row["role"]),
        "content": str(row["content"]),
        "citations": citations,
        "created_at": str(row["created_at"]),
    }


def insert_taifu_message(
    *, role: str, content: str, citations: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    """追加一条对话并裁剪到 `TAIFU_MESSAGE_LIMIT` 条，返回写入行。"""
    message_id = str(uuid.uuid4())
    stamp = _now()
    payload = json.dumps(citations or [], ensure_ascii=False)
    with connection() as conn:
        conn.execute(
            "INSERT INTO taifu_messages (id, user_id, role, content, citations, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (message_id, _uid(), role, content, payload, stamp),
        )
        conn.execute(
            "DELETE FROM taifu_messages WHERE user_id = ? AND id NOT IN ("
            "  SELECT id FROM taifu_messages WHERE user_id = ?"
            "  ORDER BY created_at DESC, id DESC LIMIT ?"
            ")",
            (_uid(), _uid(), TAIFU_MESSAGE_LIMIT),
        )
    return {
        "id": message_id,
        "role": role,
        "content": content,
        "citations": citations or [],
        "created_at": stamp,
    }


def list_taifu_messages(limit: int = 20) -> list[dict[str, Any]]:
    """本账号最近 `limit` 条消息，按时间**升序**返回（先倒序取，再翻转）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, role, content, citations, created_at FROM taifu_messages "
            "WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (_uid(), max(0, int(limit))),
        ).fetchall()
    return [_taifu_message_of(row) for row in reversed(rows)]


def delete_taifu_messages() -> int:
    """清空本账号对话（含 r80 线程摘要），返回删除条数（业务数据一律不动）。

    摘要必须一起清：否则清空后再问，提示词里还挂着上一段对话的要点 ——
    用户看到的是「空对话」，模型看到的不是。
    **r81 长期记忆不清**：那是「你是谁」，不是「这次聊了什么」（见 `delete_taifu_memories`）。
    """
    with connection() as conn:
        cursor = conn.execute("DELETE FROM taifu_messages WHERE user_id = ?", (_uid(),))
        conn.execute("DELETE FROM taifu_threads WHERE user_id = ?", (_uid(),))
        return max(cursor.rowcount, 0)


def get_taifu_summary() -> str:
    """本账号的线程摘要（被窗口挤出后压缩过的早期对话要点）；没有则空串。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT memory FROM taifu_threads WHERE user_id = ?", (_uid(),)
        ).fetchone()
    return str(row["memory"]) if row is not None else ""


def save_taifu_summary(summary: str) -> None:
    """写入/覆盖线程摘要（单行 upsert）。空串由调用方拦截，不在这里猜。"""
    with connection() as conn:
        conn.execute(
            "INSERT INTO taifu_threads (user_id, memory, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET memory = excluded.memory, "
            "updated_at = excluded.updated_at",
            (_uid(), summary, _now()),
        )


# --- 太傅长期记忆（r81）-------------------------------------------------------
#
# 多条、跨对话：记录「用户口头说过、档案里没有」的稳定事实与偏好。
# 去重与条数上限的判定在 `services/taifu/policy.py`（纯函数、可单测），
# 这里只负责读写；`TAIFU_MEMORY_LIMIT` 是**存储层**硬护栏，防止调用方忘了裁剪。


#: 单账号长期记忆上限：再多就不是「记住要点」而是又一份档案，提示词也会被它撑满。
TAIFU_MEMORY_LIMIT = 20


def _taifu_memory_of(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "content": str(row["content"]),
        "created_at": str(row["created_at"]),
    }


def list_taifu_memories(limit: int = TAIFU_MEMORY_LIMIT) -> list[dict[str, Any]]:
    """本账号的长期记忆，按写入时间**升序**（先记的在前，读起来像一条时间线）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, content, created_at FROM taifu_memories "
            "WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (_uid(), max(0, int(limit))),
        ).fetchall()
    return [_taifu_memory_of(row) for row in reversed(rows)]


def insert_taifu_memory(content: str) -> dict[str, Any]:
    """追加一条长期记忆并裁剪到 `TAIFU_MEMORY_LIMIT`（淘汰最旧），返回写入行。"""
    memory_id = str(uuid.uuid4())
    stamp = _now()
    with connection() as conn:
        conn.execute(
            "INSERT INTO taifu_memories (id, user_id, content, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (memory_id, _uid(), content, stamp, stamp),
        )
        conn.execute(
            "DELETE FROM taifu_memories WHERE user_id = ? AND id NOT IN ("
            "  SELECT id FROM taifu_memories WHERE user_id = ?"
            "  ORDER BY created_at DESC, id DESC LIMIT ?"
            ")",
            (_uid(), _uid(), TAIFU_MEMORY_LIMIT),
        )
    return {"id": memory_id, "content": content, "created_at": stamp}


def delete_taifu_memory(memory_id: str) -> int:
    """删掉一条长期记忆（按 id + 账号双条件，不能删别人的）。"""
    with connection() as conn:
        cursor = conn.execute(
            "DELETE FROM taifu_memories WHERE id = ? AND user_id = ?", (memory_id, _uid())
        )
        return max(cursor.rowcount, 0)


def delete_taifu_memories() -> int:
    """忘掉全部长期记忆，返回删除条数（对话与业务数据都不动）。"""
    with connection() as conn:
        cursor = conn.execute("DELETE FROM taifu_memories WHERE user_id = ?", (_uid(),))
        return max(cursor.rowcount, 0)


# --- radar（r67 技术雷达：清单 / 快照 / 评估 / 采集轮次 / 生成任务）----------
#
# 技术清单、快照与评估是**全局知识**（不按账号切）；生成任务 `radar_jobs` 带 `user_id`，
# 读 / 采纳 / 废弃按账号隔离（AC-9）。列名投影与状态语义留在 `services/radar/store.py`，
# 这里按「唯一 SQL 出口」约定只出读写；任务行以 `Mapping[str, Any]` 返回，JSON 列解码仍归塑形层。


def radar_upsert_tech(item: dict[str, Any]) -> None:
    """按 `tech_slug` 幂等写入：已存在只刷新 last_seen 与可变字段（首次见到的时间不动）。

    默认口径（r74）：英文摘要变了就清空 `summary_zh`（旧译文对应旧原文，留着就是错译），
    摘要没变则保留已有译文，避免每轮采集重复烧 token。

    r133：调用方若已**在入库前**翻好本次摘要，传 `item["summary_zh"]` 走直接写入分支——
    译文与本次原文同批产生，不再出现「先落英文、随后回填」的中间态。
    """
    stamp = _now()
    incoming_zh = item.get("summary_zh")
    zh_assignment = (
        "excluded.summary_zh"
        if incoming_zh is not None
        else "CASE WHEN excluded.summary = radar_techs.summary"
        " THEN radar_techs.summary_zh ELSE '' END"
    )
    with connection() as conn:
        conn.execute(
            "INSERT INTO radar_techs (tech_slug, name, direction, sub_direction, source_key, url,"
            " summary, summary_zh, first_seen_at, last_seen_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(tech_slug) DO UPDATE SET name = excluded.name,"
            " direction = excluded.direction, sub_direction = excluded.sub_direction,"
            " url = excluded.url,"
            # 赋值顺序有意义：SQLite 的 SET 从左到右求值，summary_zh 必须先于 summary 计算。
            f" summary_zh = {zh_assignment},"
            " summary = excluded.summary, last_seen_at = excluded.last_seen_at",
            (
                item["slug"], item["name"], item["direction"], item["sub_direction"],
                item["source_key"], item["url"], item["summary"],
                "" if incoming_zh is None else str(incoming_zh),
                stamp, stamp,
            ),
        )


def radar_insert_snapshot(item: dict[str, Any]) -> None:
    """补一条 star / fork 快照（`star_delta_7d` 由最新两条快照差值推出）。"""
    with connection() as conn:
        snapshot_id = next_id("radar_snapshots", conn=conn)
        conn.execute(
            "INSERT INTO radar_snapshots (id, tech_slug, taken_at, stars, forks, repo_created_at,"
            " pushed_at, suspect) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                snapshot_id, item["slug"], _now(), int(item.get("stars") or 0), int(item.get("forks") or 0),
                str(item.get("repo_created_at") or ""), str(item.get("pushed_at") or ""),
                1 if item.get("suspect") else 0,
            ),
        )


def radar_previous_stars(slug: str) -> int | None:
    """最近一条快照的 star 数（第一条快照返回 None，增速按 0 处理）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT stars FROM radar_snapshots WHERE tech_slug = ? ORDER BY id DESC LIMIT 1",
            (slug,),
        ).fetchone()
    return None if row is None else int(row["stars"])


def radar_insert_assessment(
    tech_slug: str,
    run_id: int,
    result: dict[str, Any],
    *,
    input_sha256: str,
    profile_digest: str,
    prompt_version: str,
    model: str,
    rule_based: bool,
) -> bool:
    """写一条评估；同 `(tech_slug, input_sha256)` 已存在则跳过（返回 False = 可复算幂等）。"""
    with connection() as conn:
        assessment_id = next_id("radar_assessments", conn=conn)
        cursor = conn.execute(
            "INSERT INTO radar_assessments (id, tech_slug, run_id, verdict, relevance,"
            " adoption, maturity, effort, reasons_json, evidence_json, profile_digest,"
            " prompt_version, model, input_sha256, rule_based, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            # r98：SQLite 的 `INSERT OR IGNORE` 在 PG 是 `ON CONFLICT DO NOTHING`。
            # 不指定冲突目标：唯一键 `(tech_slug, input_sha256)` 是唯一约束来源，
            # 不带 target 也只在真冲突时静默跳过，且不会因索引改名而失效。
            " ON CONFLICT DO NOTHING",
            (
                assessment_id, tech_slug, run_id, result["verdict"], int(result["relevance"]),
                int(result["adoption"]), int(result["maturity"]), int(result["effort"]),
                _json_text(result.get("reasons") or []),
                _json_text(result.get("evidence") or []),
                profile_digest, prompt_version, model, input_sha256,
                1 if rule_based else 0, _now(),
            ),
        )
        return cursor.rowcount > 0


_RADAR_TECH_JOIN = (
    " LEFT JOIN radar_assessments a ON a.id = ("
    "   SELECT MAX(a2.id) FROM radar_assessments a2 WHERE a2.tech_slug = t.tech_slug)"
)


def _radar_picks(value: str | Sequence[str] | None) -> list[str]:
    """单选字符串 / 多选列表统一成去重后的列表（空串 / None / 空列表 = 不过滤）。"""
    picked = [value] if isinstance(value, str) else list(value or [])
    return list(dict.fromkeys(item for item in picked if item))


def _radar_tech_where(
    *,
    tech_slug: str = "",
    directions: str | Sequence[str] | None = None,
    verdicts: str | Sequence[str] | None = None,
    watchlist_only: bool = False,
) -> tuple[str, list[Any]]:
    """技术清单的过滤条件（列表与计数共用，避免两处口径漂移）。

    `directions` / `verdicts` 都是多选，SQL 走 `IN (...)`（单值字符串仍兼容）；
    `verdict` 走 `COALESCE(a.verdict, 'skip')`：还没有评估行的技术按 `skip` 投射，
    筛「跳过」时要一并命中，与列表里的默认结论保持一致。
    `watchlist_only`（r146）只看当前账号的学习清单——用户身份走 `_uid()`，与
    `radar_list_techs` 的任务子查询同一来源，调用方不用再传一遍。
    """
    clauses: list[str] = []
    params: list[Any] = []
    if tech_slug:
        clauses.append("t.tech_slug = ?")
        params.append(tech_slug)
    picked_directions = _radar_picks(directions)
    if picked_directions:
        clauses.append("t.direction IN (" + ", ".join("?" for _ in picked_directions) + ")")
        params.extend(picked_directions)
    picked_verdicts = _radar_picks(verdicts)
    if picked_verdicts:
        clauses.append(
            "COALESCE(a.verdict, 'skip') IN ("
            + ", ".join("?" for _ in picked_verdicts)
            + ")"
        )
        params.extend(picked_verdicts)
    if watchlist_only:
        clauses.append("t.tech_slug IN (SELECT tech_slug FROM radar_watchlist WHERE user_id = ?)")
        params.append(_uid())
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def radar_list_techs(
    limit: int = 50,
    *,
    tech_slug: str = "",
    directions: str | Sequence[str] | None = None,
    verdicts: str | Sequence[str] | None = None,
    watchlist_only: bool = False,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """技术清单：最新评估 + 最新快照 + 当前账号最近一条生成任务，按评估时间倒序分页。"""
    where, filter_params = _radar_tech_where(
        tech_slug=tech_slug, directions=directions, verdicts=verdicts,
        watchlist_only=watchlist_only,
    )
    params: list[Any] = [_uid(), *filter_params, limit, offset]
    with connection() as conn:
        rows = conn.execute(
            "SELECT t.tech_slug, t.name, t.direction, t.sub_direction, t.source_key, t.url,"
            " t.summary, t.summary_zh, a.verdict, a.relevance, a.adoption, a.maturity, a.effort,"
            " a.reasons_json, a.evidence_json, a.rule_based, a.created_at AS assessed_at,"
            " (SELECT s.stars FROM radar_snapshots s WHERE s.tech_slug = t.tech_slug"
            "  ORDER BY s.id DESC LIMIT 1) AS stars,"
            " (SELECT s.stars FROM radar_snapshots s WHERE s.tech_slug = t.tech_slug"
            "  ORDER BY s.id DESC LIMIT 1 OFFSET 1) AS prev_stars,"
            " (SELECT s.suspect FROM radar_snapshots s WHERE s.tech_slug = t.tech_slug"
            "  ORDER BY s.id DESC LIMIT 1) AS suspect,"
            " (SELECT j.job_id FROM radar_jobs j WHERE j.tech_slug = t.tech_slug"
            "  AND j.user_id = ? ORDER BY j.created_at DESC LIMIT 1) AS job_id"
            " FROM radar_techs t"
            f"{_RADAR_TECH_JOIN}"
            f"{where}"
            " ORDER BY a.created_at DESC, t.last_seen_at DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        items.append(
            {
                "tech_slug": row["tech_slug"],
                "name": row["name"],
                "direction": row["direction"],
                "sub_direction": row["sub_direction"],
                "source_key": row["source_key"],
                "url": row["url"],
                "summary": row["summary"],
                "summary_zh": row["summary_zh"] or "",
                "verdict": row["verdict"] or "skip",
                "relevance": int(row["relevance"] or 1),
                "adoption": int(row["adoption"] or 1),
                "maturity": int(row["maturity"] or 1),
                "effort": int(row["effort"] or 1),
                "reasons": _json_list(row["reasons_json"]),
                "evidence": _json_list(row["evidence_json"]),
                "rule_based": bool(row["rule_based"]),
                "assessed_at": row["assessed_at"] or "",
                "stars": int(row["stars"] or 0),
                "star_delta_7d": max(
                    int(row["stars"] or 0) - int(row["prev_stars"]), 0
                ) if row["prev_stars"] is not None else 0,
                "suspect": bool(row["suspect"]),
                "job_id": row["job_id"] or "",
            }
        )
    return items


def radar_count_techs(
    *,
    tech_slug: str = "",
    directions: str | Sequence[str] | None = None,
    verdicts: str | Sequence[str] | None = None,
    watchlist_only: bool = False,
) -> int:
    """技术清单总数：与 `radar_list_techs` 同一过滤口径，供分页器算总页数。"""
    where, params = _radar_tech_where(
        tech_slug=tech_slug, directions=directions, verdicts=verdicts,
        watchlist_only=watchlist_only,
    )
    with connection() as conn:
        row = conn.execute(
            f"SELECT count(*) AS n FROM radar_techs t{_RADAR_TECH_JOIN}{where}", params
        ).fetchone()
    return int(row["n"])


def radar_cross_source_count() -> dict[str, int]:
    """跨源出现次数：同名技术被几个源提到（评估信号之一，无记录记 0）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT tech_slug, COUNT(DISTINCT source_key) AS n FROM radar_techs GROUP BY tech_slug"
        ).fetchall()
    return {str(row["tech_slug"]): int(row["n"]) for row in rows}


def radar_tech_verdict_counts(
    *,
    directions: str | Sequence[str] | None = None,
    watchlist_only: bool = False,
) -> dict[str, int]:
    """各结论的条目数：与清单同一过滤口径，但**不看结论筛选**（否则点开必学后其余档全变 0）。

    返回里只出现库里真有的档；闭集补零由调用方按 `rules.VERDICTS` 做，避免仓储层引用服务层。
    """
    where, params = _radar_tech_where(
        tech_slug="", directions=directions, verdicts=None, watchlist_only=watchlist_only
    )
    with connection() as conn:
        rows = conn.execute(
            f"SELECT a.verdict AS verdict, count(*) AS n FROM radar_techs t{_RADAR_TECH_JOIN}{where}"
            " GROUP BY a.verdict",
            params,
        ).fetchall()
    return {str(row["verdict"] or "skip"): int(row["n"]) for row in rows}


def radar_tech_trends(
    slugs: Sequence[str], *, max_points: int = 30
) -> dict[str, list[dict[str, Any]]]:
    """star 快照序列（时间正序，每条最多 `max_points` 个点）：先锋卡片走势线的数据源。

    每个仓库一条小查询而不是一个大 IN 查询——快照表小、`tech_slug` 命中即可，
    逐条取尾部再倒序比窗口函数在 PG / SQLite 两侧都稳。没快照的 slug 不出现在返回里
    （前端据此不渲染走势线，而不是画一条假的平线）。
    """
    trends: dict[str, list[dict[str, Any]]] = {}
    if not slugs:
        return trends
    with connection() as conn:
        for slug in slugs:
            rows = conn.execute(
                "SELECT taken_at, stars FROM radar_snapshots WHERE tech_slug = ?"
                " ORDER BY id DESC LIMIT ?",
                [slug, max_points],
            ).fetchall()
            if rows:
                trends[slug] = [
                    {"taken_at": str(row["taken_at"]), "stars": int(row["stars"])}
                    for row in reversed(rows)
                ]
    return trends


def radar_watchlist_add(tech_slug: str) -> tuple[bool, str]:
    """加入学习清单（r146）：重复收藏幂等（不报错、不动原时间），返回 `(是否新加入, 收藏时间)`。"""
    with connection() as conn:
        existing = conn.execute(
            "SELECT created_at FROM radar_watchlist WHERE user_id = ? AND tech_slug = ?",
            [_uid(), tech_slug],
        ).fetchone()
        if existing is not None:
            return False, str(existing["created_at"])
        created_at = _now()
        conn.execute(
            "INSERT INTO radar_watchlist (id, user_id, tech_slug, created_at) VALUES (?, ?, ?, ?)",
            (next_id("radar_watchlist", conn=conn), _uid(), tech_slug, created_at),
        )
    return True, created_at


def radar_watchlist_remove(tech_slug: str) -> bool:
    """移出学习清单：硬删（清单不是历史，不留痕）；原本就没收藏返回 False。"""
    with connection() as conn:
        cursor = conn.execute(
            "DELETE FROM radar_watchlist WHERE user_id = ? AND tech_slug = ?",
            [_uid(), tech_slug],
        )
    return cursor.rowcount > 0


def radar_watchlist_slugs() -> list[str]:
    """当前账号清单里的全部 tech_slug（按收藏时间倒序，新的在前）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT tech_slug FROM radar_watchlist WHERE user_id = ? ORDER BY created_at DESC, id DESC",
            [_uid()],
        ).fetchall()
    return [str(row["tech_slug"]) for row in rows]


def radar_weekly_summary(*, start: str, prev_start: str) -> dict[str, Any]:
    """近 7 天速览（r146）：新增技术数、上一周期新增、完成的采集轮数、新增条目的方向分布。

    时间窗由调用方算好传入（ISO 串、字典序可比，`_now()` 全站同一格式）；本层只管 SQL。
    「上一周期」= 同长的前一窗，用来给一句「比上周多/少 N 项」。
    """
    with connection() as conn:
        new_techs = conn.execute(
            "SELECT count(*) AS n FROM radar_techs WHERE first_seen_at >= ?", [start]
        ).fetchone()
        prev_new_techs = conn.execute(
            "SELECT count(*) AS n FROM radar_techs WHERE first_seen_at >= ? AND first_seen_at < ?",
            [prev_start, start],
        ).fetchone()
        rounds = conn.execute(
            "SELECT count(*) AS n FROM radar_runs WHERE finished_at != '' AND finished_at >= ?",
            [start],
        ).fetchone()
        directions = conn.execute(
            "SELECT direction, count(*) AS n FROM radar_techs WHERE first_seen_at >= ?"
            " GROUP BY direction ORDER BY n DESC, direction LIMIT 5",
            [start],
        ).fetchall()
    return {
        "new_techs": int(new_techs["n"]),
        "prev_new_techs": int(prev_new_techs["n"]),
        "rounds": int(rounds["n"]),
        "directions": [
            {"direction": str(row["direction"]), "count": int(row["n"])} for row in directions
        ],
    }


def radar_create_run(trigger: str) -> int:
    """开一轮采集，返回自增 `run_id`（采集结束后由 `radar_finish_run` 补终态）。"""
    # ID 游标与业务行同事务：崩溃不能留下已消耗但未记录的游标。
    with connection() as conn:
        run_id = next_id("radar_runs", conn=conn)
        conn.execute(
            "INSERT INTO radar_runs (run_id, trigger, started_at) VALUES (?, ?, ?)",
            (run_id, trigger, _now()),
        )
    return run_id


def radar_finish_run(
    run_id: int, sources: list[dict[str, Any]], degraded: bool, techs_seen: int
) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE radar_runs SET finished_at = ?, sources_json = ?, degraded = ?, techs_seen = ?"
            " WHERE run_id = ?",
            (_now(), _json_text(sources), 1 if degraded else 0, techs_seen, run_id),
        )


def radar_latest_run() -> dict[str, Any]:
    """最近一轮采集；空库给一份「从未采集」的零值，调用方无需判 None。"""
    with connection() as conn:
        row = conn.execute("SELECT * FROM radar_runs ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        return {"run_id": 0, "trigger": "", "started_at": "", "finished_at": "",
                "degraded": False, "techs_seen": 0, "sources": []}
    return {
        "run_id": int(row["run_id"]),
        "trigger": row["trigger"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "degraded": bool(row["degraded"]),
        "techs_seen": int(row["techs_seen"]),
        "sources": _json_list(row["sources_json"]),
    }


def radar_insert_job(job_id: str, tech_slug: str, *, trigger: str, parent_job_id: str) -> bool:
    """插入生成任务行；同一技术已有未终态任务时撞部分唯一索引，返回 False（AC-3 幂等）。"""
    stamp = _now()
    try:
        with connection() as conn:
            conn.execute(
                "INSERT INTO radar_jobs (job_id, tech_slug, user_id, status, stage, progress,"
                " trigger, parent_job_id, created_at, updated_at)"
                " VALUES (?, ?, ?, 'queued', 'chapter', 0, ?, ?, ?, ?)",
                (job_id, tech_slug, _uid(), trigger, parent_job_id, stamp, stamp),
            )
        return True
    except db_errors.IntegrityError:
        return False


def radar_active_job(tech_slug: str) -> dict[str, Any] | None:
    """该技术当前未终态的任务归属（`{job_id, user_id}`），没有则 `None`。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT job_id, user_id FROM radar_jobs WHERE tech_slug = ?"
            " AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1",
            (tech_slug,),
        ).fetchone()
    return None if row is None else {"job_id": str(row["job_id"]), "user_id": str(row["user_id"])}


def radar_get_job_row(job_id: str) -> Mapping[str, Any] | None:
    """按 id 读任务行（当前账号隔离）；行交给塑形层解析 JSON 列。"""
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM radar_jobs WHERE job_id = ? AND user_id = ?",
            (job_id, _uid()),
        ).fetchone()


def radar_job_rows(limit: int = 20, offset: int = 0) -> list[Mapping[str, Any]]:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM radar_jobs WHERE user_id = ? ORDER BY created_at DESC"
            " LIMIT ? OFFSET ?",
            (_uid(), limit, offset),
        ).fetchall()


def radar_count_jobs() -> int:
    """本账号样例任务总数，供分页器算总页数。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM radar_jobs WHERE user_id = ?", (_uid(),)
        ).fetchone()
    return int(row["n"])


def radar_update_job(job_id: str, payload: dict[str, Any]) -> None:
    """按**字段名白名单**调用方的 payload 更新任务行（列名拼装在 SQL 唯一出口内）。"""
    if not payload:
        return
    values = {**payload, "updated_at": _now()}
    columns = ", ".join(f"{key} = ?" for key in values)
    with connection() as conn:
        conn.execute(
            f"UPDATE radar_jobs SET {columns} WHERE job_id = ?", [*values.values(), job_id]
        )


def radar_sweep_stale_jobs(minutes: int) -> None:
    """读路径惰性清扫（AC-4）：running 超过阈值按 failed 落库，避免僵尸行永远「生成中」。"""
    with connection() as conn:
        conn.execute(
            "UPDATE radar_jobs SET status = 'failed', error_message = '生成中断，请重试',"
            f" updated_at = {SQL_NOW_ISO}"
            " WHERE status = 'running'"
            # r98：SQLite 用 julianday 差值算分钟数；PG 没有该函数，用 epoch 差值。
            # `created_at` 是 TEXT，必须先 cast 成 timestamptz 才能参与时间运算。
            " AND EXTRACT(EPOCH FROM (now() - created_at::timestamptz)) / 60 > ?",
            (minutes,),
        )


def radar_tech_name(tech_slug: str) -> str:
    with connection() as conn:
        row = conn.execute(
            "SELECT name FROM radar_techs WHERE tech_slug = ?", (tech_slug,)
        ).fetchone()
    return "" if row is None else str(row["name"])


def radar_translation_states(slugs: Sequence[str]) -> dict[str, dict[str, str]]:
    """批量读本轮条目的旧原文 / 旧译文：原文没变且译文可用时入库前直接复用，不重复烧 token。"""
    unique = list(dict.fromkeys(str(slug) for slug in slugs if str(slug)))
    if not unique:
        return {}
    placeholders = ", ".join("?" for _ in unique)
    with connection() as conn:
        rows = conn.execute(
            "SELECT tech_slug, summary, summary_zh FROM radar_techs"
            f" WHERE tech_slug IN ({placeholders})",
            unique,
        ).fetchall()
    return {
        str(row["tech_slug"]): {
            "summary": str(row["summary"] or ""),
            "summary_zh": str(row["summary_zh"] or ""),
        }
        for row in rows
    }


def radar_set_summary_zh(tech_slug: str, summary_zh: str) -> None:
    """写一条中文摘要（翻译结果落库后，同一个仓库不再重复翻译）。"""
    with connection() as conn:
        conn.execute(
            "UPDATE radar_techs SET summary_zh = ? WHERE tech_slug = ?",
            (summary_zh, tech_slug),
        )


def radar_pending_translation(limit: int) -> list[dict[str, Any]]:
    """待翻译条目：有英文摘要但还没有中文译文的（r89：标题即简介的交给汇总队列）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT tech_slug, summary FROM radar_techs"
            " WHERE summary_zh = '' AND summary <> '' AND trim(summary) <> trim(name)"
            " ORDER BY last_seen_at DESC LIMIT ?",
            (max(int(limit), 1),),
        ).fetchall()
    return [{"slug": row["tech_slug"], "summary": row["summary"]} for row in rows]


def radar_count_pending_translation() -> int:
    """还有多少条「有英文摘要但没有中文译文」且非标题即简介（补翻按钮据此决定是否还能再点）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM radar_techs"
            " WHERE summary_zh = '' AND summary <> '' AND trim(summary) <> trim(name)"
        ).fetchone()
    return 0 if row is None else int(row["n"])


def radar_pending_summary(limit: int) -> list[dict[str, Any]]:
    """「标题即简介」且还没有中文概要的条目（r89），按最近出现时间取一页。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT tech_slug, name, summary, url FROM radar_techs"
            " WHERE summary <> '' AND summary_zh = '' AND trim(summary) = trim(name)"
            " ORDER BY last_seen_at DESC LIMIT ?",
            (max(int(limit), 1),),
        ).fetchall()
    return [
        {"slug": row["tech_slug"], "name": row["name"], "summary": row["summary"], "url": row["url"]}
        for row in rows
    ]


def radar_count_pending_summary() -> int:
    """「标题即简介」且还没有中文概要的条目总数（汇总进度如实回传）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM radar_techs"
            " WHERE summary <> '' AND summary_zh = '' AND trim(summary) = trim(name)"
        ).fetchone()
    return 0 if row is None else int(row["n"])


def radar_tech_card(tech_slug: str) -> dict[str, Any] | None:
    """生成用的技术卡片：名称 / 方向 / 简介 / 链接 + 最新评估结论（不存在返回 None）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT t.tech_slug, t.name, t.direction, t.sub_direction, t.url, t.summary,"
            " t.summary_zh,"
            " a.verdict FROM radar_techs t LEFT JOIN radar_assessments a ON a.id = ("
            "   SELECT MAX(a2.id) FROM radar_assessments a2 WHERE a2.tech_slug = t.tech_slug)"
            " WHERE t.tech_slug = ?",
            (tech_slug,),
        ).fetchone()
    if row is None:
        return None
    return {
        "slug": row["tech_slug"],
        "name": row["name"],
        "direction": row["direction"],
        "sub_direction": row["sub_direction"],
        "url": row["url"],
        "summary": row["summary"],
        "summary_zh": row["summary_zh"] or "",
        "verdict": row["verdict"] or "",
    }


# --- r100 RAG 检索域（共享语料，无 user_id —— 与 questions 同口径）-----------------

_RAG_STATE_KEY = "current"

#: 无 pgvector 时的降级上限：全量取回后 Python 余弦排序的行数。
#: 1284 题 + 教程小节的量级（≈2k 行 × 256 维 ≈ 4MB）远在限内；超限即截断并让
#: 服务层在 notice 里说明，不让「索引比预期大」悄悄变成 OOM。
_RAG_FALLBACK_SCAN_LIMIT = 20000


def rag_state_get() -> dict[str, Any] | None:
    """当前索引快照：`None` = 尚未建过索引（调用方据此给出「请先重建索引」提示）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT embedder, dim, chunk_count, built_at FROM rag_index_state "
            "WHERE key = ?",
            (_RAG_STATE_KEY,),
        ).fetchone()
    if row is None:
        return None
    return {
        "embedder": str(row["embedder"]),
        "dim": int(row["dim"]),
        "chunk_count": int(row["chunk_count"]),
        "built_at": str(row["built_at"]),
    }


def rag_state_put(embedder: str, dim: int, chunk_count: int, built_at: str) -> None:
    """单行 upsert（key='current'）：索引重建完成时原子更新快照。"""
    with connection() as conn:
        conn.execute(
            "INSERT INTO rag_index_state (key, embedder, dim, chunk_count, built_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET embedder = excluded.embedder, "
            "dim = excluded.dim, chunk_count = excluded.chunk_count, "
            "built_at = excluded.built_at",
            (_RAG_STATE_KEY, embedder, dim, chunk_count, built_at),
        )


def rag_chunk_counts() -> dict[str, int]:
    """按 kind 分组的 chunk 计数（含 total）；空索引返回全零。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT kind, count(*) AS n FROM rag_chunks GROUP BY kind"
        ).fetchall()
    counts = {str(row["kind"]): int(row["n"]) for row in rows}
    counts["total"] = sum(counts.values())
    return counts


def _rag_embedding_value(vec: list[float]) -> Any:
    """pgvector 的文本字面量形态（`'[0.1,0.2]'::vector`）；array 模式由调用方直接传 list。

    psycopg3 没有内置 vector 适配器，pgvector 官方建议未装其 python 包时用字符串字面量 +
    `::vector` 强转——这里是唯一一处做这个转换的地方。
    """
    return "[" + ",".join(format(value, ".6g") for value in vec) + "]"


def rag_write_chunks(
    rows: Sequence[dict[str, Any]], *, mode: str, replace_kind: str | None = None
) -> int:
    """写入 chunk 行（含 embedding）。

    - `replace_kind` 非空：先整段 `DELETE kind = ?` 再插入（重建语义：题库索引以
      「全量替换」保证与题库一致，不做增量 diff——diff 的正确性依赖题库主键永不复用，
      而 `adopt` / `question_merge` 都会改行，全量替换是最稳的口径）；
    - `mode` 来自 `db.rag_embedding_mode()`：'pgvector' 走 `::vector` 字面量，
      'array' 直接传 Python list（psycopg 自动适配 double precision[]）；
    - 同一事务内完成删 + 插（`connection()` 退出即 commit），失败整段回滚，
      不会留下「删了一半的题库索引」。
    """
    if not rows:
        return 0
    if mode == "pgvector":
        sql = (
            "INSERT INTO rag_chunks (id, kind, ref_id, section_id, title, content, "
            "content_sha, embedder, created_at, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?::vector) "
            "ON CONFLICT(kind, ref_id, section_id) DO UPDATE SET "
            "title = excluded.title, content = excluded.content, "
            "content_sha = excluded.content_sha, embedder = excluded.embedder, "
            "created_at = excluded.created_at, embedding = excluded.embedding"
        )
        params = [
            (
                row["id"], row["kind"], row["ref_id"], row["section_id"], row["title"],
                row["content"], row["content_sha"], row["embedder"], row["created_at"],
                _rag_embedding_value(row["embedding"]),
            )
            for row in rows
        ]
    else:
        sql = (
            "INSERT INTO rag_chunks (id, kind, ref_id, section_id, title, content, "
            "content_sha, embedder, created_at, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(kind, ref_id, section_id) DO UPDATE SET "
            "title = excluded.title, content = excluded.content, "
            "content_sha = excluded.content_sha, embedder = excluded.embedder, "
            "created_at = excluded.created_at, embedding = excluded.embedding"
        )
        params = [
            (
                row["id"], row["kind"], row["ref_id"], row["section_id"], row["title"],
                row["content"], row["content_sha"], row["embedder"], row["created_at"],
                list(row["embedding"]),
            )
            for row in rows
        ]
    with connection() as conn:
        if replace_kind:
            conn.execute("DELETE FROM rag_chunks WHERE kind = ?", (replace_kind,))
        conn.executemany(sql, params)
    return len(rows)


def rag_vector_search(
    query_vec: list[float],
    *,
    embedder: str,
    top_k: int,
    mode: str,
    kinds: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """向量 top-K（pgvector 形态）：`<=>` 余弦距离在索引内算，score = 1 - distance。

    行按距离升序即相似度降序；`embedder` 过滤保证「换 embedding 模型后旧向量不混排」
    （不同模型的向量空间不可比，混排结果是噪声）。

    **`kinds` 必须在 SQL 里过滤**：先取全局 top-K 再按 kind 筛，会把「只搜教程」变成
    「教程得先挤进全局前 K」——实测「事件循环和微任务」全局 top-12 里没有教程，
    过滤后直接空结果。过滤放进 WHERE 才能保证该 kind 内部真正取 top-K。
    """
    if mode == "pgvector" and active_backend() == "sqlite":
        mode = "array"
    literal = _rag_embedding_value(query_vec)
    filters = ""
    params: list[Any] = []
    if kinds:
        filters = " AND kind IN (" + ", ".join("?" for _ in kinds) + ")"
        params.extend(kinds)
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, kind, ref_id, section_id, title, content, "
            "1 - (embedding <=> ?::vector) AS score "
            "FROM rag_chunks WHERE embedder = ?" + filters
            + " ORDER BY embedding <=> ?::vector LIMIT ?",
            [literal, embedder, *params, literal, int(top_k)],
        ).fetchall()
    return [dict(row) for row in rows]


def rag_array_scan(
    *,
    embedder: str,
    limit: int = _RAG_FALLBACK_SCAN_LIMIT,
    kinds: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """降级形态：全量取回向量（Python 余弦在服务层算）。行数上限写死，超限截断。

    `kinds` 同样在这一层过滤：先筛再算余弦，避免「候选被别的 kind 占满」。
    """
    filters = ""
    params: list[Any] = [embedder]
    if kinds:
        filters = " AND kind IN (" + ", ".join("?" for _ in kinds) + ")"
        params.extend(kinds)
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, kind, ref_id, section_id, title, content, embedding "
            "FROM rag_chunks WHERE embedder = ?" + filters + " LIMIT ?",
            [*params, int(limit)],
        ).fetchall()
    return [dict(row) for row in rows]


def rag_lexical_search(
    needle: str, *, top_k: int, kinds: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    """关键词腿：chunk 正文 / 标题的 ILIKE 子串匹配（pg_trgm GIN 加速）。

    只给 RRF 融合供料，不做 count(*) 与分页——两条腿各自 top-K，融合后再统一排序。
    """
    like = "%" + needle + "%"
    filters = ""
    params: list[Any] = []
    if kinds:
        filters = " AND kind IN (" + ", ".join("?" for _ in kinds) + ")"
        params.extend(kinds)
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, kind, ref_id, section_id, title, content FROM rag_chunks "
            "WHERE (content ILIKE ? OR title ILIKE ?)" + filters + " "
            "ORDER BY id LIMIT ?",
            [like, like, *params, int(top_k)],
        ).fetchall()
    return [dict(row) for row in rows]


def rag_fetch_chunks(chunk_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """按 id 批量取 chunk（引用回显用）；不存在的 id 静默缺失（白名单校验在服务层）。"""
    if not chunk_ids:
        return {}
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, kind, ref_id, section_id, title, content FROM rag_chunks "
            "WHERE id IN (" + ", ".join("?" for _ in chunk_ids) + ")",
            list(chunk_ids),
        ).fetchall()
    return {str(row["id"]): dict(row) for row in rows}


def rag_cosine(left: list[float], right: list[float]) -> float:
    """余弦相似度（零向量防护：任一侧范数为 0 时返回 0，不产生除零）。"""
    if len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm > 0 else 0.0


def rag_embedder_breakdown() -> dict[str, int]:
    """按 embedder 名分组的 chunk 计数：status 用来判「索引与当前 embedding 配置是否一致」。

    语义：`resolve_embedder()` 换模型后，旧 embedder 名下仍挂着旧向量——不同向量空间
    不可比，检索层会按当前 embedder 过滤（等于旧向量静默退出检索），status 据此亮
    `stale=true` 提示「请重建索引」，而不是让用户以为索引还是全量生效的。
    """
    with connection() as conn:
        rows = conn.execute(
            "SELECT embedder, count(*) AS n FROM rag_chunks GROUP BY embedder"
        ).fetchall()
    return {str(row["embedder"]): int(row["n"]) for row in rows}


def evidence_data_scale() -> dict[str, int]:
    """r100 工程证据中心的数据规模快照：一次往返取全组计数（零 AI、零评分）。

    口径：业务表按当前账号隔离计数（与读写隔离口径一致）；`questions` 是共享题库
    （全量）；`ai_calls` 是本账号的模型调用元数据行数。只报事实，不做任何质量判断。
    """
    with connection() as conn:
        row = conn.execute(
            "SELECT "
            "(SELECT count(*) FROM questions) AS questions, "
            "(SELECT count(*) FROM question_attempts WHERE user_id = ?) AS attempts, "
            "(SELECT count(*) FROM runs WHERE user_id = ? AND kind = 'interview') AS interview_runs, "
            "(SELECT count(*) FROM runs WHERE user_id = ? AND kind = 'exam') AS exam_runs, "
            "(SELECT count(*) FROM documents WHERE user_id = ?) AS documents, "
            "(SELECT count(*) FROM profiles WHERE user_id = ?) AS profiles, "
            "(SELECT count(*) FROM reports WHERE user_id = ?) AS reports, "
            "(SELECT count(*) FROM ai_call_logs WHERE user_id = ?) AS ai_calls",
            [_uid()] * 7,
        ).fetchone()
    return {
        "questions": int(row["questions"]),
        "attempts": int(row["attempts"]),
        "interview_runs": int(row["interview_runs"]),
        "exam_runs": int(row["exam_runs"]),
        "documents": int(row["documents"]),
        "profiles": int(row["profiles"]),
        "reports": int(row["reports"]),
        "ai_calls": int(row["ai_calls"]),
    }


# --- r100 B4 教练 Agent 编排轨迹（按 user_id 隔离，只追加不改写）--------------------

def save_coach_run(
    run_id: str,
    *,
    question: str,
    goal: str,
    status: str,
    steps: list[dict[str, Any]],
    answer: str,
    citations: list[dict[str, Any]],
) -> None:
    """落一次编排轨迹：steps / citations 以 JSON 文本存，读侧由 pydantic 校验。"""
    with connection() as conn:
        conn.execute(
            "INSERT INTO coach_runs (id, user_id, question, goal, status, steps, answer,"
            " citations, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                _uid(),
                question,
                goal,
                status,
                json.dumps(steps, ensure_ascii=False),
                answer,
                json.dumps(citations, ensure_ascii=False),
                _now(),
            ),
        )


def coach_run_row(run_id: str) -> dict[str, Any] | None:
    """按 id 取一条轨迹（跨用户按 id 取一律 404 的口径由 `user_id` 条件保证）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, question, goal, status, steps, answer, citations, created_at "
            "FROM coach_runs WHERE id = ? AND user_id = ?",
            (run_id, _uid()),
        ).fetchone()
    return _coach_run_dict(row) if row is not None else None


def list_coach_runs(limit: int = 20) -> list[dict[str, Any]]:
    """最近若干次编排（倒序）：列表只回元信息，轨迹明细按 id 单取。"""
    size = max(1, min(int(limit), 100))
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, question, goal, status, steps, answer, citations, created_at "
            "FROM coach_runs WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (_uid(), size),
        ).fetchall()
    return [_coach_run_dict(row) for row in rows]


def _coach_run_dict(row: Any) -> dict[str, Any]:
    """行 → dict（JSON 列解码；坏值退化为空，不让一条脏行打挂列表）。"""
    return {
        "id": str(row["id"]),
        "question": str(row["question"]),
        "goal": str(row["goal"] or ""),
        "status": str(row["status"]),
        "steps": _json_list(row["steps"]),
        "answer": str(row["answer"] or ""),
        "citations": _json_list(row["citations"]),
        "created_at": str(row["created_at"]),
    }


# --- r103 召回反馈（点赞 / 点踩）：个人排序信号 + 全局聚合看板 -------------------

# --- r125 镜试复盘卡（反向面试）：一题一条完整复盘，按 user_id 隔离 ----------------
#: 与 runs / question_attempts 完全分离：不创建面试场次、不生成成绩、不写成长时间线。


def save_mirror_card(
    card_id: str,
    *,
    resume_id: str,
    file_name: str,
    question: str,
    payload: dict[str, Any],
    source: str,
) -> None:
    """落一条镜试复盘。`payload` 是已过校验的完整结构（pydantic dump），JSON 文本存储。"""
    with connection() as conn:
        conn.execute(
            "INSERT INTO mirror_cards (id, user_id, resume_id, file_name, question,"
            " payload, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                card_id,
                _uid(),
                resume_id,
                file_name,
                question,
                json.dumps(payload, ensure_ascii=False),
                source,
                _now(),
            ),
        )


def mirror_card_row(card_id: str) -> dict[str, Any] | None:
    """按 id 取一条复盘（`user_id` 条件保证跨用户取一律 404）。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, resume_id, file_name, question, payload, source, created_at "
            "FROM mirror_cards WHERE id = ? AND user_id = ?",
            (card_id, _uid()),
        ).fetchone()
    return _mirror_card_dict(row) if row is not None else None


def list_mirror_cards(limit: int = 50) -> list[dict[str, Any]]:
    """当前账号最近若干条复盘（倒序，含完整 payload，前端刷新后直接恢复）。"""
    size = max(1, min(int(limit), 200))
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, resume_id, file_name, question, payload, source, created_at "
            "FROM mirror_cards WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (_uid(), size),
        ).fetchall()
    return [_mirror_card_dict(row) for row in rows]


def _mirror_card_dict(row: Any) -> dict[str, Any]:
    """行 → dict：payload 坏值退化为空结构，不让一条脏行打挂整个列表。"""
    try:
        payload = json.loads(str(row["payload"]))
        if not isinstance(payload, dict):
            payload = {}
    except (ValueError, TypeError):
        payload = {}
    return {
        "id": str(row["id"]),
        "resume_id": str(row["resume_id"]),
        "file_name": str(row["file_name"] or ""),
        "question": str(row["question"]),
        "payload": payload,
        "source": str(row["source"] or "custom"),
        "created_at": str(row["created_at"]),
    }


def rag_feedback_upsert(
    *, query: str, chunk_id: str, verdict: str, surface: str
) -> dict[str, Any]:
    """记一票（同用户同 query 同 chunk 只留最新一票）：返回该 chunk 的当前票数。

    `(user_id, query, chunk_id)` 唯一 + `ON CONFLICT DO UPDATE` = 「换投票」而不是
    「重复计票」——用户先点踩后改点赞，库里只应剩一票。
    """
    with connection() as conn:
        conn.execute(
            "INSERT INTO rag_feedback (id, user_id, query, chunk_id, verdict, surface,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, query, chunk_id) DO UPDATE SET verdict = excluded.verdict,"
            " surface = excluded.surface, created_at = excluded.created_at",
            (
                uuid.uuid4().hex,
                _uid(),
                query,
                chunk_id,
                verdict,
                surface,
                _now(),
            ),
        )
        row = conn.execute(
            "SELECT count(*) FILTER (WHERE verdict = 'up') AS up,"
            " count(*) FILTER (WHERE verdict = 'down') AS down "
            "FROM rag_feedback WHERE chunk_id = ?",
            (chunk_id,),
        ).fetchone()
    up = int(row["up"] or 0)
    down = int(row["down"] or 0)
    return {"chunk_id": chunk_id, "up": up, "down": down, "net": up - down}


def rag_feedback_weights(query: str, chunk_ids: Sequence[str]) -> dict[str, int]:
    """当前用户对**这条 query** 的净票（up=+1 / down=-1），只返回有票的 chunk。

    排序只认用户自己的票：同一 chunk 在别人那里被点踩不该影响你的结果；
    全局票数只用于看板与评测挖掘（`rag_feedback_summary`）。
    """
    if not chunk_ids:
        return {}
    ids = list(dict.fromkeys(str(item) for item in chunk_ids))
    with connection() as conn:
        rows = conn.execute(
            "SELECT chunk_id, sum(CASE WHEN verdict = 'up' THEN 1 ELSE -1 END) AS net "
            "FROM rag_feedback WHERE user_id = ? AND query = ? "
            "AND chunk_id IN (" + ", ".join("?" for _ in ids) + ") "
            "GROUP BY chunk_id",
            [_uid(), query, *ids],
        ).fetchall()
    return {str(row["chunk_id"]): int(row["net"] or 0) for row in rows}


def rag_feedback_summary(limit: int = 10) -> dict[str, Any]:
    """全站反馈看板：总票数 + 被踩最多的 chunk（带标题，供运营/评测挖掘）。"""
    size = max(1, min(int(limit), 50))
    with connection() as conn:
        totals = conn.execute(
            "SELECT count(*) FILTER (WHERE verdict = 'up') AS up,"
            " count(*) FILTER (WHERE verdict = 'down') AS down,"
            " count(DISTINCT query) AS queries "
            "FROM rag_feedback"
        ).fetchone()
        rows = conn.execute(
            "SELECT f.chunk_id, c.title, c.kind, substr(c.content, 1, 120) AS snippet,"
            " count(*) FILTER (WHERE f.verdict = 'down') AS downs,"
            " count(*) FILTER (WHERE f.verdict = 'up') AS ups "
            "FROM rag_feedback f LEFT JOIN rag_chunks c ON c.id = f.chunk_id "
            "GROUP BY f.chunk_id, c.title, c.kind, substr(c.content, 1, 120) "
            "HAVING count(*) FILTER (WHERE f.verdict = 'down') > 0 "
            "ORDER BY downs DESC, f.chunk_id LIMIT ?",
            (size,),
        ).fetchall()
    up = int(totals["up"] or 0)
    down = int(totals["down"] or 0)
    return {
        "up": up,
        "down": down,
        "net": up - down,
        "queries": int(totals["queries"] or 0),
        "top_downvoted": [
            {
                "chunk_id": str(row["chunk_id"]),
                "title": str(row["title"] or ""),
                "snippet": str(row["snippet"] or ""),
                "kind": str(row["kind"] or ""),
                "ups": int(row["ups"] or 0),
                "downs": int(row["downs"] or 0),
            }
            for row in rows
        ],
    }


def public_table_count() -> int:
    """public schema 下的表数（工程证据中心用）：DDL 演进的直接证据，只读。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM pg_tables WHERE schemaname = 'public'"
        ).fetchone()
    return int(row["n"])


# --- r129 历史记录删除（单条移出 / 清空）---------------------------------------
#
# 口径（与各模块语义对齐，见 AGENTS.md r129）：
# - 镜试复盘：纯旁路数据，单条 / 全清都直接删，不牵连任何业务表。
# - 测评场次（runs）：删 run 的同时**同一事务**级联删成长时间线事件与该场次作答事件
#   ——统计 / 错题本 / 时间线都由这三张表派生，只删 run 会留下「幽灵错题 / 孤儿时间线」。
#   `kinds` 白名单防误删（runs 表是共享承载，镜试等旁路数据没有 run 行）。
# - 错题本「移出」：**不动作答事件**（练习统计与熟练度口径不变），只记一条移出标记；
#   之后再答错是新事实，会重新进错题本（dismissed_at 只掩盖不晚于它的错）。
# - 简历版本：正文是最敏感的个人数据，删版本必须级联清画像 / 画像任务 / 简历时间线事件；
#   历史成绩是快照、保留（各投影处对画像缺失已容忍）。


def delete_mirror_card(card_id: str) -> int:
    """删掉一条镜试复盘（id + 账号双条件），返回删除条数（0 = 不存在或别人的）。"""
    with connection() as conn:
        cursor = conn.execute(
            "DELETE FROM mirror_cards WHERE id = ? AND user_id = ?", (card_id, _uid())
        )
        return max(cursor.rowcount, 0)


def delete_mirror_cards() -> int:
    """清空本账号全部镜试复盘，返回删除条数（简历 / 画像等业务数据不动）。"""
    with connection() as conn:
        cursor = conn.execute("DELETE FROM mirror_cards WHERE user_id = ?", (_uid(),))
        return max(cursor.rowcount, 0)


def delete_run(run_id: str, *, kinds: Sequence[str]) -> int:
    """删一场测评并级联清时间线与作答事件；返回 1 = 已删，0 = 不存在 / 不在白名单。"""
    placeholders = ", ".join("?" for _ in kinds)
    with connection() as conn:
        cursor = conn.execute(
            f"DELETE FROM runs WHERE id = ? AND user_id = ? AND kind IN ({placeholders})",
            (run_id, _uid(), *kinds),
        )
        if cursor.rowcount == 0:
            return 0
        conn.execute(
            "DELETE FROM timeline_events WHERE user_id = ? AND ref_id = ? "
            "AND type IN ('interview', 'exam')",
            (_uid(), run_id),
        )
        conn.execute(
            "DELETE FROM question_attempts WHERE user_id = ? AND run_id = ?",
            (_uid(), run_id),
        )
        return 1


def wrong_dismissal_map() -> dict[str, str]:
    """`question_id → dismissed_at`：错题本与统计据此掩盖「明知仍错但已移出」的题。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT question_id, dismissed_at FROM wrong_book_dismissals WHERE user_id = ?",
            (_uid(),),
        ).fetchall()
    return {str(row["question_id"]): str(row["dismissed_at"]) for row in rows}


def dismiss_wrong_question(question_id: str) -> None:
    """记「移出错题本」；重复移出＝刷新时间戳（唯一键 upsert）。"""
    with connection() as conn:
        conn.execute(
            "INSERT INTO wrong_book_dismissals (user_id, question_id, dismissed_at) "
            "VALUES (?, ?, ?) ON CONFLICT(user_id, question_id) "
            "DO UPDATE SET dismissed_at = excluded.dismissed_at",
            (_uid(), question_id, _now()),
        )


def delete_document(document_id: str) -> int:
    """删一份简历版本并级联清画像 / 画像任务 / 简历时间线；返回是否删到了简历（1/0）。

    0 = 简历不存在或不属于当前用户（路由层据此 404）。**不能**用「删掉几条画像」
    反推简历是否存在：还没生成画像的简历同样删除成功，返回 0 会被误报成 404。
    """
    with connection() as conn:
        cursor = conn.execute(
            "DELETE FROM documents WHERE id = ? AND user_id = ?", (document_id, _uid())
        )
        if cursor.rowcount == 0:
            return 0
        conn.execute(
            "DELETE FROM profiles WHERE user_id = ? AND document_id = ?",
            (_uid(), document_id),
        )
        conn.execute(
            "DELETE FROM profile_jobs WHERE user_id = ? AND document_id = ?",
            (_uid(), document_id),
        )
        conn.execute(
            "DELETE FROM timeline_events WHERE user_id = ? AND type = 'resume' AND ref_id = ?",
            (_uid(), document_id),
        )
    _invalidate_profiles()
    return 1


def question_chunk_rows() -> list[dict[str, Any]]:
    """题库 chunk 的取数入口（索引重建用）：只取检索需要的列，`answer` 永不外出。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, direction, sub_direction, prompt, explanation FROM questions "
            "ORDER BY id"
        ).fetchall()
    return [dict(row) for row in rows]


NL2SQL_STATUSES = frozenset({"ok", "rejected", "failed"})


@dataclass(frozen=True)
class Nl2SqlView:
    """一个可被自然语言查询的逻辑视图（r152）。

    **为什么定义在 repository 而不是 `services/nl2sql.py`**：工程门禁
    `test_sql_only_through_repository` 要求 `app/` 下除 `repository.py` / `db.py` 外
    不得出现 SQL 字面量，而这里每一条都是 SELECT。把定义留在这里，门禁不用放宽，
    「SQL 只有一个出口」的约定也继续成立。

    说明与 SQL 放在同一个对象里是刻意的：分头维护时改了一边忘另一边，模型就会
    对着不存在的列写查询，报错很难归因。一处定义保证不漂移。
    """

    #: 逻辑名（模型在 SQL 里用这个名字，也是 `check_sql` 白名单的唯一来源）。
    name: str
    #: 一句话用途，进提示词。
    summary: str
    #: 列清单（`列名 类型：含义`），进提示词。
    columns: str
    #: 物理查询，**必须且只包含一个 `?`**（user_id 占位符）。
    sql: str


NL2SQL_VIEWS: dict[str, Nl2SqlView] = {
    "my_attempts": Nl2SqlView(
        name="my_attempts",
        summary="我的每一次客观题作答（练习与笔试都在这里，source 区分）",
        columns=(
            "attempt_id 文本：作答记录 id；question_id 文本：题目 id；"
            "run_id 文本：所属场次（练习是 practice:<会话>）；"
            "correct 整数：1 答对 / 0 答错；answered_at 时间；source 文本：exam 或 practice；"
            "direction 文本：方向；sub_direction 文本：二级方向；"
            "question_kind 文本：single/multiple/judge；difficulty 文本：basic/intermediate/challenge；"
            "essentiality 文本：must_know/advanced/nice_to_know；language 文本：语言；"
            "prompt 文本：题干"
        ),
        sql=(
            "SELECT qa.id AS attempt_id, qa.question_id, qa.run_id, qa.correct, "
            "qa.answered_at, qa.source, q.direction, q.sub_direction, "
            "q.kind AS question_kind, q.difficulty, q.essentiality, q.language, q.prompt "
            "FROM question_attempts qa LEFT JOIN questions q ON q.id = qa.question_id "
            "WHERE qa.user_id = ?"
        ),
    ),
    "my_runs": Nl2SqlView(
        name="my_runs",
        summary="我的面试 / 笔试场次",
        columns=(
            "run_id 文本：场次 id；kind 文本：interview 或 exam；"
            "status 文本：running 或 completed；created_at 时间：开始时间"
        ),
        sql="SELECT r.id AS run_id, r.kind, r.status, r.created_at FROM runs r WHERE r.user_id = ?",
    ),
    "my_reports": Nl2SqlView(
        name="my_reports",
        summary="我的诊断报告（只有生成时间，明细在报告页）",
        columns="report_id 文本：报告 id；created_at 时间：生成时间",
        sql="SELECT id AS report_id, created_at FROM reports WHERE user_id = ?",
    ),
    "my_timeline": Nl2SqlView(
        name="my_timeline",
        summary="我的成长时间线事件",
        columns="type 文本：事件类型；ref_id 文本：对应对象 id；occurred_at 时间：发生时间",
        sql="SELECT type, ref_id, occurred_at FROM timeline_events WHERE user_id = ?",
    ),
    "my_learn_chapters": Nl2SqlView(
        name="my_learn_chapters",
        summary="我的教程阅读 / 收听进度（一章一行）",
        columns="chapter_id 文本：章节 id；updated_at 整数：最后更新毫秒时间戳",
        sql="SELECT chapter_id, updated_at FROM learn_chapters WHERE user_id = ?",
    ),
    "my_mirror_cards": Nl2SqlView(
        name="my_mirror_cards",
        summary="我的镜试复盘卡（反向面试，独立于面试场次）",
        columns=(
            "card_id 文本：卡片 id；question 文本：我问的问题；"
            "source 文本：custom 等；created_at 时间：创建时间"
        ),
        sql=(
            "SELECT id AS card_id, question, source, created_at "
            "FROM mirror_cards WHERE user_id = ?"
        ),
    ),
    "my_coach_runs": Nl2SqlView(
        name="my_coach_runs",
        summary="我的教练问答记录",
        columns=(
            "coach_id 文本：记录 id；question 文本：我问的问题；"
            "status 文本：状态；created_at 时间"
        ),
        sql=(
            "SELECT id AS coach_id, question, status, created_at "
            "FROM coach_runs WHERE user_id = ?"
        ),
    ),
}

#: 执行前的外层包裹：截断行数由服务端说了算，模型自己写 `LIMIT 9999` 也不算数。
#: 子查询整体在括号内，所以 `?` 的相对顺序不变，参数可以原样传下去。
NL2SQL_WRAP = "SELECT * FROM ({sql}) AS _nl2sql_sub LIMIT {limit}"

#: 提示词里的 few-shot：给一条真实形状的示例比给一段规则更容易让模型输出可用 SQL。
NL2SQL_FEW_SHOT = (
    '{"sql": "SELECT direction, count(*) AS total, sum(correct) AS ok '
    'FROM my_attempts GROUP BY direction ORDER BY total DESC", '
    '"explain": "按方向统计题数与答对数"}'
)



def insert_nl2sql_query(
    *,
    question: str,
    draft_sql: str,
    sql_text: str,
    status: str,
    reject_reason: str = "",
    row_count: int = 0,
    elapsed_ms: int = 0,
) -> str:
    """记一条 nl2sql 审计（r152）。返回审计 id。

    `status` 只接受闭集里的三态（`ok` / `rejected` / `failed`）：写进库的状态如果拼错，
    后续按状态聚合的排查会静默漏数据，所以在入口就夹住而不是「先写进去再说」。
    `question` 原样存——它是排查误拒的唯一线索，敏感度与 `coach_runs.question` 同级。
    """
    normalized = status if status in NL2SQL_STATUSES else "failed"
    audit_id = str(uuid.uuid4())
    with connection() as conn:
        conn.execute(
            "INSERT INTO nl2sql_queries (id, user_id, question, draft_sql, sql_text, "
            "status, reject_reason, row_count, elapsed_ms, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                audit_id,
                _uid(),
                question,
                draft_sql,
                sql_text,
                normalized,
                reject_reason,
                max(0, int(row_count)),
                max(0, int(elapsed_ms)),
                _now(),
            ),
        )
    return audit_id

def insert_nf_task_event(
    *,
    task_id: str,
    event: str,
    status: str,
    kb_id: str = "",
    doc_id: str = "",
    file_name: str = "",
    error: str = "",
    metadata: Mapping[str, Any] | None = None,
    completed_at: str = "",
) -> bool:
    """幂等写入 NexusFlow `task.completed`；返回 True 表示首次接收。

    `task_id` 是契约里的幂等键：Webhook 重试、死信重放都只会命中第一份，
    不会重复触发下游副作用。`status` 由调用方先按闭集校验。
    """
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO nf_task_events (task_id, event, kb_id, doc_id, file_name, "
            "status, error, metadata, completed_at, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
              "ON CONFLICT (task_id) DO UPDATE SET "
              "event = excluded.event, kb_id = excluded.kb_id, "
              "doc_id = excluded.doc_id, file_name = excluded.file_name, "
              "status = excluded.status, error = excluded.error, "
              "metadata = excluded.metadata, completed_at = excluded.completed_at, "
              "received_at = excluded.received_at "
              "WHERE nf_task_events.status <> 'succeeded' "
              "AND excluded.status = 'succeeded'",
            (
                task_id,
                event,
                kb_id,
                doc_id,
                file_name,
                status,
                error,
                json.dumps(dict(metadata or {}), ensure_ascii=False),
                completed_at,
                _now(),
            ),
        )
        return bool(cursor.rowcount)


def get_nf_task_event(task_id: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT task_id, event, kb_id, doc_id, file_name, status, error, "
            "metadata, completed_at, received_at FROM nf_task_events WHERE task_id = ?",
            (task_id,),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    try:
        item["metadata"] = json.loads(item.get("metadata") or "{}")
    except (TypeError, ValueError):
        item["metadata"] = {}
    return item


def save_nf_resume_task(resume_id: str, user_id: str, task_id: str, kb_id: str = "") -> None:
    """记录简历与其 NexusFlow 解析任务的映射（重复上传同一 resume_id 时覆盖）。"""
    with connection() as conn:
        conn.execute(
            "INSERT INTO nf_resume_tasks (resume_id, user_id, task_id, kb_id, created_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (resume_id) DO UPDATE SET user_id = excluded.user_id, "
            "task_id = excluded.task_id, kb_id = excluded.kb_id, created_at = excluded.created_at",
            (resume_id, user_id, task_id, kb_id, _now()),
        )


def get_nf_resume_task(resume_id: str) -> dict[str, Any] | None:
    """读取简历的解析任务映射；未同步到 NexusFlow 时返回 None。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT resume_id, user_id, task_id, kb_id, created_at FROM nf_resume_tasks "
            "WHERE resume_id = ?",
            (resume_id,),
        ).fetchone()
    return dict(row) if row is not None else None
