"""简历上传（AC-1）+ 简历润色两端点（r3 AC-8/9/11/12）：校验 → 抽取 → 入库 → 元信息。

润色端点只做三件事：取正文 → 解析 `target_role`（body 优先、缺省取画像，**只用于本次调用**）→
调 `services/resume_polish` 组装响应。提示词、模型名、反幻觉校验、成稿拼装全部在 service，
本层零提示词、零出网客户端，也不写任何 SQL（`repository` 是唯一出口）。
"""

import asyncio
import hashlib
import logging
import time
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile

from app.core import nf_auth, repository
from app.core.config import get_settings
from app.core.context import (
    get_current_user_id,
    set_access_token,
    set_current_user_id,
)
from app.core.errors import (
    AI_UNAVAILABLE,
    AUTH_REQUIRED,
    CAPABILITY_UNAVAILABLE,
    EMPTY_FILE,
    INTERNAL_ERROR,
    NEXUSFLOW_UNAVAILABLE,
    NOT_FOUND,
    VALIDATION_ERROR,
    AppError,
)
from app.deps import CurrentUser, current_user
from app.schemas import (
    PolishFullRequest,
    PolishFullResponse,
    PolishRequest,
    PolishResponse,
    PolishSaveVersionRequest,
    PolishSaveVersionResponse,
    Profile,
    ResumeIndexStatus,
    ResumeJobStarted,
    ResumeJobStatus,
    ResumeMeta,
    ResumeVersionDetail,
    ResumeVersionSummary,
)
from app.services import nexusflow
from app.services.ai import user_ai
from app.services.ai.ai import AIClient
from app.services.resume import image_resume, resume_polish, versions as resume_versions
from app.services.resume.parser import ensure_upload_size, max_upload_bytes, parse_resume

router = APIRouter(prefix="/api/resumes", tags=["resume"], dependencies=[Depends(current_user)])
#: r42 任务查询端点独立前缀：读写都在本文件，但不属于「上传简历」这组资源路径。
jobs_router = APIRouter(
    prefix="/api/resume-jobs", tags=["resume"], dependencies=[Depends(current_user)]
)

logger = logging.getLogger("app.resume_job")

#: 临时目标岗位的长度上限（超过按参数不合法拒绝，避免把超长串带进提示词）。
MAX_TARGET_ROLE_CHARS = 40


async def _index_resume_to_nexusflow(
    access_token: str,
    file_name: str,
    raw: bytes,
    meta: ResumeMeta,
    content_type: str,
) -> tuple[str, str]:
    """把简历同步到 NexusFlow 的个人知识库 `kb_user_<user_id>`。

    只在 `NEXUSFLOW_ENABLED=true` 时由调用方触发；开关关闭时不会建立任何连接。
    个人库由后厂首次创建并授予本人 kb:admin，简历以 `metadata.source_type=resume`
    入库，供后续证据卡片按 resume_id 回溯。

    `access_token` 由调用方在请求/任务上下文里取好：后台识别任务不能依赖
    Request 生命周期，但仍必须透传学员 JWT，不能拿服务身份越权写个人库。

    返回 `(task_id, kb_id)`：调用方据此落「简历 → 解析任务」映射，
    后续用 `task.completed` 或 `/v1/tasks/:id` 查询入库状态。
    """
    access = (access_token or "").strip()
    if not access:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    kb = await nexusflow.ensure_personal_kb(access, get_current_user_id())
    kb_id = str(kb.get("id") or "")
    if not kb_id:
        raise nexusflow.unavailable()
    uploaded = await nexusflow.upload_file(
        access,
        kb_id,
        file_name,
        raw,
        metadata={
            "source_type": "resume",
            "resume_id": meta.resume_id,
            "provenance": "self",
        },
        content_type=content_type or "application/octet-stream",
    )
    return str(uploaded.get("task_id") or ""), kb_id


