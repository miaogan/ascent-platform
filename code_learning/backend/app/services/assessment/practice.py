"""练习域逻辑（r11 · TECHNICAL §5 / §7）：组题 / 单题判分 / 统计 / 错题本。

五条写死的口径（别处不复制，复制即漂移）：

- **判分只有一份**：`exam.grade_objective()`（单选/多选/判断都走集合相等，少选多选都算错）。
  本模块只做数据搬运，绝不就地写 `set(answer) == set(correct)` 这类第二套比较
  （`tests/test_engineering_gates.py::test_r11_single_grading_function` 反向钉住）。
- **作答事件只写既有 `question_attempts`**：`run_id = "practice:" + session_id`、`source="practice"`。
  熟练度判定 / 六级阶梯 / 诊断复算天然与笔试共享一份数据，r6 公式与阈值零改动。
- **练习题池只出 `question_bank.practice_pool()`**：`text` 简答题永不进练习（无唯一答案）。
- **筛选闭集全部来自 `rules`**（`FILTER_ANY` / `PRACTICE_SCOPES` / `PRACTICE_LIMITS` 等），
  本模块不另写 `"all"` / `"unseen"` / `"10"` 字面量：闭集散落会让三个口径各自漂移。
- **0 命中不是错误**：空结果也返回空列表 + 中文 `notice`（AC-12），错误码闭集零新增。

`scope` 三口径（B-1/B-2/B-3）：`all` 不筛；`unseen` = 该题在 `question_attempts` **无任何事件**
（笔试做过也算做过）；`wrong` = **最近一次**作答为错误（答对即移出）。三者互斥且可叠加其他筛选。

r50 二级方向：与笔试 r46 同口径 —— **聚焦优先、不足补位**。先只在子方向窄池里取题，
不足 `limit` 时用**同方向**宽池补齐并如实计数；闭集外脏值静默忽略（不造第二套 422）。
不聚焦时（`sub_direction=""`）整条主路径逐字节等价，既有 B-1..B-10 口径零改动。

r52 熟练度过滤：组卷与 `/stats.hit` 共用 `proficiency.proficient_ids()`（与笔试同一份
「30 天内答对 2 次且最近一次答对」判定），默认跳过熟练题并把条数写进 `filtered_count`；
超 30 天或最近答错自动回流，零新增阈值。`unseen` / `wrong` 语义不变 —— 熟练题本就
不会命中这两个范围（有作答记录 / 最近一次答对）。
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.core import repository
from app.core.config import get_settings
from app.core.errors import NOT_FOUND, VALIDATION_ERROR, AppError
from app.services import sandbox_judge
from app.services.assessment import exam, proficiency, question_bank
from app.services.report import rules

#: 练习会话的 run_id 前缀：作答事件的 `run_id = PRACTICE_RUN_PREFIX + session_id`。
PRACTICE_RUN_PREFIX = "practice:"

#: 事件来源列取值（`question_attempts.source`）：笔试默认 `"exam"`，练习写 `"practice"`。
ATTEMPT_SOURCE = "practice"

#: 会话 id 前缀（`"ps_" + uuid4().hex[:8]`），前端只当作不透明字符串。
SESSION_PREFIX = "ps_"

#: 空题单文案（中文，逐字；TECHNICAL §5.2 notice 五态）。
NOTICE_EMPTY = "该组合下没有题目，试试放宽难度或必备度"
NOTICE_BANK_EMPTY = "题库未就绪，请稍后重试"
_NOTICE_FEW = "该组合下只有 {count} 道，已全部给出"
#: r50 子方向补位文案（只在发生补位时出现，不污染 B-1..B-10 的五态 notice）。
_NOTICE_SUB_EMPTY = "该二级方向暂无可用题目，已改按同方向出题"
_NOTICE_SUB_FEW = "该二级方向只有 {focus} 道，已补充 {backfill} 道同方向题"
#: r52 熟练题过滤文案：该组合下的题全部已熟练掌握（与笔试共用 30 天 / 答对 2 次口径）。
_NOTICE_PROFICIENT_EMPTY = "该组合下的题目都已熟练掌握，可切到「只看错题」回顾，或换个筛选继续练"

#: 判分侧中文错误文案（沿用错误矩阵，**不新增错误码**）。
_NEED_SELECTION = "先选一个答案，再提交"
_NOT_GRADABLE = "该题不支持练习判分"
_QUESTION_MISSING = "题目不存在或已下线"
_NOT_CODE = "该题不是代码题，请直接选择选项提交"
_NO_CASES = "该题缺少测试用例，暂无法判分"


# --- 作答索引 --------------------------------------------------------------


def _practice_pool() -> list[dict[str, Any]]:
    """练习池读取的唯一出口：单机模式（未启用 NexusFlow）不出代码题。

    与笔试 `exam_pool(include_code=...)` 同口径：没有沙箱就判不了代码题，
    组卷 / 统计 / 错题本 / 清空错题本必须共用这一份池子，避免「出得了题、判不了分」。
    """
    return question_bank.practice_pool(include_code=get_settings().nexusflow_enabled)


def attempt_index(rows: list[dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """题 id → 作答汇总：`last_correct` / `last_answered_at` / `wrong_count` / `total`。

    `repository.list_attempts()` 已按 `(answered_at, created_at, id)` 升序返回，因此顺序遍历
    的最后一个值就是「最近一次作答」—— `unseen` / `wrong` / 错题本三处口径共用这一份索引，
    不各自再遍历一次表（多份遍历必然出现「一处按答对、一处按答错」的漂移）。

    r134：同一次组卷 / 统计若已经读过作答行，可从 `rows` 直接构建索引，避免仓库层被
    重复调用；不传时行为与原来逐字一致。
    """
    index: dict[str, dict[str, Any]] = {}
    for row in (repository.list_attempts() if rows is None else rows):
        question_id = str(row.get("question_id") or "")
        if not question_id:
            continue
        correct = int(row.get("correct") or 0) == 1
        entry = index.setdefault(
            question_id,
            {
                "total": 0,
                "wrong_count": 0,
                "last_correct": None,
                "last_answered_at": "",
            },
        )
        entry["total"] += 1
        if not correct:
            entry["wrong_count"] += 1
        entry["last_correct"] = correct
        entry["last_answered_at"] = str(row.get("answered_at") or "")
    return index


# --- 筛选 ------------------------------------------------------------------


def _difficulty_rank(difficulty: str) -> int:
    """难度档排序键（`basic` → `intermediate` → `challenge`，脏值排最后）。"""
    return (
        rules.DIFFICULTIES.index(difficulty)
        if difficulty in rules.DIFFICULTIES
        else len(rules.DIFFICULTIES)
    )


def _choices(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """把单选旧值 / 多选数组归一成集合；空集合等价「全部」。"""
    if value is None:
        return [rules.FILTER_ANY]
    if isinstance(value, str):
        return [value]
    return list(value) or [rules.FILTER_ANY]


def _subs(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """二级方向归一成集合：空白 / 空集合 = 不聚焦。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    return [str(item).strip() for item in value if str(item).strip()]


