"""r155：题库 MCP 工具层测试（不依赖 MCP SDK，CI 可直接跑）。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from qbank_mcp import tools

from app.services.assessment import question_bank

CANDIDATE = {
    "direction": "AI 工程",
    "sub_direction": "LLM 与 RAG",
    "language": "",
    "kind": "single",
    "difficulty": "basic",
    "essentiality": "must_know",
    "stem": "在气隙部署的 RAG 服务里，题库 MCP 工具如何保证不产生遥测外联？请选择最准确的一项。",
    "options": [
        {"key": "A", "text": "只提供本地 stdio 工具，服务端不主动发起网络请求"},
        {"key": "B", "text": "每次调用都向中心服务上报题目分布"},
    ],
    "answer": "A",
    "explanation": "气隙口径要求运行期零出网，题库 MCP 的所有工具都在本地进程完成。",
}


def test_stats_uses_authoritative_seed() -> None:
    stats = tools.question_stats()
    assert stats["total"] == len(question_bank.load_seed())
    raw = Path(question_bank.SEED_PATH).read_bytes()
    assert stats["seed_bytes"] == len(raw)
    assert stats["seed_sha256"] == hashlib.sha256(raw).hexdigest()
    assert stats["by_source"]["seed"] == 260


def test_closed_sets_expose_single_source() -> None:
    sets = tools.list_closed_sets()
    assert "AI 工程" in sets["directions"]
    assert "LLM 与 RAG" in sets["sub_directions"]["AI 工程"]
    assert sets["kinds"] == ["single", "multiple", "judge"]
    assert "retrieval" in sets["sources"]


def test_search_hides_answers_unless_requested() -> None:
    plain = tools.search_questions(direction="AI 工程", limit=3)
    assert plain["total"] > 0
    assert plain["answers_included"] is False
    assert all("answer" not in item and "explanation" not in item for item in plain["items"])

    full = tools.search_questions(direction="AI 工程", limit=3, include_answer=True)
    assert full["answers_included"] is True
    assert all("answer" in item for item in full["items"])


def test_get_question() -> None:
    first = question_bank.load_seed()[0]
    found = tools.get_question(str(first["id"]))
    assert found["found"] is True
    assert "answer" not in found["question"]
    assert tools.get_question("no-such-id")["found"] is False


def test_validate_and_format_candidate() -> None:
    result = tools.validate_candidate(CANDIDATE)
    assert result["ok"] is True, result["errors"]
    assert "id" not in result["normalized"]

    formatted = tools.format_candidate_for_staging(CANDIDATE)
    assert formatted["ok"] is True
    assert formatted["staging"]["stem"] == CANDIDATE["stem"]
    assert formatted["staging"]["answer"] == "A"

    bad = tools.validate_candidate({**CANDIDATE, "kind": "text"})
    assert bad["ok"] is False
    assert any("kind" in error for error in bad["errors"])


def test_duplicate_scan_detects_literal_copy() -> None:
    prompt = question_bank.load_seed()[0]["prompt"]
    result = tools.duplicate_scan(str(prompt))
    assert result["ok"] is True
    assert result["literal_count"] >= 1
    assert result["literal"][0]["prompt"] == prompt


def test_submit_candidate_writes_inbox_and_refuses_duplicates(
    monkeypatch, tmp_path: Path
) -> None:
    inbox = tmp_path / "inbox.jsonl"
    monkeypatch.setattr(tools, "INBOX_PATH", inbox)
    monkeypatch.setattr(
        tools,
        "duplicate_scan",
        lambda prompt, **kwargs: {"literal_count": 0, "near_count": 0},
    )

    first = tools.submit_candidate(CANDIDATE, submitted_by="test-agent")
    assert first["ok"] is True
    assert first["line"] == 1
    records = [json.loads(line) for line in inbox.read_text(encoding="utf-8").splitlines()]
    assert records[0]["submitted_by"] == "test-agent"
    assert records[0]["candidate"]["stem"] == CANDIDATE["stem"]

    monkeypatch.setattr(
        tools,
        "duplicate_scan",
        lambda prompt, **kwargs: {
            "literal_count": 1,
            "near_count": 0,
            "near": [{"id": "x", "score": 1.0, "prompt": prompt}],
        },
    )
    refused = tools.submit_candidate(CANDIDATE)
    assert refused["ok"] is False
    assert refused["stage"] == "duplicate"

    forced = tools.submit_candidate(CANDIDATE, force=True)
    assert forced["ok"] is True
    assert forced["total_candidates"] == 2

    listed = tools.list_candidates(limit=10)
    assert listed["total"] == 2
    assert listed["items"][0]["force"] is True


def test_byte_gates_are_clean() -> None:
    gate = tools.check_gate()
    assert gate["ok"] is True
    assert gate["question_merge_check"] is True
    assert gate["question_shuffle_check"] is True

    preview = tools.rebuild_seed(dry_run=True)
    assert preview["dry_run"] is True
    assert preview["changed"] is False
