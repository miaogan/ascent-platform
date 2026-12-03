#!/usr/bin/env python3
"""Validate path naming rules without imposing one style on every language."""

from __future__ import annotations

import re
import subprocess
import sys
import unicodedata
from pathlib import PurePosixPath

ROOT = PurePosixPath(".")

# Product roots are compatibility paths: imports, build contexts, and preserved
# history reference them directly.
PRODUCT_ROOTS = {"code_learning", "NexusFlow", "alt-cunningham"}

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

SAFE_DIRECTORY = re.compile(r"^[a-z0-9._-]+$")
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

    for relative in files:
        path = PurePosixPath(relative)
        parts = path.parts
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

        for directory in parts[:-1]:
            if directory in PRODUCT_ROOTS:
                continue
            if not SAFE_DIRECTORY.fullmatch(directory):
                failures.append(f"nonconforming directory segment '{directory}': {relative}")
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