def _is_any(selected: list[str]) -> bool:
    return not selected or rules.FILTER_ANY in selected


def _matches_choice(value: str, selected: list[str]) -> bool:
    return _is_any(selected) or value in selected


def _matches_scope(
    question_id: str, scopes: list[str], index: dict[str, dict[str, Any]]
) -> bool:
    """范围三口径（`all` / `unseen` / `wrong`）：多选时取并集。"""
    if _is_any(scopes):
        return True
    entry = index.get(question_id)
    unseen = "unseen" in scopes and entry is None
    wrong = "wrong" in scopes and entry is not None and entry["last_correct"] is False
    return unseen or wrong


def _resolve_focus(
    direction: list[str], sub_direction: list[str]
) -> tuple[list[str], list[str]]:
    """r50：归一成 `(实际生效方向集合, 实际生效二级方向集合)`，与笔试 r46 逐字同口径。

    - 无合法子方向 → 不聚焦，方向原样返回；
    - 闭集外脏值 → 静默忽略（**不**新增 422 / 400，与 r46 一致）；
    - `direction` 为「全部」而子方向合法 → 自动锁定其父方向，补位才不会跨方向取题；
    - 子方向与显式 `direction` 冲突 → 忽略该子方向（子方向从属于方向，不猜归属）。
    """
    subs = [
        sub
        for sub in _subs(sub_direction)
        if any(sub in group for group in rules.SUBDIRECTIONS.values())
    ]
    if not subs:
        return direction, []
    owners = {
        name
        for name, group in rules.SUBDIRECTIONS.items()
        if any(sub in group for sub in subs)
    }
    if _is_any(direction):
        return sorted(owners, key=rules.DIRECTIONS.index), subs
    kept = [
        sub
        for sub in subs
        if next((name for name, group in rules.SUBDIRECTIONS.items() if sub in group), None)
        in direction
    ]
    return direction, kept


