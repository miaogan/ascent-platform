"""跃迁档案看板路由（r108）：只读聚合 + 可选的后厂诊断工作流。

`GET` 不接参数、不写库、不调 AI；`current_user` 依赖保证数据按账号隔离（repository 内
各读取函数已带 user_id 过滤）。读取侧零重算——报告差距 / 面试分数都是写入时的真相。

`POST /diagnose`（epic/blend）把同一份档案交给 NexusFlow 已发布的诊断工作流，返回
一段 Markdown 诊断；未配置工作流 / 无令牌时只回 `notice`，绝不让看板本身不可用。
"""

from fastapi import APIRouter, Depends, Request

from app.core import nf_auth
from app.core.config import get_settings
from app.core.errors import (
    AI_UNAVAILABLE,
    AUTH_REQUIRED,
    FORBIDDEN,
    AppError,
    capability_unavailable,
)
from app.deps import current_user
from app.schemas import LeapArchive, LeapDiagnosis
from app.services import nexusflow
from app.services.leap import build_leap_archive

router = APIRouter(prefix="/api/leap-archive", tags=["leap"], dependencies=[Depends(current_user)])

_NOT_CONFIGURED = (
    "跃迁诊断工作流尚未配置（NEXUSFLOW_LEAP_WORKFLOW_ID）；当前看板仍按站内事实展示。"
)
_NO_TOKEN = "当前登录方式没有 NexusFlow 令牌，暂时无法运行跃迁诊断工作流。"


@router.get("", response_model=LeapArchive, summary="跃迁档案：岗位差距 + 工程证据 + 面试表达")
def read_leap_archive() -> LeapArchive:
    return build_leap_archive()


@router.post(
    "/diagnose",
    response_model=LeapDiagnosis,
    summary="触发 NexusFlow 跃迁诊断工作流（未配置时只给提示）",
)
async def diagnose(request: Request) -> LeapDiagnosis:
    settings = get_settings()
    definition_id = settings.nexusflow_leap_workflow_id.strip()
    if not settings.nexusflow_enabled or not definition_id:
        raise capability_unavailable(
            "跃迁诊断", "NexusFlow 工作流尚未配置（NEXUSFLOW_LEAP_WORKFLOW_ID）"
        )
    # 服务令牌优先：学员 JWT 没有 `workflow:run`，诊断必须由服务端代跑并带用户身份。
    token = settings.nexusflow_service_token.strip() or nf_auth.token_from_request(request)
    if not token:
        raise AppError(AUTH_REQUIRED, "登录已失效，请重新登录", status=401)
    archive = build_leap_archive()
    try:
        result = await nexusflow.run_definition(
            token,
            definition_id=definition_id,
            inputs={"archive": archive.model_dump_json()},
        )
    except AppError as exc:
        if exc.code == FORBIDDEN:
            # 学员 JWT 没有 `workflow:run`：如实说明需要服务令牌，而不是宣称知识库越权。
            return LeapDiagnosis(
                notice="当前账号没有运行跃迁诊断工作流的权限；请配置 NEXUSFLOW_SERVICE_TOKEN 后重试。"
            )
        raise
    output = result.get("output")
    text = ""
    if isinstance(output, dict):
        text = str(output.get("diagnose.text") or "").strip()
    if not text:
        raise AppError(AI_UNAVAILABLE, "跃迁诊断没有返回内容，请稍后重试", status=502)
    return LeapDiagnosis(text=text, run_id=str(result.get("run_id") or ""))