@router.post("", response_model=ResumeMeta, summary="上传简历并抽取正文（PDF / DOCX / TXT）")
async def upload_resume(
    request: Request,
    file: Annotated[UploadFile, File(description="简历文件（PDF / DOCX / TXT，体积上限可配置）")],
) -> ResumeMeta:
    # 只多读 1 字节用于「是否超限」判断；体积校验的唯一出口在 services.parser。
    raw = await file.read(max_upload_bytes() + 1)
    parsed = parse_resume(file.filename or "", raw)
    resume_id = uuid.uuid4().hex
    file_name = file.filename or "resume"
    suffix = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    source_type: Literal["pdf", "docx", "txt"] = (
        "docx" if suffix == "docx" else "txt" if suffix == "txt" else "pdf"
    )
    meta = ResumeMeta(
        resume_id=resume_id,
        file_name=file_name,
        chars=parsed.chars,
        sections=parsed.sections,
        source_type=source_type,
    )
    repository.insert_document(
        meta,
        parsed.text,
        mime=file.content_type or "application/octet-stream",
    )
    if get_settings().nexusflow_enabled:
        task_id, kb_id = await _index_resume_to_nexusflow(
            nf_auth.token_from_request(request),
            file_name,
            raw,
            meta,
            file.content_type or "",
        )
        if task_id:
            repository.save_nf_resume_task(
                resume_id, get_current_user_id(), task_id, kb_id
            )
    return meta


#: NexusFlow 任务状态（大写状态机）→ 对外闭集；`task.completed` 用小写 succeeded/failed。
_NF_TASK_STATUS: dict[str, Literal["queued", "processing", "succeeded", "failed"]] = {
    "pending": "queued",
    "fetched": "queued",
    "parsing": "processing",
    "parsed": "processing",
    "chunked": "processing",
    "embedded": "processing",
    "reindexing": "processing",
    "indexed": "succeeded",
    "completed": "succeeded",
    "succeeded": "succeeded",
    "failed": "failed",
    "error": "failed",
}


def _normalized_task_status(raw: str) -> Literal["queued", "processing", "succeeded", "failed"]:
    return _NF_TASK_STATUS.get(raw.strip().lower(), "processing")


@router.get(
    "/{resume_id}/index-status",
    response_model=ResumeIndexStatus,
    summary="简历在 NexusFlow 个人知识库的解析/入库状态（webhook 优先，轮询兜底）",
)
async def read_resume_index_status(resume_id: str, request: Request) -> ResumeIndexStatus:
    mapping = repository.get_nf_resume_task(resume_id)
    # 映射表不按用户查询，必须显式校验归属，避免枚举他人简历的解析状态。
    if mapping is not None and str(mapping.get("user_id") or "") != get_current_user_id():
        raise AppError(NOT_FOUND, "没有找到这份简历，请重新上传后重试", status=404)
    if mapping is None:
        # 本地没有这份简历才是 404；有简历但没同步到后厂 → 如实返回 not_synced。
        if repository.get_document(resume_id) is None:
            raise AppError(NOT_FOUND, "没有找到这份简历，请重新上传后重试", status=404)
        return ResumeIndexStatus()
    task_id = str(mapping.get("task_id") or "")
    kb_id = str(mapping.get("kb_id") or "")
    event = repository.get_nf_task_event(task_id)
    if event is not None:
        return ResumeIndexStatus(
            synced=True,
            task_id=task_id,
            kb_id=kb_id,
            status=_normalized_task_status(str(event.get("status") or "")),
            error=str(event.get("error") or ""),
            status_source="webhook",
            updated_at=str(event.get("completed_at") or event.get("received_at") or ""),
        )
    settings = get_settings()
    if settings.nexusflow_enabled:
        access = nf_auth.token_from_request(request)
        if access:
            try:
                task = await nexusflow.get_task(access, task_id, kb_id=kb_id)
            except AppError as exc:
                if exc.code in (CAPABILITY_UNAVAILABLE, NEXUSFLOW_UNAVAILABLE):
                    raise
                # 轮询失败不把状态接口打成 5xx：保留「处理中」并回显原因，前端可稍后重试。
                return ResumeIndexStatus(
                    synced=True,
                    task_id=task_id,
                    kb_id=kb_id,
                    status="processing",
                    error=exc.message,
                    status_source="poll",
                )
            raw = str(task.get("status") or "")
            return ResumeIndexStatus(
                synced=True,
                task_id=task_id,
                kb_id=kb_id,
                status="queued" if raw == "" else _normalized_task_status(raw),
                error=str(task.get("error_msg") or ""),
                status_source="poll",
                updated_at=str(task.get("completed_at") or task.get("created_at") or ""),
            )
    return ResumeIndexStatus(
        synced=True, task_id=task_id, kb_id=kb_id, status="processing", status_source="none"
    )


