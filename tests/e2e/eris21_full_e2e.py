#!/usr/bin/env python3
"""Run the ERIS-21 full-stack acceptance pass."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from eris21_core import (  # noqa: E402
    DEFAULT_BASE,
    DEFAULT_DEMO,
    DEFAULT_HA,
    ROOT,
    Runner,
    write_index,
    write_scenario_doc,
)
from eris21_platform import (  # noqa: E402
    admin_boundary,
    admin_platform,
    digital_human,
    ha_cross_replica,
    ha_recovery,
    memory_chat,
    native_speech,
    persona,
    rag_knowledge_base,
    speech_tts,
    speech_unavailable,
    subagent_workflow,
    webhook,
)
from eris21_product import (  # noqa: E402
    account_state,
    career,
    entries,
    exam_report,
    health,
    identity,
    learning,
    resume,
    secondary_learning_surfaces,
)


def git_value(*args: str, fallback: str = "") -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else fallback


def cleanup_profile_fixture(runner: Runner) -> None:
    fixture = getattr(runner, "cleanup_resume", None)
    if not isinstance(fixture, dict):
        return
    resume_id = str(fixture.get("resume_id") or "")
    task_id = str(fixture.get("task_id") or "")
    kb_id = str(fixture.get("kb_id") or "")
    if task_id and kb_id:
        runner.request(
            "DELETE",
            f"{runner.gateway}/v1/tasks/{task_id}?kb_id={kb_id}",
        )
    if resume_id:
        runner.request("DELETE", f"/api/resumes/{resume_id}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--demo-url", default=DEFAULT_DEMO)
    parser.add_argument("--ha-url", default=DEFAULT_HA)
    parser.add_argument(
        "--headed",
        action="store_true",
        help="show Chromium while capturing screenshots",
    )
    parser.add_argument(
        "--only",
        default="",
        help="comma-separated scenario numbers for focused reruns (default: all)",
    )
    args = parser.parse_args()
    selected = {
        int(part.strip())
        for part in args.only.split(",")
        if part.strip()
    }
    single_required = not selected or bool(selected - {20, 21})

    runner = Runner(
        base_url=args.base_url,
        demo_url=args.demo_url,
        ha_url=args.ha_url,
        headless=not args.headed,
    )
    exit_code = 0
    try:
        runner.start_browser()
        if single_required:
            runner.bootstrap_identity()
            runner.login_browser()

        scenario_functions = [
            (1, health),
            (2, entries),
            (3, identity),
            (4, account_state),
            (5, resume),
            (6, career),
            (7, exam_report),
            (8, learning),
            (9, rag_knowledge_base),
            (10, memory_chat),
            (11, subagent_workflow),
            (12, webhook),
            (13, admin_platform),
            (14, speech_tts),
            (15, native_speech),
            (16, speech_unavailable),
            (17, digital_human),
            (18, persona),
            (19, admin_boundary),
            (22, secondary_learning_surfaces),
            (20, ha_cross_replica),
            (21, ha_recovery),
        ]
        scenarios = [
            function(runner)
            for number, function in scenario_functions
            if not selected or number in selected
        ]
        for scenario in scenarios:
            write_scenario_doc(scenario)

        branch = git_value("branch", "--show-current", fallback="unknown")
        head = git_value("rev-parse", "HEAD", fallback="unknown")
        write_index(
            scenarios,
            started=runner.started,
            base_url=runner.base_url,
            head=head,
            branch=branch,
        )
        failed = [item for item in scenarios if item.status == "FAIL"]
        blocked = [item for item in scenarios if item.status == "BLOCKED"]
        print(
            f"ERIS-21 complete: "
            f"{sum(item.status == 'PASS' for item in scenarios)} pass, "
            f"{len(failed)} fail, {len(blocked)} blocked",
            flush=True,
        )
        if failed or blocked:
            exit_code = 1
    finally:
        cleanup_profile_fixture(runner)
        runner.close_browser()
        runner.client.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