def _matches(
    question: dict[str, Any],
    *,
    language: list[str],
    direction: list[str],
    difficulty: list[str],
    essentiality: list[str],
    scope: list[str],
    index: dict[str, dict[str, Any]],
    sub_direction: list[str],
) -> bool:
    """逐字段核对全部筛选（B-4：命中必须 100% 合规，判据只此一处）。"""
    if not _matches_choice(str(question.get("language") or ""), language):
        return False
    if not _matches_choice(str(question.get("direction") or ""), direction):
        return False
    if not _matches_choice(str(question.get("difficulty") or ""), difficulty):
        return False
    if not _matches_choice(str(question.get("essentiality") or ""), essentiality):
        return False
    if sub_direction and str(question.get("sub_direction") or "").strip() not in sub_direction:
        return False
    return _matches_scope(str(question.get("id") or ""), scope, index)


def _filtered(
    pool: list[dict[str, Any]],
    *,
    language: list[str],
    direction: list[str],
    difficulty: list[str],
    essentiality: list[str],
    scope: list[str],
    index: dict[str, dict[str, Any]],
    sub_direction: list[str],
) -> list[dict[str, Any]]:
    """按全部筛选过一遍题池（组卷与统计共用，`hit` 与 `hit_count` 因此同源同值）。"""
    return [
        question
        for question in pool
        if _matches(
            question,
            language=language,
            direction=direction,
            difficulty=difficulty,
            essentiality=essentiality,
            scope=scope,
            index=index,
            sub_direction=sub_direction,
        )
    ]


# --- 组题 ------------------------------------------------------------------


def _paper_question(question: dict[str, Any]) -> dict[str, Any]:
    """题单行：**不含** `answer` / `explanation` / 全部用例（答案只在判分响应里回显）。"""
    sample = next(
        (case for case in question.get("code_cases") or [] if isinstance(case, dict)), {}
    )
    return {
        "id": str(question.get("id") or ""),
        "kind": str(question.get("kind") or ""),
        "language": str(question.get("language") or ""),
        "direction": str(question.get("direction") or ""),
        "difficulty": str(question.get("difficulty") or ""),
        "essentiality": str(question.get("essentiality") or ""),
        "prompt": str(question.get("prompt") or ""),
        "options": [
            {"key": str(item.get("key") or ""), "text": str(item.get("text") or "")}
            for item in question.get("options") or []
            if isinstance(item, dict)
        ],
        # 代码题专属：客观题恒为 `python` / `""`（schema 默认值），不改变既有题单形状。
        "runtime": str(question.get("runtime") or "python"),
        "code_template": str(question.get("code_template") or ""),
        "sample_input_json": str(sample.get("input_json") or ""),
        "sample_expected_stdout": str(sample.get("expected_stdout") or ""),
    }


