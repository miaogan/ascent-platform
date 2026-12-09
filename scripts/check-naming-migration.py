#!/usr/bin/env python3
"""核验命名迁移清单与 Git 历史是否一致。"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_DOC = ROOT / "docs" / "naming-migration.md"

RENAME_COMMIT = "aa6a58b364d99df5dc86dd691342e2312fc24319"
IMPORT_COMMITS = (
    "1a0dd8a46f2c15afcd86037ba69274380bdcda75",
    "d013a576d987f2e61361c25e8f6fb6a2d1054733",
)
REQUIRED_IMPORT_COMMIT = IMPORT_COMMITS[1]
IMPORTED_PATHS = (
    "alt-cunningham/docs/scripts.md",
    "alt-cunningham/docs/user-guide.md",
    "alt-cunningham/ldt-mvp/docs/evidence/lipsync-check.csv",
    "alt-cunningham/ldt-mvp/services/singing/rvc-pipeline.md",
)
CURRENT_IMPORTED_PATHS = (
    "digital-human/docs/current/scripts.md",
    "digital-human/docs/current/user-guide.md",
    "digital-human/docs/evidence/backend-runtime/lipsync-check.csv",
    "digital-human/backend/services/singing/rvc-pipeline.md",
)
IMPORTED_OLD_SPELLINGS = (
    "alt-cunningham/docs/SCRIPTS.md",
    "alt-cunningham/docs/USER-GUIDE.md",
    "alt-cunningham/ldt-mvp/docs/evidence/lipsync_check.csv",
    "alt-cunningham/ldt-mvp/services/singing/RVC_PIPELINE.md",
)
STALE_PATH_REFERENCES = (
    "alt-cunningham/ldt-mvp/tests/lipsync-check.csv",
    "alt-cunningham/ldt-mvp/tests/lipsync_check.csv",
    "ldt-mvp/tests/lipsync-check.csv",
    "ldt-mvp/tests/lipsync_check.csv",
    "tests/lipsync-check.csv",
    "tests/lipsync_check.csv",
)
TOP_LEVEL_RENAME_SECTION = "## 2026-12-08 顶层产品目录改名"
TOP_LEVEL_RENAMES = {
    ("alt-cunningham/", "digital-human/"),
    ("NexusFlow/", "nexus-flow/"),
    ("code_learning/", "code-learning/"),
}
ERIS44_SECTION = "## 2026-12-08 Digital Human 语义化目录迁移"
ERIS44_RENAMES = {
    ("digital-human/ldt-mvp-desktop/", "digital-human/frontend/"),
    ("digital-human/ldt-mvp/", "digital-human/backend/"),
    ("digital-human/ldt-mvp/orchestrator/", "digital-human/control-plane/"),
    ("digital-human/start-dev.sh", "digital-human/scripts/start-dev.sh"),
    ("digital-human/start-dev.bat", "digital-human/scripts/start-dev.bat"),
    ("digital-human/stop-dev.sh", "digital-human/scripts/stop-dev.sh"),
    ("digital-human/stop-dev.bat", "digital-human/scripts/stop-dev.bat"),
    ("digital-human/docs/import-provenance.md", "digital-human/docs/current/import-provenance.md"),
    ("digital-human/docs/live2d-avatar.md", "digital-human/docs/current/live2d-avatar.md"),
    ("digital-human/docs/live2d-scenarios.md", "digital-human/docs/current/live2d-scenarios.md"),
    ("digital-human/docs/persona-evolution.md", "digital-human/docs/current/persona-evolution.md"),
    ("digital-human/docs/persona-management.md", "digital-human/docs/current/persona-management.md"),
    ("digital-human/docs/scripts.md", "digital-human/docs/current/scripts.md"),
    ("digital-human/docs/user-guide.md", "digital-human/docs/current/user-guide.md"),
    ("digital-human/ldt-mvp/docs/avatar-media-output.md", "digital-human/docs/current/avatar-media-output.md"),
    ("digital-human/ldt-mvp/docs/capture-sop.md", "digital-human/docs/current/capture-sop.md"),
    ("digital-human/ldt-mvp/docs/obs-checklist.md", "digital-human/docs/current/obs-checklist.md"),
    ("digital-human/ldt-mvp/docs/rbac-matrix.md", "digital-human/docs/current/rbac-matrix.md"),
    ("digital-human/ldt-mvp/docs/service-contracts.md", "digital-human/docs/current/service-contracts.md"),
    ("digital-human/ldt-mvp/docs/architecture.md", "digital-human/docs/research/architecture.md"),
    ("digital-human/ldt-mvp/docs/architecture-review.md", "digital-human/docs/research/architecture-review.md"),
    ("digital-human/ldt-mvp/docs/architecture-v2.md", "digital-human/docs/research/architecture-v2.md"),
    ("digital-human/ldt-mvp/docs/digital-twin-roadmap.md", "digital-human/docs/research/digital-twin-roadmap.md"),
    ("digital-human/ldt-mvp/docs/effort-estimate.md", "digital-human/docs/research/effort-estimate.md"),
    ("digital-human/ldt-mvp/docs/persona-core-design.md", "digital-human/docs/research/persona-core-design.md"),
    ("digital-human/ldt-mvp/docs/persona-tri-backup-design.md", "digital-human/docs/research/persona-tri-backup-design.md"),
    ("digital-human/ldt-mvp/docs/restyle-acestep.md", "digital-human/docs/research/restyle-acestep.md"),
    ("digital-human/ldt-mvp/docs/singing-engine-survey.md", "digital-human/docs/research/singing-engine-survey.md"),
    ("digital-human/ldt-mvp/docs/tts-engine-options-2026-10-28.md", "digital-human/docs/research/tts-engine-options-2026-10-28.md"),
    ("digital-human/ldt-mvp/docs/wheel-audit.md", "digital-human/docs/research/wheel-audit.md"),
    ("digital-human/ldt-mvp/docs/evidence/", "digital-human/docs/evidence/backend-runtime/"),
}
# ERIS-45 removed this experimental target after ERIS-44. Keep the historical
# rename in the migration record, but do not require the deleted target to exist.
ERIS44_REMOVED_TARGETS = {
    "digital-human/control-plane/",
}
LEGACY_TOP_LEVEL_ROOTS = {old.rstrip("/") for old, _ in TOP_LEVEL_RENAMES}
REFERENCE_ROOTS = (
    "README.md",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    "SECURITY.md",
    "docs/",
    "digital-human/",
)
REFERENCE_SUFFIXES = {".md", ".rst", ".txt"}
TABLE_ROW = re.compile(r"^\| `([^`]+)` \| `([^`]+)` \|", re.MULTILINE)


def git(*args: str) -> bytes:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
    )
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {message}")
    return result.stdout


def changed_paths(commit: str) -> list[tuple[str, tuple[str, ...]]]:
    """Return each status/path tuple recorded by one commit."""
    fields = git("diff-tree", "--no-commit-id", "--name-status", "-r", "-M", "-z", commit)
    parts = fields.decode("utf-8").split("\0")
    if parts and parts[-1] == "":
        parts.pop()

    changes: list[tuple[str, tuple[str, ...]]] = []
    index = 0
    while index < len(parts):
        status = parts[index]
        index += 1
        if status.startswith(("R", "C")):
            old_path, new_path = parts[index], parts[index + 1]
            index += 2
            changes.append((status, (old_path, new_path)))
        else:
            path = parts[index]
            index += 1
            changes.append((status, (path,)))
    return changes


def rename_pairs(changes: list[tuple[str, tuple[str, ...]]]) -> set[tuple[str, str]]:
    return {
        (paths[0], paths[1])
        for status, paths in changes
        if status.startswith("R")
    }


def documented_rename_pairs() -> list[tuple[str, str]]:
    text = MIGRATION_DOC.read_text(encoding="utf-8")
    marker = "## 2026-12-03 安全改名"
    if marker not in text:
        raise ValueError(f"missing section in {MIGRATION_DOC}: {marker}")
    section = text.split(marker, 1)[1]
    section = section.split("\n### ", 1)[0]
    section = section.split("\n## ", 1)[0]
    return [(match.group(1), match.group(2)) for match in TABLE_ROW.finditer(section)]


def documented_top_level_renames() -> set[tuple[str, str]]:
    text = MIGRATION_DOC.read_text(encoding="utf-8")
    if TOP_LEVEL_RENAME_SECTION not in text:
        raise ValueError(f"missing section in {MIGRATION_DOC}: {TOP_LEVEL_RENAME_SECTION}")
    section = text.split(TOP_LEVEL_RENAME_SECTION, 1)[1]
    section = section.split("\n## ", 1)[0]
    return {(match.group(1), match.group(2)) for match in TABLE_ROW.finditer(section)}


def documented_eris44_renames() -> set[tuple[str, str]]:
    text = MIGRATION_DOC.read_text(encoding="utf-8")
    if ERIS44_SECTION not in text:
        raise ValueError(f"missing section in {MIGRATION_DOC}: {ERIS44_SECTION}")
    section = text.split(ERIS44_SECTION, 1)[1]
    section = section.split("\n## ", 1)[0]
    return {(match.group(1), match.group(2)) for match in TABLE_ROW.finditer(section)}


def git_top_level_rename_pairs(old_root: str, new_root: str) -> set[tuple[str, str]]:
    output = git(
        "log",
        "--all",
        "--format=%H",
        "--find-renames=50%",
        "--diff-filter=R",
        "--name-status",
        "--",
        old_root.rstrip("/"),
        new_root.rstrip("/"),
    ).decode("utf-8", errors="replace")
    pairs: set[tuple[str, str]] = set()
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) != 3 or not fields[0].startswith("R"):
            continue
        old_path, new_path = fields[1], fields[2]
        if old_path.startswith(old_root) and new_path.startswith(new_root):
            pairs.add((old_path, new_path))
    return pairs


def path_is_covered_by_rename(
    old_path: str,
    new_path: str,
    renames: set[tuple[str, str]],
) -> bool:
    if (old_path, new_path) in renames:
        return True
    if not (old_path.endswith("/") and new_path.endswith("/")):
        return False
    return any(
        old.startswith(old_path) and new.startswith(new_path)
        for old, new in renames
    )


def tracked_files() -> list[str]:
    return [
        item
        for item in git("ls-files", "-z").decode("utf-8").split("\0")
        if item
    ]


def is_ancestor(commit: str, descendant: str) -> bool:
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, descendant],
        cwd=ROOT,
        check=False,
    )
    return result.returncode == 0


def commit_exists(commit: str) -> bool:
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
        cwd=ROOT,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def main() -> int:
    failures: list[str] = []

    try:
        rename_changes = changed_paths(RENAME_COMMIT)
        renames = rename_pairs(rename_changes)
        documented = documented_rename_pairs()

        if len(documented) != 25:
            failures.append(
                f"documented rename count is {len(documented)}, expected 25"
            )

        for old_path, new_path in documented:
            if not path_is_covered_by_rename(old_path, new_path, renames):
                failures.append(
                    f"documented rename is absent from {RENAME_COMMIT[:7]}: "
                    f"{old_path} -> {new_path}"
                )

        for old_path, new_path in sorted(renames):
            if not any(
                path_is_covered_by_rename(doc_old, doc_new, {(old_path, new_path)})
                for doc_old, doc_new in documented
            ):
                failures.append(
                    f"Git rename is undocumented: {old_path} -> {new_path}"
                )

        documented_top_level = documented_top_level_renames()
        if documented_top_level != TOP_LEVEL_RENAMES:
            failures.append(
                "documented top-level renames do not match: "
                f"{sorted(documented_top_level)}"
            )
        for old_root, new_root in sorted(TOP_LEVEL_RENAMES):
            if not git_top_level_rename_pairs(old_root, new_root):
                failures.append(
                    "Git history has no detected top-level rename: "
                    f"{old_root} -> {new_root}"
                )

        documented_eris44 = documented_eris44_renames()
        if documented_eris44 != ERIS44_RENAMES:
            failures.append(
                "documented Digital Human semantic renames do not match: "
                f"{sorted(documented_eris44 ^ ERIS44_RENAMES)}"
            )

        verified_import_commits: list[str] = []
        for commit in IMPORT_COMMITS:
            if commit != REQUIRED_IMPORT_COMMIT and not commit_exists(commit):
                continue
            verified_import_commits.append(commit)
            import_changes = changed_paths(commit)
            status_by_path = {
                paths[-1]: (status, *paths)
                for status, paths in import_changes
            }
            recorded_paths = {
                value for _, paths in import_changes for value in paths
            }
            for path in IMPORTED_PATHS:
                if status_by_path.get(path) != ("A", path):
                    failures.append(
                        f"{commit[:7]} does not record final import path as added: {path}"
                    )
            for old_path in IMPORTED_OLD_SPELLINGS:
                if old_path in recorded_paths:
                    failures.append(
                        f"{commit[:7]} references a pre-normalized import path: {old_path}"
                    )

        if not is_ancestor(RENAME_COMMIT, "HEAD"):
            failures.append(f"rename commit is not in current branch history: {RENAME_COMMIT}")
        if not is_ancestor(REQUIRED_IMPORT_COMMIT, "HEAD"):
            failures.append(
                "PR branch import commit is not in current branch history: "
                f"{REQUIRED_IMPORT_COMMIT}"
            )

        tracked = tracked_files()
        tracked_set = set(tracked)
        for relative in tracked:
            root = relative.split("/", 1)[0]
            if root in LEGACY_TOP_LEVEL_ROOTS:
                failures.append(f"legacy top-level project path is still tracked: {relative}")
        for _, new_root in TOP_LEVEL_RENAMES:
            root = new_root.rstrip("/")
            if not any(relative.startswith(f"{root}/") for relative in tracked):
                failures.append(f"renamed top-level project root is missing: {new_root}")
        for path in CURRENT_IMPORTED_PATHS:
            if path not in tracked_set:
                failures.append(f"final import path is not tracked: {path}")

        for old_path, new_path in sorted(ERIS44_RENAMES):
            if old_path.endswith("/"):
                if any(relative.startswith(old_path) for relative in tracked):
                    failures.append(
                        f"legacy Digital Human directory is still tracked: {old_path}"
                    )
                if (
                    new_path not in ERIS44_REMOVED_TARGETS
                    and not any(relative.startswith(new_path) for relative in tracked)
                ):
                    failures.append(
                        f"semantic Digital Human directory is missing: {new_path}"
                    )
            else:
                if old_path in tracked_set:
                    failures.append(
                        f"legacy Digital Human path is still tracked: {old_path}"
                    )
                if new_path not in tracked_set:
                    failures.append(
                        f"semantic Digital Human path is missing: {new_path}"
                    )

        for relative in tracked:
            if not relative.endswith(tuple(REFERENCE_SUFFIXES)):
                continue
            if not relative.startswith(REFERENCE_ROOTS):
                continue
            text = (ROOT / relative).read_text(encoding="utf-8", errors="replace")
            for stale_path in STALE_PATH_REFERENCES:
                if stale_path in text:
                    failures.append(f"stale path {stale_path} referenced in {relative}")
    except (OSError, RuntimeError, ValueError) as error:
        failures.append(str(error))

    if failures:
        print("Naming migration check failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1

    print(
        "Naming migration check passed: 25 historical Git renames and "
        f"{len(TOP_LEVEL_RENAMES)} top-level project renames plus "
        f"{len(ERIS44_RENAMES)} Digital Human semantic moves verified; "
        f"{len(IMPORTED_PATHS)} import paths verified as additions in "
        f"{REQUIRED_IMPORT_COMMIT[:7]}"
        + (
            f" (plus local audit commit {IMPORT_COMMITS[0][:7]})."
            if IMPORT_COMMITS[0] in verified_import_commits
            else "."
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