# --- 版本对比（r60）-----------------------------------------------------------


@router.delete(
    "/{resume_id}",
    status_code=204,
    summary="删除一份简历版本（级联删其画像 / 画像任务 / 简历时间线事件，r129）",
)
def delete_version(resume_id: str) -> None:
    """正文是最敏感的个人数据，删版本必须连画像一起清（repository.delete_document）。

    历史测评成绩是快照、保留；若被删的是当前最新画像的来源，latest 画像随之消失，
    各功能自然回到「先上传简历」的门禁态——前端确认框会把这一点说清楚。
    """
    if repository.delete_document(resume_id) == 0:
        raise AppError(NOT_FOUND, "没有找到这份简历，可能已被删除", status=404)


@router.get(
    "",
    response_model=list[ResumeVersionSummary],
    summary="简历版本列表（含该版本最近一次测评成绩）",
)
def list_versions(limit: int = Query(20, ge=1, le=50)) -> list[ResumeVersionSummary]:
    """只读投影：documents 版本元信息 + 该版本已完成测评的最近一次分数（无正文）。"""
    return resume_versions.list_versions(limit)


@router.get(
    "/{resume_id}",
    response_model=ResumeVersionDetail,
    summary="单份简历版本详情（展示元信息 + 画像 + 成绩）",
)
def read_version(resume_id: str) -> ResumeVersionDetail:
    detail = resume_versions.get_version(resume_id)
    if detail is None:
        raise AppError(NOT_FOUND, "没有找到这份简历，请重新上传后重试", status=404)
    return detail


async def _read_images(files: list[UploadFile]) -> tuple[list[bytes], list[str]]:
    """数量 / 体积 / 格式三件校验的唯一出口（同步与异步图片入口共用）。"""
    if not files:
        raise AppError(VALIDATION_ERROR, "请至少上传 1 张图片", status=400)
    if len(files) > image_resume.MAX_IMAGE_COUNT:
        raise AppError(
            VALIDATION_ERROR,
            f"一次最多上传 {image_resume.MAX_IMAGE_COUNT} 张图片",
            status=400,
        )
    limit = max_upload_bytes()
    images: list[bytes] = []
    mimes: list[str] = []
    total = 0
    for upload in files:
        raw = await upload.read(limit + 1)
        if not raw:
            raise AppError(EMPTY_FILE, "图片内容为空，请重新选择", status=400)
        # 单张与合计的体积阈值统一由 services.parser 判断（r43，文案各自不同）。
        ensure_upload_size(len(raw), message="单张图片超过 {mb}MB，请压缩后重试")
        total += len(raw)
        ensure_upload_size(total, message="图片总大小超过 {mb}MB，请减少张数或压缩后重试")
        # HEIC 在这里给专用中文提示（复用 UNSUPPORTED_TYPE，不新增错误码）。
        mimes.append(image_resume.sniff_or_raise(raw))
        images.append(raw)
    return images, mimes


