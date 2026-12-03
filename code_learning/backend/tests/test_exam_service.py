"""笔试链（AC-4）：组卷配比、本地判分口径、服务端计时。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core import repository
from app.core.errors import NOT_FOUND, AppError
from app.schemas import ExamAnswers, ExamResult
from app.services.assessment import exam as exam_service
from app.services.report import rules

OBJECTIVE_KINDS = frozenset(rules.OBJECTIVE_KINDS)  # 闭集只在 rules.py：测试不得再抄一份字面量

SINGLE = {
    "id": "t-single",
    "kind": "single",
    "direction": "前端",
    "prompt": "哪个 Hook 负责副作用？",
    "options": [{"key": "A", "text": "useMemo"}, {"key": "B", "text": "useEffect"}],
    "answer": ["B"],
    "difficulty": "basic",
}

MULTIPLE = {
    "id": "t-multiple",
    "kind": "multiple",
    "direction": "计算机基础",
    "prompt": "下列哪些属于进程间通信方式？",
    "options": [
        {"key": "A", "text": "管道"},
        {"key": "B", "text": "共享内存"},
        {"key": "C", "text": "消息队列"},
        {"key": "D", "text": "闭包"},
    ],
    "answer": ["A", "B", "C"],
    "difficulty": "challenge",
}

TEXT = {
    "id": "t-text",
    "kind": "text",
    "direction": "后端",
    "prompt": "简述索引失效的常见原因",
    "options": [],
    "answer": [],
    "difficulty": "basic",
}


def _paper(tmp_db: Any, profile_factory: Any) -> Any:
    profile = profile_factory()
    repository.insert_profile(profile)
    return exam_service.create_run(profile.id)


def _seed_map(seed_questions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in seed_questions}


def _objective_ids(paper: Any) -> list[str]:
    return [q.id for q in paper.questions if q.kind in OBJECTIVE_KINDS]


# --- 组卷 -----------------------------------------------------------------


def test_paper_meets_quantity_floor(
    tmp_db: Any, profile_factory: Any, seed_questions: list[dict[str, Any]]
) -> None:
    paper = _paper(tmp_db, profile_factory)
    kinds = [q.kind for q in paper.questions]
    assert len(paper.questions) >= rules.MIN_EXAM_QUESTIONS
    assert len(paper.questions) <= rules.MAX_EXAM_QUESTIONS
    assert sum(1 for kind in kinds if kind in OBJECTIVE_KINDS) >= rules.MIN_OBJECTIVE_QUESTIONS
    assert len({q.id for q in paper.questions}) == len(paper.questions)


def test_paper_caps_challenge_ratio(
    tmp_db: Any, profile_factory: Any, seed_questions: list[dict[str, Any]]
) -> None:
    paper = _paper(tmp_db, profile_factory)
    seeds = _seed_map(seed_questions)
    challenge = [
        q.id
        for q in paper.questions
        if seeds.get(q.id, {}).get("difficulty") == "challenge"
    ]
    assert len(challenge) <= rules.max_challenge_count(len(paper.questions))


def test_paper_never_leaks_answers(
    tmp_db: Any, profile_factory: Any, seed_questions: list[dict[str, Any]]
) -> None:
    paper = _paper(tmp_db, profile_factory)
    for question in paper.questions:
        assert set(question.model_dump()) == {
            "id",
            "kind",
            "direction",
            "prompt",
            "options",
            "runtime",
            "code_template",
            "sample_input_json",
            "sample_expected_stdout",
        }


def test_create_paper_unknown_profile_404(tmp_db: Any) -> None:
    with pytest.raises(AppError) as excinfo:
        exam_service.create_run("no-such-profile")
    assert excinfo.value.code == NOT_FOUND


# --- 判分口径（口径争议用用例钉死） ---------------------------------------


def test_grading_single_choice() -> None:
    assert exam_service.grade_objective(SINGLE, "B") is True
    assert exam_service.grade_objective(SINGLE, ["B"]) is True
    assert exam_service.grade_objective(SINGLE, "A") is False
    assert exam_service.grade_objective(SINGLE, None) is False


def test_grading_multiple_requires_exact_set() -> None:
    assert exam_service.grade_objective(MULTIPLE, ["A", "B", "C"]) is True
    assert exam_service.grade_objective(MULTIPLE, ["C", "A", "B"]) is True  # 顺序无关
    assert exam_service.grade_objective(MULTIPLE, ["A", "B"]) is False  # 少选即错
    assert exam_service.grade_objective(MULTIPLE, ["A", "B", "C", "D"]) is False  # 多选即错


def test_text_question_is_not_graded() -> None:
    assert not exam_service.grade_objective(TEXT, "建立联合索引并避免隐式转换")
    assert not exam_service.grade_objective(TEXT, None)


def test_client_cannot_supply_timing() -> None:
    """`elapsed_s` 必须由服务端算：请求模型里根本没有时间字段。"""
    fields = set(ExamAnswers.model_fields)
    assert fields == {"answers"}
    assert not {"elapsed_s", "started_at", "submitted_at"} & fields


# --- 提交判分 -------------------------------------------------------------


def test_submit_all_objective_correct_scores_full_marks(
    tmp_db: Any, profile_factory: Any, seed_questions: list[dict[str, Any]]
) -> None:
    paper = _paper(tmp_db, profile_factory)
    seeds = _seed_map(seed_questions)
    answers: dict[str, list[str] | str] = {
        q.id: (seeds[q.id]["answer"] if q.kind in OBJECTIVE_KINDS else "简答：先建索引再看执行计划")
        for q in paper.questions
    }
    result = asyncio.run(exam_service.submit_run(paper.run_id, answers))

    assert isinstance(result, ExamResult)
    assert result.objective_total >= rules.MIN_OBJECTIVE_QUESTIONS
    assert result.correct_count == result.objective_total
    assert result.total == 100.0
    for item in result.per_question:
        assert item.correct is True


def test_total_scales_with_correct_count(
    tmp_db: Any, profile_factory: Any, seed_questions: list[dict[str, Any]]
) -> None:
    paper = _paper(tmp_db, profile_factory)
    seeds = _seed_map(seed_questions)
    objective = _objective_ids(paper)
    answers: dict[str, list[str] | str] = {qid: ["Z"] for qid in objective}
    answers[objective[0]] = seeds[objective[0]]["answer"]

    result = asyncio.run(exam_service.submit_run(paper.run_id, answers))

    assert result.correct_count == 1
    assert result.total == round(1 / result.objective_total * 100, 1)


def test_elapsed_seconds_is_server_side(
    tmp_db: Any, profile_factory: Any
) -> None:
    paper = _paper(tmp_db, profile_factory)
    stored = repository.get_run(paper.run_id)
    assert stored is not None
    payload = dict(stored["payload"])
    payload["started_at"] = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
    repository.save_run(paper.run_id, payload, repository.RUN_RUNNING)

    result = asyncio.run(exam_service.submit_run(paper.run_id, {}))

    assert 25.0 <= result.elapsed_s <= 90.0


def test_submit_unknown_run_404(tmp_db: Any) -> None:
    with pytest.raises(AppError) as excinfo:
        asyncio.run(exam_service.submit_run("no-such-run", {}))
    assert excinfo.value.code == NOT_FOUND


def test_code_question_is_graded_by_sandbox(
    tmp_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """卷面含代码题时：沙箱全部用例通过才得分，并与客观题一起计入总分。"""
    code_question = {
        "id": "q-code",
        "kind": "code",
        "direction": "算法与数据结构",
        "prompt": "输出 ok",
        "options": [],
        "answer": [],
        "difficulty": "basic",
        "essentiality": "must_know",
        "runtime": "python",
        "code_cases": [{"input_json": "{}", "expected_stdout": "ok"}],
    }
    objective = {
        "id": "q-obj",
        "kind": "single",
        "direction": "前端",
        "prompt": "哪个 Hook 负责副作用？",
        "options": [{"key": "A", "text": "useMemo"}, {"key": "B", "text": "useEffect"}],
        "answer": ["B"],
        "difficulty": "basic",
    }
    payload = {
        "questions": [objective, code_question],
        "started_at": datetime.now(UTC).isoformat(),
    }
    repository.insert_run("run-code-1", "exam", "p1", payload)

    seen: dict[str, Any] = {}

    async def fake_judge(access_token: str, **_kwargs: Any) -> dict[str, Any]:
        seen["token"] = access_token
        return {
            "passed": 1,
            "total": 1,
            "score": 100,
            "cases": [
                {
                    "index": 1,
                    "ok": True,
                    "expected": "ok",
                    "actual": "ok",
                    "stderr": "",
                    "error": "",
                }
            ],
        }

    monkeypatch.setattr(exam_service.sandbox_judge, "judge", fake_judge)
    assert exam_service.has_code_question("run-code-1") is True

    result = asyncio.run(
        exam_service.submit_run(
            "run-code-1",
            {"q-obj": ["B"], "q-code": "print('ok')"},
            access_token="svc-token",
        )
    )

    assert seen["token"] == "svc-token"
    assert (result.correct_count, result.objective_total) == (1, 1)
    assert (result.code_passed, result.code_total) == (1, 1)
    assert result.total == 100.0
    assert len(result.per_question) == 2
    code_result = next(item for item in result.per_question if item.question_id == "q-code")
    assert code_result.cases and code_result.cases[0].ok is True
    submissions = repository.list_code_submissions()
    exam_subs = [
        item
        for item in submissions["items"]
        if item["source"] == "exam" and item["question_id"] == "q-code"
    ]
    assert len(exam_subs) == 1
    assert exam_subs[0]["code"] == "print('ok')"