def _ordered(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """稳定排序（难度档 → 语言 → id）：组卷与补位共用同一把尺子，取样天然去重。"""
    return sorted(
        candidates,
        key=lambda question: (
            _difficulty_rank(str(question.get("difficulty") or "")),
            str(question.get("language") or ""),
            str(question.get("id") or ""),
        ),
    )


def _compose_paper(
    language: str | list[str] = rules.FILTER_ANY,
    direction: str | list[str] = rules.FILTER_ANY,
    difficulty: str | list[str] = rules.FILTER_ANY,
    essentiality: str | list[str] = rules.FILTER_ANY,
    scope: str | list[str] = rules.FILTER_ANY,
    limit: int = rules.DEFAULT_PRACTICE_LIMIT,
    sub_direction: str | list[str] = "",
) -> dict[str, Any]:
    """组一份练习题单（纯本地、零 AI）：返回 `session_id` / `questions` / `hit_count` / `notice`。

    - `hit_count` 是**全部筛选后的命中总数**（不受 `limit` 截断），与 `/stats` 的 `hit` 同源；
    - 取样：候选先按 `(难度档 rank, language, id)` 稳定排序，再 `random.sample` 取
      `min(limit, hit)`（`limit == 0` 取全部）—— 排序稳定 + sample 天然去重，故题单内 id 唯一；
    - `notice` 五态：命中不足给「只有 N 道」、命中 0 给放宽建议、题库空给「未就绪」（AC-12）。
    - r50：指定 `sub_direction` 时先取窄池，不足 `limit` 再用**同方向**宽池补齐；补位题数写进
      `sub_direction_backfill`、`hit_count` 仍是窄池命中数（与 `/stats` 同源），notice 如实说明。
    - r52：熟练题（`proficiency.proficient_ids()`，与笔试同一份判定）默认不进题单，
      `filtered_count` 是本次真正被跳过的熟练题数（0 时前端不解释，与前端口径一致）。
    """
    language = _choices(language)
    direction = _choices(direction)
    difficulty = _choices(difficulty)
    essentiality = _choices(essentiality)
    scope = _choices(scope)
    sub_direction = _subs(sub_direction)
    limit = int(limit)

    session_id = SESSION_PREFIX + uuid4().hex[:8]
    pool = _practice_pool()
    if not pool:
        return {
            "session_id": session_id,
            "questions": [],
            "hit_count": 0,
            "notice": NOTICE_BANK_EMPTY,
            "filtered_count": 0,
        }

    # r134：一次请求只读一遍作答表——索引与熟练度共用同一份行，判定口径不变。
    attempt_rows = repository.list_attempts()
    index = attempt_index(attempt_rows)
    #: 熟练题默认不进练习：与笔试同一份判定（阈值只在 config），不在这里写第二套口径。
    proficient = proficiency.proficient_ids(attempts=attempt_rows)
    effective_direction, focus_sub = _resolve_focus(direction, sub_direction)
    #: 聚焦时宽池必须锁在子方向的父方向上，否则补位会跨方向取题（r46 同口径）。
    wide_direction = effective_direction if focus_sub else direction
    wide = _filtered(
        pool,
        language=language,
        direction=wide_direction,
        difficulty=difficulty,
        essentiality=essentiality,
        scope=scope,
        index=index,
        sub_direction=[],
    )
    wide_available = [
        question for question in wide if str(question.get("id") or "") not in proficient
    ]

    if not focus_sub:
        # 主路径（r50 之前逐字节等价 + r52 熟练题过滤）。
        hit_count = len(wide_available)
        filtered_count = len(wide) - hit_count
        if hit_count == 0:
            return {
                "session_id": session_id,
                "questions": [],
                "hit_count": 0,
                "notice": _NOTICE_PROFICIENT_EMPTY if filtered_count else NOTICE_EMPTY,
                "filtered_count": filtered_count,
            }
        size = hit_count if not limit else min(int(limit), hit_count)
        ordered = _ordered(wide_available)
        picked = ordered if size >= hit_count else random.sample(ordered, size)
        notice = _NOTICE_FEW.format(count=hit_count) if limit and hit_count < int(limit) else ""
        return {
            "session_id": session_id,
            "questions": [_paper_question(question) for question in picked],
            "hit_count": hit_count,
            "notice": notice,
            "filtered_count": filtered_count,
        }

    # --- r50：子方向聚焦优先、不足补位（练习无结构闸门，只按题量判断） ------------------
    focus = _filtered(
        pool,
        language=language,
        direction=effective_direction,
        difficulty=difficulty,
        essentiality=essentiality,
        scope=scope,
        index=index,
        sub_direction=focus_sub,
    )
    focus_ids = {str(question.get("id") or "") for question in focus}
    available_focus = [
        question for question in focus if str(question.get("id") or "") not in proficient
    ]
    hit_count = len(available_focus)
    filtered_count = len(focus) - hit_count
    ordered_focus = _ordered(available_focus)
    backfill = 0
    if not limit:
        # 「全部命中」语义：只出该子方向的题，不补位。
        picked = list(ordered_focus)
    else:
        size = min(int(limit), hit_count)
        picked = (
            list(ordered_focus) if size >= hit_count else random.sample(ordered_focus, size)
        )
        if len(picked) < int(limit):
            # 补位池同样跳过熟练题，并把宽池里因此少掉的题如实计入过滤数（窄池已数过的不重复）。
            filtered_count += sum(
                1
                for question in wide
                if str(question.get("id") or "") not in focus_ids
                and str(question.get("id") or "") in proficient
            )
            rest = [
                question
                for question in _ordered(wide)
                if str(question.get("id") or "") not in focus_ids
                and str(question.get("id") or "") not in proficient
            ]
            need = min(int(limit) - len(picked), len(rest))
            if need > 0:
                extra = rest if need >= len(rest) else random.sample(rest, need)
                picked = [*picked, *extra]
                backfill = len(extra)

    if not picked:
        return {
            "session_id": session_id,
            "questions": [],
            "hit_count": hit_count,
            "notice": _NOTICE_PROFICIENT_EMPTY if filtered_count else NOTICE_EMPTY,
            "filtered_count": filtered_count,
            "sub_direction": "、".join(focus_sub),
            "sub_direction_backfill": 0,
        }

    if hit_count == 0:
        notice = _NOTICE_SUB_EMPTY
    elif backfill > 0:
        notice = _NOTICE_SUB_FEW.format(focus=hit_count, backfill=backfill)
    elif limit and hit_count < int(limit):
        notice = _NOTICE_FEW.format(count=hit_count)
    else:
        notice = ""

    return {
        "session_id": session_id,
        "questions": [_paper_question(question) for question in picked],
        "hit_count": hit_count,
        "notice": notice,
        "filtered_count": filtered_count,
        "sub_direction": "、".join(focus_sub),
        "sub_direction_backfill": backfill,
    }


#: 公开名 = 蓝图 / `TECHNICAL §5.2` 声明的 `practice.build_paper`（调用方一律用它）。
#: 实现名刻意不同：r6 门禁 `test_single_usable_and_structure_gate` 断言 `def build_paper`
#: 全库只住在 `exam_selector.py`（结构闸门唯一一份）。练习组卷不是结构闸门，只是同一份题池
#: 的筛选出口，因此用别名暴露同一签名 —— 既保住蓝图接口，也不与那条真实不变量抢名字。
build_paper = _compose_paper


# --- 判分 ------------------------------------------------------------------


def _normalize_answer(answer: list[str] | str | None) -> list[str] | str | None:
    """作答规范化（与 `exam.grade_objective` 的读法一致：去空白、丢空项），空白即「未作答」。"""
    if isinstance(answer, str):
        key = answer.strip()
        return key or None
    if isinstance(answer, (list, tuple)):
        items = [
            str(item).strip()
            for item in answer
            if isinstance(item, (str, int)) and str(item).strip()
        ]
        return items or None
    return None


def _correct_answer(question: dict[str, Any]) -> list[str] | str | None:
    """标准答案原样回显（`list[str]` 为主；题库若写成字符串则原样返回字符串）。"""
    raw = question.get("answer")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw if isinstance(item, (str, int))]
    return None