def _image_file_name(files: list[UploadFile]) -> str:
    if len(files) == 1:
        return files[0].filename or "resume.jpg"
    return f"照片简历（{len(files)} 张）"


def _image_text_name(file_name: str) -> str:
    """个人知识库的上传名：图片不在网关白名单里，统一按识别后的 `.txt` 入库。"""
    stem = file_name.rsplit(".", 1)[0] if "." in file_name else file_name
    return f"{stem or 'resume'}.txt"


def _image_meta(file_name: str, parsed_chars: int, parsed_sections: int, count: int) -> ResumeMeta:
    return ResumeMeta(
        resume_id=uuid.uuid4().hex,
        file_name=file_name,
        chars=parsed_chars,
        sections=parsed_sections,
        source_type="image",
        image_count=count,
    )


@router.post(
    "/images",
    response_model=ResumeMeta,
    summary="上传简历照片 / 截图并抽取正文（1–3 张，JPG / PNG / WebP）",
)
async def upload_resume_images(
    request: Request,
    files: Annotated[list[UploadFile], File(description="简历图片，按顺序拼成一份简历（最多 3 张）")],
) -> ResumeMeta:
    """同步版（r41 既有契约，保留不动）：手机接口弱网时长等待仍可能断，新客户端应走 `/images/async`。

    多图共用同一个 `resume_id`；图片字节只在内存里流转，`repository` 只收到抽取正文。
    """
    images, mimes = await _read_images(files)
    access = nf_auth.token_from_request(request)
    if get_settings().nexusflow_enabled and access:
        # 本地会话模式下没有经过 JWT 依赖：显式把令牌放进上下文，视觉抽取才走融合。
        set_access_token(access)
    parsed = await image_resume.extract_resume_text(images)
    file_name = _image_file_name(files)
    meta = _image_meta(file_name, parsed.chars, parsed.sections, len(images))
    repository.insert_document(meta, parsed.text, mime=mimes[0])
    # 图片本身不在网关上传白名单里，个人知识库同步的是**识别后的正文**（.txt）。
    if get_settings().nexusflow_enabled:
        task_id, kb_id = await _index_resume_to_nexusflow(
            access,
            _image_text_name(file_name),
            parsed.text.encode("utf-8"),
            meta,
            "text/plain",
        )
        if task_id:
            repository.save_nf_resume_task(
                meta.resume_id, get_current_user_id(), task_id, kb_id
            )
    return meta


# --- 图片识别异步任务（r42）---------------------------------------------------

#: 运行中的后台任务引用（原因同 profile.py：不保存引用可能被 GC 回收）。
_RESUME_PENDING_JOBS: set[asyncio.Task[None]] = set()

#: 无进展阈值：任务每识别完一页写一次心跳，10 分钟没有任何进展才判死
#: （3 张图合法总耗时可达数十分钟，不能用总耗时衡量）。
_RESUME_JOB_STALE_SECONDS = 10 * 60

#: 单任务硬上限：3 张 × 单页 AI 超时（统一 600s）+ 余量；超时由任务体落 failed。
_RESUME_JOB_DEADLINE_S = image_resume.MAX_IMAGE_COUNT * 600 + 300


def _resume_job_error_message(exc: Exception) -> str:
    if isinstance(exc, AppError):
        return exc.message
    return "图片识别失败，请稍后重试"


