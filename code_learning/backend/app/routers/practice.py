"""练习路由（r11 · TECHNICAL §5）：`/api/practice` 四端点，纯本地、零 AI。

分层与既有路由一致 —— **路由只做参数校验与错误映射**，业务全部在 `services/practice.py`：

- 请求体走 pydantic 模型（`PracticePaperRequest` / `PracticeAnswerRequest`），
  闭集越界由 FastAPI 统一映射既有 `VALIDATION_ERROR` envelope（422），不手写第二套校验；
- 服务层抛 `AppError`（400 未作答 / 非客观题、404 题目不存在），由 `main.py` 的全局处理器
  转成统一 envelope，**零新增错误码**；
- 响应模型 `Practice*` 保证题单/统计/错题本永不含 `answer`，答案只在 `/answer` 回显。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.core.errors import AppError
from app.deps import current_user
from app.schemas import (
    ClearResult,
    CodeSubmissionList,
    PracticeAnswerRequest,
    PracticeAnswerResult,
    PracticeCodeAnswerRequest,
    PracticeCodeAnswerResult,
    PracticeDifficultyFilter,
    PracticeDirectionFilter,
    PracticeEssentialityFilter,
    PracticeLanguageFilter,
    PracticePaper,
    PracticePaperRequest,
    PracticeScope,
    PracticeStats,
    PracticeSubDirectionFilter,
    PracticeWrongBook,
)
from app.services import sandbox_judge
from app.services.assessment import practice as practice_service

router = APIRouter(prefix="/api/practice", tags=["practice"], dependencies=[Depends(current_user)])

#: GET 端点的筛选默认值：模块级只读常量（避免把可变字面量写进函数默认值，B008/B006）。
#: 类型注解仍是 `list[...]`，FastAPI/pydantic 会在校验阶段把元组默认值归一成列表。
_ALL_CHOICES: tuple[str, ...] = ("all",)
_NO_SUB_DIRECTIONS: tuple[str, ...] = ()


@router.post("/paper", response_model=PracticePaper, summary="按筛选出一份练习题单（不含答案）")
def create_paper(payload: PracticePaperRequest) -> PracticePaper:
    return PracticePaper(
        **practice_service.build_paper(
            payload.language,
            payload.direction,
            payload.difficulty,
            payload.essentiality,
            payload.scope,
            payload.limit,
            payload.sub_direction,
        )
    )


@router.post("/answer", response_model=PracticeAnswerResult, summary="单题判分并写作答事件")
def submit_answer(payload: PracticeAnswerRequest) -> PracticeAnswerResult:
    return PracticeAnswerResult(
        **practice_service.submit_answer(
            payload.session_id, payload.question_id, payload.answer
        )
    )


@router.post(
    "/code",
    response_model=PracticeCodeAnswerResult,
    summary="代码题：在 NexusFlow 沙箱里逐用例判分并写作答事件",
)
async def submit_code_answer(
    payload: PracticeCodeAnswerRequest, request: Request
) -> PracticeCodeAnswerResult:
    token = sandbox_judge.resolve_access_token(request)
    try:
        result = await practice_service.submit_code_answer(
            payload.session_id, payload.question_id, payload.code, access_token=token
        )
    except AppError as exc:
        raise sandbox_judge.map_gateway_error(exc) from exc
    return PracticeCodeAnswerResult(**result)


@router.get(
    "/code-submissions",
    response_model=CodeSubmissionList,
    summary="代码提交历史（当前账号，按时间倒序分页）",
)
def get_code_submissions(
    limit: int = Query(default=20, ge=1, le=50, description="每页条数"),
    page: int = Query(default=1, ge=1, description="页码，从 1 起"),
    question_id: str = Query(default="", max_length=80, description="只看某道题"),
) -> CodeSubmissionList:
    return CodeSubmissionList(
        **practice_service.code_submissions(limit, page, question_id)
    )


@router.get(
    "/stats", response_model=PracticeStats, summary="练习统计（命中/已练/错题）"
)
def get_stats(
    language: Annotated[list[PracticeLanguageFilter], Query()] = _ALL_CHOICES,
    direction: Annotated[list[PracticeDirectionFilter], Query()] = _ALL_CHOICES,
    difficulty: Annotated[list[PracticeDifficultyFilter], Query()] = _ALL_CHOICES,
    essentiality: Annotated[list[PracticeEssentialityFilter], Query()] = _ALL_CHOICES,
    scope: Annotated[list[PracticeScope], Query()] = _ALL_CHOICES,
    sub_direction: Annotated[list[PracticeSubDirectionFilter], Query()] = _NO_SUB_DIRECTIONS,
) -> PracticeStats:
    return PracticeStats(
        **practice_service.stats(language, direction, difficulty, essentiality, scope, sub_direction)
    )


@router.get("/wrong-book", response_model=PracticeWrongBook, summary="错题本（最近一次答错的题）")
def get_wrong_book(
    language: Annotated[list[PracticeLanguageFilter], Query()] = _ALL_CHOICES,
    limit: int = Query(default=20, ge=1, le=100, description="每页条数"),
    page: int = Query(default=1, ge=1, description="页码，从 1 起"),
) -> PracticeWrongBook:
    return PracticeWrongBook(**practice_service.wrong_book(language, limit, page))


@router.delete(
    "/wrong-book/{question_id}",
    status_code=204,
    summary="把一题移出错题本（只记移出标记，不动作答事件与统计口径，r129）",
)
def dismiss_wrong(question_id: str) -> None:
    practice_service.dismiss_wrong(question_id)


@router.delete(
    "/wrong-book",
    response_model=ClearResult,
    summary="清空错题本（逐题记移出标记；之后再答错会重新进错题本，r129）",
)
def clear_wrong_book() -> ClearResult:
    return ClearResult(deleted=practice_service.clear_wrong_book())