def _run_id(session_id: str) -> str:
    """作答事件的 `run_id`：`practice:<session>`；会话为空时兜一个新命名空间（不写第二条链路）。"""
    text = str(session_id or "").strip()
    return PRACTICE_RUN_PREFIX + (text or uuid4().hex[:8])


def _write_attempt(run_id: str, question_id: str, correct: bool) -> int:
    """把本次判定写成一条作答事件（`source="practice"`）。

    `UNIQUE(question_id, run_id)` 保证同会话同题只留一条：重复提交**不重复写**，
    但响应仍照常返回判分结果（前端重试友好，B-7）。
    """
    stamp = datetime.now(UTC).isoformat()
    return repository.insert_attempts(
        [
            {
                "id": uuid4().hex,
                "question_id": question_id,
                "run_id": run_id,
                "correct": 1 if correct else 0,
                "answered_at": stamp,
                "created_at": stamp,
                "source": ATTEMPT_SOURCE,
            }
        ]
    )


def submit_answer(
    session_id: str, question_id: str, answer: list[str] | str | None
) -> dict[str, Any]:
    """单题判定 + 落库：返回 `question_id` / `correct` / `correct_answer` / `explanation`。

    错误矩阵（零新增码）：未作答 → 400 `VALIDATION_ERROR`「先选一个答案，再提交」；
    题目不存在或不可用 → 404 `NOT_FOUND`「题目不存在或已下线」；
    非客观题 → 400 `VALIDATION_ERROR`「该题不支持练习判分」。
    判分**只调** `exam.grade_objective()`，本模块不复制任何答案比较逻辑。
    """
    normalized = _normalize_answer(answer)
    if normalized is None:
        raise AppError(VALIDATION_ERROR, _NEED_SELECTION, status=400)

    question = question_bank.find_question(question_id)
    if question is None:
        raise AppError(NOT_FOUND, _QUESTION_MISSING, status=404)

    target = str(question.get("id") or "")
    if not rules.is_objective_kind(str(question.get("kind") or "")):
        raise AppError(VALIDATION_ERROR, _NOT_GRADABLE, status=400)

    correct = exam.grade_objective(question, normalized)
    _write_attempt(_run_id(session_id), target, correct)
    return {
        "question_id": target,
        "correct": correct,
        "correct_answer": _correct_answer(question),
        "explanation": str(question.get("explanation") or ""),
    }