async def _run_resume_job(
    job_id: str,
    file_name: str,
    image_count: int,
    images: list[bytes],
    mime_first: str,
    client: AIClient | None,
    user_id: str,
    access_token: str,
) -> None:
    """后台识别：逐页抽取（每页落心跳）→ 入库 → 写终态；任何失败都落中文原因。"""
    set_current_user_id(user_id)
    started = time.perf_counter()
    logger.info("resume_job.start job_id=%s images=%s user_id=%s", job_id, image_count, user_id)
    try:
        parsed = await asyncio.wait_for(
            image_resume.extract_resume_text(
                images,
                client,
                on_page_done=lambda _index: repository.touch_resume_job(
                    job_id, user_id=user_id
                ),
            ),
            timeout=_RESUME_JOB_DEADLINE_S,
        )
        meta = _image_meta(file_name, parsed.chars, parsed.sections, image_count)
        repository.insert_document(meta, parsed.text, mime=mime_first)
        # 图片识别结果同步个人知识库（上传识别后的 .txt）。失败只记日志：
        # 识别正文已落库，索引状态接口会如实显示 not_synced，不让整轮识别白费。
        if get_settings().nexusflow_enabled and access_token:
            try:
                task_id, kb_id = await _index_resume_to_nexusflow(
                    access_token,
                    _image_text_name(file_name),
                    parsed.text.encode("utf-8"),
                    meta,
                    "text/plain",
                )
                if task_id:
                    repository.save_nf_resume_task(meta.resume_id, user_id, task_id, kb_id)
            except AppError as exc:
                logger.warning(
                    "resume_job.index_failed job_id=%s code=%s", job_id, exc.code
                )
        repository.finish_resume_job(job_id, meta.model_dump_json(), user_id=user_id)
        logger.info(
            "resume_job.finish job_id=%s elapsed_ms=%s chars=%s",
            job_id,
            int((time.perf_counter() - started) * 1000),
            parsed.chars,
        )
    except TimeoutError:
        repository.fail_resume_job(job_id, "图片识别超时，请稍后重试", user_id=user_id)
        logger.warning("resume_job.timeout job_id=%s", job_id)
    except Exception as exc:  # noqa: BLE001 - 任何失败都要落库可见
        repository.fail_resume_job(job_id, _resume_job_error_message(exc), user_id=user_id)
        if isinstance(exc, AppError):
            logger.warning(
                "resume_job.failed job_id=%s code=%s elapsed_ms=%s message=%s",
                job_id,
                exc.code,
                int((time.perf_counter() - started) * 1000),
                exc.message,
            )
        else:
            logger.exception(
                "resume_job.failed job_id=%s elapsed_ms=%s",
                job_id,
                int((time.perf_counter() - started) * 1000),
            )


@router.post(
    "/images/async",
    response_model=ResumeJobStarted,
    summary="上传简历照片并后台识别（幂等：同一批图片在途时复用同一任务）",
)
async def upload_resume_images_async(
    request: Request,
    files: Annotated[list[UploadFile], File(description="简历图片，按顺序拼成一份简历（最多 3 张）")],
) -> ResumeJobStarted:
    images, mimes = await _read_images(files)
    settings = get_settings()
    access = nf_auth.token_from_request(request)
    # 融合模式下视觉走网关，不再要求本地 AI_VISION_* 配置。
    fused = bool(settings.nexusflow_enabled and access)
    if fused:
        set_access_token(access)
    runtime = settings.resolve_vision()
    if not fused and not runtime.ready:
        raise AppError(AI_UNAVAILABLE, runtime.reason, status=503)
    client = None if fused else AIClient(runtime=runtime)

    content_hash = hashlib.sha256(b"".join(images)).hexdigest()
    repository.expire_stale_resume_jobs(_RESUME_JOB_STALE_SECONDS)
    existing = repository.find_running_resume_job(content_hash)
    if existing is not None:
        return ResumeJobStarted(job_id=str(existing["job_id"]))

    file_name = _image_file_name(files)
    for _attempt in range(2):
        job_id = uuid.uuid4().hex
        if repository.insert_resume_job(job_id, file_name, len(images), content_hash):
            task = asyncio.create_task(
                _run_resume_job(
                    job_id,
                    file_name,
                    len(images),
                    images,
                    mimes[0],
                    client,
                    get_current_user_id(),
                    nf_auth.token_from_request(request),
                )
            )
            _RESUME_PENDING_JOBS.add(task)
            task.add_done_callback(_RESUME_PENDING_JOBS.discard)
            logger.info("resume_job.accepted job_id=%s images=%s", job_id, len(images))
            return ResumeJobStarted(job_id=job_id)
        # 撞唯一约束：要么是并发受理（复用同一任务），要么是旧任务刚进终态（重试一次）。
        existing = repository.find_running_resume_job(content_hash)
        if existing is not None:
            return ResumeJobStarted(job_id=str(existing["job_id"]))
    raise AppError(INTERNAL_ERROR, "识别任务受理冲突，请稍后重试", status=500, retryable=True)


