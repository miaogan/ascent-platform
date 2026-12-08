#!/usr/bin/env python3
"""检查路径命名规则，同时保留各语言和兼容契约要求的例外。"""

from __future__ import annotations

import re
import subprocess
import sys
import unicodedata
from pathlib import PurePosixPath

ROOT = PurePosixPath(".")

# 这些目录名是导入、构建上下文或兼容历史明确依赖的契约。例外按完整路径登记，
# 避免为同名目录或整个产品子树提供不必要的豁免。
DIRECTORY_EXCEPTIONS = {
    "code-learning/backend/qbank_mcp": "题库 MCP CLI 的可导入 Python 包名。",
    "nexus-flow/services/agent-hub/src/nexusflow_agents": "可发布 Python 包名。",
    "nexus-flow/web/src/components/ui/__tests__": "Vitest 约定的测试目录名。",
}
TOP_LEVEL_PRODUCT_ROOTS = {"digital-human", "code-learning", "nexus-flow"}
LEGACY_TOP_LEVEL_ROOTS = {"NexusFlow", "alt-cunningham", "code_learning"}

# Files in these trees are documentation, resources, or offline fixture content.
CONTENT_ROOTS = {"docs", "assets", "audio"}
CONVENTIONAL_CONTENT_NAMES = {"README.md"}
SOURCE_SUFFIXES = {
    ".css",
    ".go",
    ".js",
    ".jsx",
    ".py",
    ".ts",
    ".tsx",
}

# 普通目录使用小写 kebab-case；点开头的工具目录仍按小写 kebab-case 校验。
SAFE_DIRECTORY = re.compile(r"^(?:\.[a-z0-9]+(?:-[a-z0-9]+)*|[a-z0-9]+(?:-[a-z0-9]+)*)$")
SAFE_CONTENT_FILE = re.compile(r"^[a-z0-9]+(?:[.-][a-z0-9]+)*\.[a-z0-9]+$")
UNSAFE_PATH_CHARS = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        check=True,
        stdout=subprocess.PIPE,
    )
    return [item for item in result.stdout.decode("utf-8").split("\0") if item]


def main() -> int:
    failures: list[str] = []
    files = tracked_files()
    seen: dict[str, str] = {}
    top_level_directories = {
        PurePosixPath(relative).parts[0]
        for relative in files
        if len(PurePosixPath(relative).parts) > 1
    }

    missing_roots = TOP_LEVEL_PRODUCT_ROOTS - top_level_directories
    if missing_roots:
        failures.append(
            "missing top-level product roots: " + ", ".join(sorted(missing_roots))
        )
    for root, reason in DIRECTORY_EXCEPTIONS.items():
        if root not in LEGACY_TOP_LEVEL_ROOTS and "/" not in root:
            raise ValueError(f"top-level directory cannot be a naming exception: {root}")

    for relative in files:
        path = PurePosixPath(relative)
        parts = path.parts
        if parts[0] in LEGACY_TOP_LEVEL_ROOTS:
            failures.append(f"legacy top-level project path: {relative}")
            continue
        if not relative.isascii():
            failures.append(f"non-ASCII path: {relative}")
        if any(character.isspace() for character in relative):
            failures.append(f"whitespace in path: {relative}")
        if UNSAFE_PATH_CHARS.search(relative):
            failures.append(f"unsafe path character: {relative}")
        if unicodedata.normalize("NFC", relative) != relative:
            failures.append(f"non-NFC path: {relative}")

        folded = relative.casefold()
        previous = seen.get(folded)
        if previous is not None and previous != relative:
            failures.append(f"case-insensitive path collision: {previous} <-> {relative}")
        seen[folded] = relative

        for index, directory in enumerate(parts[:-1], start=1):
            directory_path = "/".join(parts[:index])
            if directory_path in DIRECTORY_EXCEPTIONS:
                continue
            if not SAFE_DIRECTORY.fullmatch(directory):
                failures.append(
                    f"nonconforming directory segment '{directory}' in {directory_path}: "
                    f"{relative}"
                )
                break

        if (
            CONTENT_ROOTS.intersection(parts[:-1])
            and path.suffix.lower() not in SOURCE_SUFFIXES
        ):
            name = parts[-1]
            if name not in CONVENTIONAL_CONTENT_NAMES and not SAFE_CONTENT_FILE.fullmatch(name):
                failures.append(f"nonconforming content filename '{name}': {relative}")

    if failures:
        print("Naming check failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1

    print(f"Naming check passed: {len(files)} tracked paths.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