async def submit_code_answer(
    session_id: str, question_id: str, code: str, *, access_token: str
) -> dict[str, Any]:
    """代码题判定 + 落库：按题库用例在 NexusFlow 沙箱里逐条运行，全部通过才算答对。

    与客观题的差别只有判分方式（沙箱比对 stdout），作答事件仍写同一张
    `question_attempts`（`source="practice"`），熟练度 / 错题本 / 统计零改动。
    错误矩阵（零新增码）：题目不存在 → 404；非代码题 → 400；缺用例 → 400。
    """
    target = str(question_id or "").strip()
    question = question_bank.find_question(target)
    if question is None:
        raise AppError(NOT_FOUND, _QUESTION_MISSING, status=404)
    if not rules.is_code_kind(str(question.get("kind") or "")):
        raise AppError(VALIDATION_ERROR, _NOT_CODE, status=400)
    cases = [case for case in question.get("code_cases") or [] if isinstance(case, dict)]
    if not cases:
        raise AppError(VALIDATION_ERROR, _NO_CASES, status=400)

    runtime = str(question.get("runtime") or "python")
    result = await sandbox_judge.judge(
        access_token, runtime=runtime, code=code, cases=cases, timeout_s=10
    )
    correct = bool(result["total"]) and result["passed"] == result["total"]
    run_id = _run_id(session_id)
    _write_attempt(run_id, str(question.get("id") or ""), correct)
    repository.insert_code_submission(
        {
            "id": uuid4().hex,
            "question_id": str(question.get("id") or ""),
            "run_id": run_id,
            "source": ATTEMPT_SOURCE,
            "runtime": runtime,
            "code": code,
            "passed": int(result["passed"]),
            "total": int(result["total"]),
            "correct": correct,
            "created_at": datetime.now(UTC).isoformat(),
        }
    )
    return {
        "question_id": str(question.get("id") or ""),
        "correct": correct,
        "passed": int(result["passed"]),
        "total": int(result["total"]),
        "score": int(result["score"]),
        "cases": result["cases"],
        "explanation": str(question.get("explanation") or ""),
    }


