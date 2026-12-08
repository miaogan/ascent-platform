"""epic/blend：刷题沙箱（运行一段代码 / 按用例判分）。

- 只透传运行事实（`stdout` / `stderr` / 错误），不写库、不缓存代码；
- 判分是用例级自测：逐条运行同一份代码，比对标准输出，给通过率；
- 学员 JWT 默认没有 `sandbox:execute`，服务端优先用 `NEXUSFLOW_SERVICE_TOKEN` 代跑；
  两者都没有时给可执行的中文提示，而不是把权限问题说成知识库越权；
- 未开启融合时明确 503：单机模式没有沙箱，也不静默改用其它实现。
"""

from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.deps import current_user
from app.schemas import (
    SandboxJudgeRequest,
    SandboxJudgeResult,
    SandboxRunRequest,
    SandboxRunResult,
)
from app.services import nexusflow, sandbox_judge

router = APIRouter(prefix="/api/sandbox", tags=["sandbox"], dependencies=[Depends(current_user)])


@router.post(
    "/execute",
    response_model=SandboxRunResult,
    summary="运行一段代码（NexusFlow 沙箱，不评分）",
)
async def execute(payload: SandboxRunRequest, request: Request) -> SandboxRunResult:
    token = sandbox_judge.resolve_access_token(request)
    try:
        result = await nexusflow.execute_sandbox(
            token,
            runtime=payload.runtime,
            code=payload.code,
            input_json=payload.input_json,
            timeout_s=payload.timeout_s,
        )
    except AppError as exc:
        raise sandbox_judge.map_gateway_error(exc) from exc
    return SandboxRunResult(**result)


@router.post(
    "/judge",
    response_model=SandboxJudgeResult,
    summary="按测试用例判分（逐条运行，通过率 0–100）",
)
async def judge_cases(
    payload: SandboxJudgeRequest, request: Request
) -> SandboxJudgeResult:
    token = sandbox_judge.resolve_access_token(request)
    try:
        result = await sandbox_judge.judge(
            token,
            runtime=payload.runtime,
            code=payload.code,
            cases=[case.model_dump() for case in payload.cases],
            timeout_s=payload.timeout_s,
        )
    except AppError as exc:
        raise sandbox_judge.map_gateway_error(exc) from exc
    return SandboxJudgeResult(**result)
