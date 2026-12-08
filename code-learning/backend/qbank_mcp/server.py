"""题库 MCP 服务端：stdio transport，零网络、零遥测。

启动（在 backend/ 目录）：
    .venv/Scripts/python.exe -m qbank_mcp

工具面刻意分为三层：
1. 只读查询：question_stats / list_closed_sets / search_questions / get_question；
2. 投稿辅助：validate_candidate / duplicate_scan / format_candidate_for_staging /
   submit_candidate / list_candidates（只写 inbox，不碰权威 seed）；
3. 维护动作：check_gate / rebuild_seed（默认 dry-run，真实写盘要显式 confirm）。
"""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from qbank_mcp import tools

server = MCPServer(
    name="skillcoach-question-bank",
    title="SkillCoach 题库",
    description="查询题库、校验题目候选、投稿到 inbox、复核题库字节门禁。",
    instructions=(
        "只读工具可随时调用；submit_candidate 只写候选 inbox，不改权威 seed；"
        "rebuild_seed 默认 dry-run，真实写盘需要显式 confirm=true。"
        "题目方向/难度/题型/语言必须用 list_closed_sets 返回的闭集值。"
    ),
    version="1.0.0",
)


@server.tool()
def question_stats() -> dict:
    return tools.question_stats()


@server.tool()
def list_closed_sets() -> dict:
    return tools.list_closed_sets()


@server.tool()
def search_questions(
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
) -> dict:
    return tools.search_questions(
        direction=direction,
        sub_direction=sub_direction,
        kind=kind,
        difficulty=difficulty,
        essentiality=essentiality,
        language=language,
        source=source,
        keyword=keyword,
        limit=limit,
        offset=offset,
        include_answer=include_answer,
    )


@server.tool()
def get_question(question_id: str, include_answer: bool = False) -> dict:
    return tools.get_question(question_id, include_answer=include_answer)


@server.tool()
def duplicate_scan(prompt: str, exclude_id: str | None = None) -> dict:
    return tools.duplicate_scan(prompt, exclude_id=exclude_id)


@server.tool()
def validate_candidate(candidate: dict) -> dict:
    return tools.validate_candidate(candidate)


@server.tool()
def format_candidate_for_staging(candidate: dict) -> dict:
    return tools.format_candidate_for_staging(candidate)


@server.tool()
def submit_candidate(
    candidate: dict, submitted_by: str = "agent", force: bool = False
) -> dict:
    return tools.submit_candidate(candidate, submitted_by=submitted_by, force=force)


@server.tool()
def list_candidates(limit: int = 20) -> dict:
    return tools.list_candidates(limit=limit)


@server.tool()
def check_gate() -> dict:
    return tools.check_gate()


@server.tool()
def rebuild_seed(dry_run: bool = True, confirm: bool = False) -> dict:
    return tools.rebuild_seed(dry_run=dry_run, confirm=confirm)


@server.resource(
    "qbank://schema",
    name="候选题目格式",
    description="一条候选题必须有哪些字段，以及各字段的闭集来源。",
    mime_type="application/json",
)
def candidate_schema() -> str:
    return json.dumps(
        {
            "required": ["stem", "explanation", "kind", "difficulty"],
            "required_by_kind": {
                "single/multiple/judge": ["options", "answer"],
                "code": ["runtime", "code_cases"],
            },
            "fields": {
                "stem": "题干，至少 8 字",
                "explanation": "解析，不能为空",
                "kind": "single / multiple / judge / code",
                "options": "[{key: 'A'..'F', text: '...'}]，2–6 项（仅客观题）",
                "answer": "单选 'A'；多选 'A,B,D'；判断 '正确'/'错误'（仅客观题）",
                "runtime": "python / node（仅 code）",
                "code_template": "初始代码模板，可省略（仅 code）",
                "code_cases": "[{input_json: '...', expected_stdout: '...'}]，1–8 条（仅 code）",
                "direction": "list_closed_sets().directions 之一，可由 language 推导",
                "sub_direction": "对应 direction 的闭集值，可省略",
                "difficulty": "basic / intermediate / challenge",
                "essentiality": "must_know / advanced / nice_to_know",
                "language": "list_closed_sets().languages 之一，'' 表示通用题",
            },
            "closed_sets_tool": "list_closed_sets",
            "validate_tool": "validate_candidate",
        },
        ensure_ascii=False,
        indent=2,
    )


@server.resource(
    "qbank://workflow",
    name="题库投稿流程",
    description="从候选投稿到正式入库的四步流程与门禁边界。",
    mime_type="text/plain",
)
def workflow() -> str:
    return (
        "1. list_closed_sets 取闭集；\n"
        "2. validate_candidate 校验候选，duplicate_scan 查重；\n"
        "3. submit_candidate 写入 inbox（不会改权威 seed）；\n"
        "4. 维护者把 inbox 候选登记为新 source，刷新门禁常量后调用 "
        "rebuild_seed(dry_run=true) 预览，再 rebuild_seed(false, true) 落盘，最后 check_gate 复核。\n"
        "注意：MCP 不自动改测试常量，这是刻意保留的人工评审闸门。"
    )


@server.prompt()
def contribute_question() -> str:
    """生成一条符合本库口径的新题时应遵循的步骤。"""
    return (
        "你要为 SkillCoach 题库补充一道题。先调用 list_closed_sets 确认闭集，"
        "再调用 question_stats 看现有分布，优先补题量较少的 direction/sub_direction。"
        "按 qbank://schema 的字段格式写候选，调用 validate_candidate 与 duplicate_scan；"
        "通过后调用 submit_candidate 投稿到 inbox。不要直接调用 rebuild_seed，"
        "那是维护者搬运候选到 staging 之后的动作。"
    )