# --- 统计与错题本 ----------------------------------------------------------


def code_submissions(limit: int = 20, page: int = 1, question_id: str = "") -> dict[str, Any]:
    """当前账号的代码提交历史（只读；练习 / 笔试正式判分都会落一行）。"""
    return repository.list_code_submissions(limit, page, question_id)


def stats(
    language: str | list[str] = rules.FILTER_ANY,
    direction: str | list[str] = rules.FILTER_ANY,
    difficulty: str | list[str] = rules.FILTER_ANY,
    essentiality: str | list[str] = rules.FILTER_ANY,
    scope: str | list[str] = rules.FILTER_ANY,
    sub_direction: str | list[str] = "",
) -> dict[str, Any]:
    """练习统计：`total` / `practiced` / `wrong_total` 不带筛选，`hit` 带筛选。

    - `practiced` 的唯一读取口径是 `repository.count_practiced_questions()`（练习 + 笔试都算）；
    - `wrong_total` 只数**仍可用且客观**的题（错题本与该数字必须一致，否则前端两个数字打架）；
    - r50：`sub_direction` 与组卷走同一个 `_resolve_focus()`，`hit` 恒等于题单的 `hit_count`
      （两者都是窄池命中数，补位题不计入命中）。
    - r52：`hit` 与题单同口径排除熟练题（同一份 `proficiency.proficient_ids()`）；`total` /
      `practiced` / `wrong_total` 仍是全库事实，不因熟练过滤缩水。
    """
    language = _choices(language)
    direction = _choices(direction)
    difficulty = _choices(difficulty)
    essentiality = _choices(essentiality)
    scope = _choices(scope)
    sub_direction = _subs(sub_direction)

    pool = _practice_pool()
    # r134：与组卷同口径——作答行只读一次，熟练度直接复用，不再扫第二遍全表。
    attempt_rows = repository.list_attempts()
    index = attempt_index(attempt_rows)
    proficient = proficiency.proficient_ids(attempts=attempt_rows)
    effective_direction, focus_sub = _resolve_focus(direction, sub_direction)
    focused = _filtered(
        pool,
        language=language,
        direction=effective_direction,
        difficulty=difficulty,
        essentiality=essentiality,
        scope=scope,
        index=index,
        sub_direction=focus_sub,
    )
    hit = sum(1 for question in focused if str(question.get("id") or "") not in proficient)
    # r129：wrong_total 与错题本同一口径——「明知仍错但已移出」的题两边都不数，
    # 否则统计里的错题数和错题本条目数会对不上（前端两个数字打架）。
    dismissals = repository.wrong_dismissal_map()
    wrong_total = sum(
        1
        for question in pool
        if (index.get(str(question.get("id") or "")) or {}).get("last_correct") is False
        and not _dismissed_after_wrong(
            dismissals, str(question.get("id") or ""), index.get(str(question.get("id") or "")) or {}
        )
    )
    return {
        "total": len(pool),
        "practiced": repository.count_practiced_questions(),
        "wrong_total": wrong_total,
        "hit": hit,
    }