def _resume_job_status(row: dict[str, Any]) -> ResumeJobStatus:
    result_json = str(row.get("result") or "")
    result = ResumeMeta.model_validate_json(result_json) if result_json.strip() else None
    return ResumeJobStatus(
        job_id=str(row["job_id"]),
        file_name=str(row["file_name"]),
        image_count=int(row["image_count"]),
        status=str(row["status"]),
        error=str(row["error"]),
        result=result,
        created_at=str(row["created_at"]),
    )


@jobs_router.get(
    "/latest",
    response_model=ResumeJobStatus,
    summary="最近一次图片识别任务（回上传页自动接上进度用）",
)
def read_latest_resume_job() -> ResumeJobStatus:
    repository.expire_stale_resume_jobs(_RESUME_JOB_STALE_SECONDS)
    row = repository.latest_resume_job()
    if row is None:
        raise AppError(NOT_FOUND, "还没有图片识别任务", status=404)
    return _resume_job_status(row)


@jobs_router.get("/{job_id}", response_model=ResumeJobStatus, summary="查询图片识别任务状态")
def read_resume_job(job_id: str) -> ResumeJobStatus:
    repository.expire_stale_resume_jobs(_RESUME_JOB_STALE_SECONDS)
    row = repository.get_resume_job(job_id)
    if row is None:
        raise AppError(NOT_FOUND, "没有找到这个图片识别任务", status=404)
    return _resume_job_status(row)


# --- 润色（r3 AC-8 ~ AC-13）---------------------------------------------------


def _load_resume(resume_id: str) -> tuple[str, str]:
    """取简历正文与源文件名；不存在 / 正文为空按既有错误码拒绝（不新增错误码）。

    一次 `repository.get_document` 同时拿到 `text` 与 `file_name`，润色响应与前端导出命名
    共用同一条读路径，不重复查库。
    """
    document = repository.get_document(resume_id)
    if document is None:
        raise AppError(NOT_FOUND, "没有找到这份简历，请重新上传后再润色", status=404)
    text = str(document.get("text") or "")
    file_name = str(document.get("file_name") or "")
    if not text.strip():
        raise AppError(
            VALIDATION_ERROR,
            "这份简历没有可润色的正文，请换一份可复制文本的文件重试",
            status=400,
        )
    return text, file_name


def _resolve_target_role(payload_role: str | None, profile: Profile | None) -> str | None:
    """body 优先、缺省取画像；**只用于本次调用，不写库**（AC-12）。"""
    role = (payload_role or "").strip()
    if role:
        if len(role) > MAX_TARGET_ROLE_CHARS:
            raise AppError(
                VALIDATION_ERROR,
                f"目标岗位最多 {MAX_TARGET_ROLE_CHARS} 字，请缩短后重试",
                status=400,
            )
        return role
    inherited = (profile.target_role or "").strip() if profile is not None else ""
    return inherited or None


