"""代码判分：按测试用例在 NexusFlow 沙箱里逐条运行并比对标准输出。

判分口径（刻意简单、可解释）：

- 一个用例 = 一份 `/tmp/input.json` + 一段期望的标准输出；
- 每行去掉行尾空白、忽略末尾空行后逐行全等才算通过（不忽略中间空行）；
- 通过率 = 通过数 / 用例数，取整到百分数；不做加权、不做部分分；
- 串行执行（不并发打沙箱），单个用例超时由网关的 `timeout_seconds` 截断。
"""

from __future__ import annotations

from typing import Any

from fastapi import Request

from app.core import nf_auth
from app.core.config import get_settings
from app.core.errors import FORBIDDEN, NOT_IMPLEMENTED, AppError
from app.services import nexusflow


def resolve_access_token(request: Request) -> str:
    """沙箱令牌的唯一出口：服务令牌优先，其次当前用户的 NexusFlow 令牌。

    融合开关关闭时明确 503（单机模式没有沙箱，不静默改用其它实现）；
    两种令牌都没有时给可执行的中文提示，而不是把权限问题说成知识库越权。
    """
    settings = get_settings()
    if not settings.nexusflow_enabled:
        raise AppError(
            NOT_IMPLEMENTED, "代码沙箱仅在融合模式可用（NEXUSFLOW_ENABLED=true）", status=503
        )
    token = settings.nexusflow_service_token.strip() or nf_auth.token_from_request(request)
    if not token:
        raise AppError(
            FORBIDDEN, "当前登录方式没有 NexusFlow 令牌，无法运行代码沙箱", status=403
        )
    return token


def map_gateway_error(exc: AppError) -> AppError:
    """把网关的 403 换成「配置服务令牌」的可执行提示（其余错误原样上抛）。"""
    if exc.code == FORBIDDEN:
        return AppError(
            FORBIDDEN,
            "当前账号没有沙箱执行权限，请配置 NEXUSFLOW_SERVICE_TOKEN 后重试",
            status=403,
        )
    return exc


def normalize_output(text: str) -> str:
    """判分用的输出归一：统一换行、去每行行尾空白、去末尾空行。"""
    lines = [
        line.rstrip()
        for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


async def judge(
    access_token: str,
    *,
    runtime: str,
    code: str,
    cases: list[dict[str, str]],
    timeout_s: int = 10,
) -> dict[str, Any]:
    """逐条运行并返回 `{passed, total, score, cases}`。"""
    results: list[dict[str, Any]] = []
    passed = 0
    for index, case in enumerate(cases, start=1):
        expected = normalize_output(case.get("expected_stdout", ""))
        run = await nexusflow.execute_sandbox(
            access_token,
            runtime=runtime,
            code=code,
            input_json=case.get("input_json", ""),
            timeout_s=timeout_s,
        )
        actual = normalize_output(run["stdout"])
        ok = bool(run["success"]) and run["error"] == "" and actual == expected
        if ok:
            passed += 1
        results.append(
            {
                "index": index,
                "ok": ok,
                "expected": expected,
                "actual": actual,
                "stderr": run["stderr"],
                "error": run["error"],
            }
        )
    total = len(cases)
    return {
        "passed": passed,
        "total": total,
        "score": round(passed * 100 / total) if total else 0,
        "cases": results,
    }