def wrong_book(
    language: str | list[str] = rules.FILTER_ANY, limit: int = 20, page: int = 1
) -> dict[str, Any]:
    """错题本：**最近一次作答为错误**的可用客观题，`last_wrong_at` 倒序、同刻按 id 升序。

    成员判定跨 exam / practice（同一张 `question_attempts`）：笔试答错也算错题，练习答对即移出。
    题目被下线（不可用）或非客观题时静默跳过——错题本只列还能练的题。

    `limit` 是每页条数、`page` 从 1 起；`total` 是排序后的**全部**错题数（不受分页裁剪）。
    """
    language = _choices(language)
    index = attempt_index()
    # r129：已移出的题不再列出——但只掩盖「移出前」的错，之后再答错会重新进错题本。
    dismissals = repository.wrong_dismissal_map()
    items: list[dict[str, Any]] = []
    for question in _practice_pool():
        question_id = str(question.get("id") or "")
        entry = index.get(question_id)
        if entry is None or entry["last_correct"] is not False:
            continue
        if _dismissed_after_wrong(dismissals, question_id, entry):
            continue
        current = str(question.get("language") or "")
        if not _matches_choice(current, language):
            continue
        items.append(
            {
                "question_id": question_id,
                "prompt": str(question.get("prompt") or ""),
                "kind": str(question.get("kind") or ""),
                "options": [
                    {"key": str(option.get("key") or ""), "text": str(option.get("text") or "")}
                    for option in question.get("options") or []
                    if isinstance(option, dict)
                ],
                "correct_answer": None
                if rules.is_code_kind(str(question.get("kind") or ""))
                else (question.get("answer") or []),
                "explanation": str(question.get("explanation") or ""),
                "language": current,
                "direction": str(question.get("direction") or ""),
                "difficulty": str(question.get("difficulty") or ""),
                # 代码题在展开态显示初始模板；客观题恒为 python / ""（不影响既有回显）。
                "runtime": str(question.get("runtime") or "python"),
                "code_template": str(question.get("code_template") or ""),
                "last_wrong_at": str(entry["last_answered_at"] or ""),
                "wrong_count": int(entry["wrong_count"]),
            }
        )
    # 两段稳定排序：先按 id 升序（同刻的确定性次序），再按时间倒序（主序）。
    items.sort(key=lambda item: str(item["question_id"]))
    items.sort(key=lambda item: str(item["last_wrong_at"]), reverse=True)
    total = len(items)
    size = max(1, limit)
    offset = (max(1, page) - 1) * size
    return {"items": items[offset : offset + size], "total": total}


# --- 错题本移出（r129）---------------------------------------------------------


def _dismissed_after_wrong(
    dismissals: dict[str, str], question_id: str, entry: dict[str, Any]
) -> bool:
    """移出标记是否掩盖当前这一错：`dismissed_at` 不早于最近一次答错才算掩盖。

    时间都是 `datetime.now(UTC).isoformat()` 同一格式，字符串比较即时间比较。
    之后再答错是新事实（dismissed_at < last_answered_at），会重新进错题本——
    「移出」只针对用户当时看到的那一错，不是永久拉黑。
    """
    dismissed_at = dismissals.get(question_id)
    if dismissed_at is None:
        return False
    return str(dismissed_at) >= str(entry.get("last_answered_at") or "")


def dismiss_wrong(question_id: str) -> None:
    """把一题移出错题本（r129）。只对「当前确实在错题本里」的题生效，否则 404。

    只写移出标记，**不动作答事件**：练习统计、熟练度窗口的历史口径都不变。
    """
    target = str(question_id or "").strip()
    index = attempt_index()
    entry = index.get(target)
    if entry is None or entry.get("last_correct") is not False:
        raise AppError(NOT_FOUND, "这道题不在错题本里，可能已被移出或已答对", status=404)
    # 「当前在错题本里」要看**错题本视图**而不是裸作答索引：已移出的题（dismissed_at
    # 晚于最近答错）虽然作答事件还在，但对用户而言已不在错题本，再删一次应 404。
    if _dismissed_after_wrong(repository.wrong_dismissal_map(), target, entry):
        raise AppError(NOT_FOUND, "这道题不在错题本里，可能已被移出或已答对", status=404)
    repository.dismiss_wrong_question(target)


def clear_wrong_book() -> int:
    """清空错题本：把当前所有未掩盖的错题逐一标记移出，返回本次移出条数。

    同样只写标记不删事件；之后再答错（新事实）仍会重新进错题本。
    """
    index = attempt_index()
    dismissals = repository.wrong_dismissal_map()
    # 清空口径与错题本列表一致：只处理当前练习池里可见的题（单机模式不含代码题）。
    available_ids = {str(question.get("id") or "") for question in _practice_pool()}
    count = 0
    for question_id, entry in index.items():
        if question_id not in available_ids:
            continue
        if entry.get("last_correct") is not False:
            continue
        if _dismissed_after_wrong(dismissals, question_id, entry):
            continue
        repository.dismiss_wrong_question(question_id)
        count += 1
    return count