@router.post(
    "/{resume_id}/polish",
    response_model=PolishResponse,
    summary="按简历正文生成逐条润色建议（不落库）",
)
async def polish_resume(
    resume_id: str,
    user: CurrentUser,
    payload: PolishRequest | None = None,
) -> PolishResponse:
    text, file_name = _load_resume(resume_id)
    profile = repository.latest_profile()
    target_role = _resolve_target_role(
        payload.target_role if payload is not None else None, profile
    )

    client = user_ai.client_for(user, "light")
    user_facts = payload.user_facts if payload is not None else []
    suggestions = await resume_polish.build_suggestions(
        text, profile, target_role, client=client, user_facts=user_facts
    )
    kept, dropped = resume_polish.validate_suggestions(
        suggestions,
        text,
        profile,
        target_role=target_role,
        extra_text="\n".join(fact.text for fact in user_facts),
    )
    polish_id = resume_polish.remember_suggestions(resume_id, target_role, kept, dropped)
    return PolishResponse(
        polish_id=polish_id,
        resume_id=resume_id,
        target_role=target_role,
        resume_text=text,
        file_name=file_name,
        suggestions=kept,
        dropped_count=dropped,
        insufficient_reason=resume_polish.insufficient_reason(kept),
    )


@router.post(
    "/{resume_id}/polish/save-version",
    response_model=PolishSaveVersionResponse,
    summary="把修文成稿存为简历新版本（r131，落 documents；画像任务由前端接着触发）",
)
async def save_polish_version(
    resume_id: str,
    payload: PolishSaveVersionRequest,
    user: CurrentUser,
) -> PolishSaveVersionResponse:
    # 来源必须存在且属于当前账号（get_document 按账号隔离）：防跨账号探测。
    _load_resume(resume_id)
    markdown = payload.markdown.strip()
    if len(markdown) < 50:
        raise AppError(
            VALIDATION_ERROR, "成稿内容太短，请先在修文页采纳建议并生成成稿", status=400
        )
    new_id = uuid.uuid4().hex
    file_name = (payload.file_name or "").strip() or f"修文成稿-{time.strftime('%Y%m%d-%H%M')}.md"
    meta = ResumeMeta(resume_id=new_id, file_name=file_name, chars=len(markdown), sections=1)
    repository.insert_document(meta, markdown, mime="text/markdown")
    # 时间线事件不在这里插：画像任务成功路径会按新 document_id 写「简历画像已更新」。
    return PolishSaveVersionResponse(resume_id=new_id, chars=len(markdown), sections=1)


@router.post(
    "/{resume_id}/polish/full",
    response_model=PolishFullResponse,
    summary="组装润色成稿（同一份建议集只调一次模型）",
)
async def polish_full(
    resume_id: str,
    user: CurrentUser,
    payload: PolishFullRequest | None = None,
) -> PolishFullResponse:
    text, _ = _load_resume(resume_id)
    profile = repository.latest_profile()
    request = payload or PolishFullRequest()
    requested_role = (request.target_role or "").strip() or None

    cached = resume_polish.recall_suggestions(request.polish_id) if request.polish_id else None
    # 命中缓存的前提是同一次简历 + 同一个目标岗位；换岗位是「临时重跑」，如实标 `regenerated`。
    reused = cached is not None and cached.resume_id == resume_id and (
        requested_role is None or requested_role == cached.target_role
    )
    if reused and cached is not None:
        suggestions = cached.suggestions
        dropped = cached.dropped_count
        target_role = cached.target_role
        polish_id = cached.polish_id
        regenerated = False
    else:
        target_role = _resolve_target_role(requested_role, profile)
        # 只有真正调模型时才过重活闸门：命中缓存复用建议集不需要 AI，也不消耗配额。
        client = user_ai.client_for(user, "heavy")
        built = await resume_polish.build_suggestions(
            text, profile, target_role, client=client
        )
        suggestions, dropped = resume_polish.validate_suggestions(
            built, text, profile, target_role=target_role
        )
        polish_id = resume_polish.remember_suggestions(
            resume_id, target_role, suggestions, dropped
        )
        regenerated = True

    markdown = resume_polish.compose_full(
        text,
        suggestions,
        request.suggestion_ids,
        target_role=target_role,
        dropped_count=dropped,
    )
    return PolishFullResponse(
        id=polish_id,
        markdown=markdown,
        dropped_count=dropped,
        regenerated=regenerated,
    )
