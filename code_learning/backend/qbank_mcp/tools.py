"""题库 MCP 工具实现（纯逻辑层，不依赖 MCP SDK，便于在 CI 直接测）。

设计口径：
- 读操作一律走 `question_bank.load_seed()`，绝不连库、绝不写库；
- 闭集只引用 `report/rules.py` 与 `question_merge.py` 的既有常量，不在本文件复述；
- 候选投稿只追加到 `docs/question-bank-staging/inbox/`，不触碰权威 seed；
- `rebuild_seed()` 是唯一的写工具，默认 dry-run，且只委托 `question_merge.write()`。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.services.assessment import question_bank, question_merge, question_shuffle
from app.services.report import rules

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_ROOT.parent
INBOX_PATH = (
    _REPO_ROOT / "docs" / "question-bank-staging" / "inbox" / "mcp-candidates.jsonl"
)

# 借用已登记来源的归一化口径校验候选：只取校验结果，丢弃生成的 id。
# 这样不新增来源、不改 SOURCES / ID_PREFIX，也不会让题库门禁漂移。
_VALIDATION_SOURCE = "kb-expand"


def _rows() -> list[dict[str, Any]]:
    """读权威 seed 的可用题（不连库、不写文件）。"""
    return question_bank.load_seed()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _haystack(row: dict[str, Any]) -> str:
    options = row.get("options") or []
    option_text = " ".join(
        _text(option.get("text")) for option in options if isinstance(option, dict)
    )
    return " ".join(
        (
            _text(row.get("prompt")),
            _text(row.get("explanation")),
            option_text,
            _text(row.get("direction")),
            _text(row.get("sub_direction")),
        )
    ).lower()


def question_stats() -> dict[str, Any]:
    """统计权威 seed 的题量与分布，并给出文件摘要，供 Agent 判断题库现状。"""
    rows = _rows()
    raw = Path(question_bank.SEED_PATH).read_bytes()

    def counted(field: str, default: str = "") -> dict[str, int]:
        counter: Counter[str] = Counter(_text(row.get(field)) or default for row in rows)
        return dict(sorted(counter.items()))

    source_counter: Counter[str] = Counter(
        _text(row.get("source")) or "seed" for row in rows
    )
    return {
        "total": len(rows),
        "seed_bytes": len(raw),
        "seed_sha256": hashlib.sha256(raw).hexdigest(),
        "by_source": dict(sorted(source_counter.items())),
        "by_direction": counted("direction"),
        "by_sub_direction": counted("sub_direction", "(未标注)"),
        "by_kind": counted("kind"),
        "by_difficulty": counted("difficulty"),
        "by_essentiality": counted("essentiality"),
        "by_language": counted("language", "(通用)"),
    }


def list_closed_sets() -> dict[str, Any]:
    """列出题库全部闭集：方向/子方向/难度/必备度/题型/语言/来源与 ID 前缀。"""
    return {
        "directions": list(rules.DIRECTIONS),
        "sub_directions": {
            direction: list(values) for direction, values in rules.SUBDIRECTIONS.items()
        },
        "difficulties": list(rules.DIFFICULTIES),
        "essentialities": list(rules.ESSENTIALITIES),
        "kinds": list(rules.QUESTION_KINDS),
        "languages": list(rules.LANGUAGES),
        "sources": list(question_merge.SOURCES),
        "id_prefixes": dict(question_merge.ID_PREFIX),
        "note": "新增题目只能用上述闭集值；legacy 260 行没有 source 字段，统计时按 seed 计。",
    }


def search_questions(
    *,
    direction: str | None = None,
    sub_direction: str | None = None,
    kind: str | None = None,
    difficulty: str | None = None,
    essentiality: str | None = None,
    language: str | None = None,
    source: str | None = None,
    keyword: str | None = None,
    limit: int = 20,
    offset: int = 0,
    include_answer: bool = False,
) -> dict[str, Any]:
    """按标签与关键词检索题目；默认不返回答案和解析，需显式 include_answer=true。"""
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    needle = _text(keyword).lower()

    def matched(row: dict[str, Any]) -> bool:
        checks = (
            ("direction", direction),
            ("sub_direction", sub_direction),
            ("kind", kind),
            ("difficulty", difficulty),
            ("essentiality", essentiality),
            ("language", language),
        )
        for field, expected in checks:
            if expected is not None and _text(row.get(field)) != _text(expected):
                return False
        if source is not None and (_text(row.get("source")) or "seed") != _text(source):
            return False
        return not (needle and needle not in _haystack(row))

    rows = [row for row in _rows() if matched(row)]
    items: list[dict[str, Any]] = []
    for row in rows[offset : offset + limit]:
        item = {
            key: value
            for key, value in row.items()
            if key not in ("answer", "explanation", "code_cases")
        }
        if include_answer:
            item["answer"] = row.get("answer")
            item["explanation"] = row.get("explanation", "")
            if _text(row.get("kind")) == rules.CODE_KIND:
                item["code_cases"] = row.get("code_cases") or []
        items.append(item)
    return {
        "total": len(rows),
        "offset": offset,
        "limit": limit,
        "answers_included": bool(include_answer),
        "items": items,
    }


def get_question(question_id: str, *, include_answer: bool = False) -> dict[str, Any]:
    """按 ID 取单题；默认不返回答案和解析。"""
    target = _text(question_id)
    for row in _rows():
        if _text(row.get("id")) == target:
            item = dict(row)
            if not include_answer:
                item.pop("answer", None)
                item.pop("explanation", None)
                item.pop("code_cases", None)
            return {"found": True, "question": item}
    return {"found": False, "question_id": target}


def duplicate_scan(prompt: str, *, exclude_id: str | None = None) -> dict[str, Any]:
    """用题库合并脚本的同款归一化与 2-gram Jaccard 阈值查字面/近重复题。"""
    target = question_merge.normalize_prompt(_text(prompt))
    if not target:
        return {"ok": False, "error": "题干不能为空", "matches": []}
    literal: list[dict[str, Any]] = []
    near: list[dict[str, Any]] = []
    for row in _rows():
        qid = _text(row.get("id"))
        if exclude_id and qid == _text(exclude_id):
            continue
        existing = question_merge.normalize_prompt(_text(row.get("prompt")))
        if existing == target:
            literal.append({"id": qid, "prompt": row.get("prompt", "")})
            continue
        score = question_merge.ngram_jaccard(target, existing)
        if score >= question_merge.NEAR_DUP_JACCARD:
            near.append(
                {
                    "id": qid,
                    "score": round(score, 4),
                    "prompt": row.get("prompt", ""),
                }
            )
    near.sort(key=lambda item: item["score"], reverse=True)
    return {
        "ok": True,
        "threshold": question_merge.NEAR_DUP_JACCARD,
        "literal": literal[:20],
        "literal_count": len(literal),
        "near": near[:20],
        "near_count": len(near),
    }


def validate_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    """校验一条候选素材（stem/options/answer 格式），返回归一化结果但不生成 ID。"""
    errors: list[str] = []
    if not isinstance(candidate, dict):
        return {"ok": False, "errors": ["候选必须是 JSON 对象"], "normalized": None}

    prompt = _text(candidate.get("stem"))
    explanation = _text(candidate.get("explanation"))
    if len(prompt) < 8:
        errors.append("stem 至少 8 个字")
    if not explanation:
        errors.append("explanation 不能为空")
    kind = _text(candidate.get("kind"))
    if kind not in rules.QUESTION_KINDS:
        errors.append(f"kind 必须是 {list(rules.QUESTION_KINDS)} 之一")
    difficulty = _text(candidate.get("difficulty")) or rules.DIFFICULTIES[0]
    if difficulty not in rules.DIFFICULTIES:
        errors.append(f"difficulty 必须是 {list(rules.DIFFICULTIES)} 之一")
    language = _text(candidate.get("language"))
    if language not in rules.LANGUAGES:
        errors.append("language 不在闭集内")
    direction = _text(candidate.get("direction")) or (
        rules.direction_of_language(language) or ""
    )
    if direction not in rules.DIRECTIONS:
        errors.append("direction 不在闭集内，且无法由 language 推导")
    sub_direction = _text(candidate.get("sub_direction"))
    if sub_direction and not rules.is_valid_sub_direction(direction, sub_direction):
        errors.append("sub_direction 不属于该 direction")

    if kind == rules.CODE_KIND:
        runtime = _text(candidate.get("runtime")) or "python"
        if runtime not in ("python", "node"):
            errors.append("runtime 必须是 python / node 之一")
        template = candidate.get("code_template")
        if template is not None and not isinstance(template, str):
            errors.append("code_template 必须是字符串")
        cases = candidate.get("code_cases")
        if not isinstance(cases, list) or not cases:
            errors.append("code_cases 必须是非空数组")
        elif len(cases) > 8:
            errors.append("code_cases 最多 8 条")
        else:
            for index, case in enumerate(cases, start=1):
                if (
                    not isinstance(case, dict)
                    or not isinstance(case.get("input_json"), str)
                    or not isinstance(case.get("expected_stdout"), str)
                ):
                    errors.append(
                        f"code_cases 第 {index} 条需包含字符串 input_json / expected_stdout"
                    )
    else:
        options = candidate.get("options")
        if not isinstance(options, list):
            errors.append("options 必须是数组")
        else:
            keys = [
                _text(option.get("key")).upper()
                for option in options
                if isinstance(option, dict)
            ]
            if len(keys) != len(options) or not 2 <= len(keys) <= 6:
                errors.append("options 需 2–6 项且每项都有唯一 key")

    normalized = question_merge.normalize_record(candidate, _VALIDATION_SOURCE, 1)
    if normalized is None:
        if not errors:
            errors.append("未通过题库归一化校验：检查 kind / 选项 / 答案 / 语言是否自洽")
        normalized = None
    else:
        normalized.pop("id", None)
        normalized["source"] = "(投稿时由维护者登记)"

    return {"ok": not errors and normalized is not None, "errors": errors, "normalized": normalized}


def format_candidate_for_staging(candidate: dict[str, Any]) -> dict[str, Any]:
    """把已校验候选转成可直接粘进 staging 素材文件的形状（answer 回到字符串）。"""
    result = validate_candidate(candidate)
    if not result["ok"]:
        return {"ok": False, "errors": result["errors"], "staging": None}
    row = result["normalized"] or {}
    if row.get("kind") == rules.CODE_KIND:
        staging: dict[str, Any] = {
            "direction": row.get("direction"),
            "sub_direction": row.get("sub_direction", ""),
            "language": row.get("language", ""),
            "kind": rules.CODE_KIND,
            "difficulty": row.get("difficulty"),
            "essentiality": row.get("essentiality"),
            "stem": row.get("prompt"),
            "runtime": row.get("runtime") or "python",
            "code_template": row.get("code_template") or "",
            "code_cases": row.get("code_cases") or [],
            "explanation": row.get("explanation"),
        }
        return {
            "ok": True,
            "staging": staging,
            "note": "入库还需维护者在 question_merge 登记 source/文件/前缀并刷新门禁常量。",
        }
    answer = list(row.get("answer") or [])
    if row.get("kind") == "judge":
        answer_text = "正确" if answer == ["A"] else "错误"
    else:
        answer_text = ",".join(answer)
    staging = {
        "direction": row.get("direction"),
        "sub_direction": row.get("sub_direction", ""),
        "language": row.get("language", ""),
        "kind": row.get("kind"),
        "difficulty": row.get("difficulty"),
        "essentiality": row.get("essentiality"),
        "stem": row.get("prompt"),
        "options": row.get("options"),
        "answer": answer_text,
        "explanation": row.get("explanation"),
    }
    return {
        "ok": True,
        "staging": staging,
        "note": "入库还需维护者在 question_merge 登记 source/文件/前缀并刷新门禁常量。",
    }


def submit_candidate(
    candidate: dict[str, Any], *, submitted_by: str = "agent", force: bool = False
) -> dict[str, Any]:
    """校验候选并追加到 inbox（不写权威 seed）。发现重复时默认拒绝，force 可带标记收录。"""
    result = validate_candidate(candidate)
    if not result["ok"]:
        return {"ok": False, "stage": "validate", "errors": result["errors"]}

    dup = duplicate_scan(_text(candidate.get("stem")))
    has_duplicate = bool(dup.get("literal_count") or dup.get("near_count"))
    if has_duplicate and not force:
        return {
            "ok": False,
            "stage": "duplicate",
            "message": "命中字面/近重复题，确认要收录请再次提交并设 force=true",
            "literal_count": dup.get("literal_count"),
            "near_count": dup.get("near_count"),
            "near": dup.get("near", [])[:5],
        }

    record = {
        "submitted_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "submitted_by": _text(submitted_by)[:80].replace("\n", " ") or "agent",
        "force": bool(force),
        "candidate": candidate,
        "normalized": result.get("normalized"),
        "duplicate_scan": {
            "literal_count": dup.get("literal_count", 0),
            "near_count": dup.get("near_count", 0),
        },
    }
    INBOX_PATH.parent.mkdir(parents=True, exist_ok=True)
    existing = 0
    if INBOX_PATH.is_file():
        existing = sum(1 for line in INBOX_PATH.read_text(encoding="utf-8").splitlines() if line)
    with INBOX_PATH.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return {
        "ok": True,
        "inbox": str(INBOX_PATH),
        "line": existing + 1,
        "total_candidates": existing + 1,
        "force": bool(force),
    }


def list_candidates(*, limit: int = 20) -> dict[str, Any]:
    """按提交顺序倒序读取 inbox 中的候选题（默认最多 20 条）。"""
    limit = max(1, min(int(limit), 100))
    if not INBOX_PATH.is_file():
        return {"total": 0, "items": []}
    records: list[dict[str, Any]] = []
    for line in INBOX_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return {"total": len(records), "items": list(reversed(records))[:limit]}


def check_gate() -> dict[str, Any]:
    """只读复核题库字节门禁（question_merge / question_shuffle）与当前可用题量。"""
    merge_ok = question_merge.check()
    shuffle_ok = question_shuffle.check()
    return {
        "ok": merge_ok and shuffle_ok,
        "question_merge_check": merge_ok,
        "question_shuffle_check": shuffle_ok,
        "usable_questions": len(_rows()),
        "seed_path": str(question_bank.SEED_PATH),
    }


def rebuild_seed(*, dry_run: bool = True, confirm: bool = False) -> dict[str, Any]:
    """重算权威 seed：默认只干跑；真正写盘需 dry_run=false 且 confirm=true。"""
    if dry_run:
        rows, stats = question_merge.build_seed()
        expected = question_merge.dumps(rows).encode("utf-8")
        current = Path(question_bank.SEED_PATH).read_bytes()
        return {
            "dry_run": True,
            "changed": current != expected,
            "would_write_bytes": len(expected),
            "current_bytes": len(current),
            "total": len(rows),
            "added": int((stats.get("total") or {}).get("added", 0)),
        }
    if not confirm:
        return {
            "ok": False,
            "error": "真实写盘需同时传 dry_run=false 与 confirm=true",
        }
    report = question_merge.write()
    return {"ok": True, "dry_run": False, "report": report}
