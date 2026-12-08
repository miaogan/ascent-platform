#!/usr/bin/env python3
"""Validate links in the canonical public Markdown documentation."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
FILES = [
    ROOT / "README.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "SECURITY.md",
    ROOT / "CHANGELOG.md",
    ROOT / "NOTICE",
    *sorted((ROOT / "docs").glob("**/*.md")),
    ROOT / "assets" / "README.md",
    ROOT / "assets" / "takedown-and-replacement.md",
    ROOT / "alt-cunningham" / "README.md",
    ROOT / "alt-cunningham" / "docs" / "import-provenance.md",
    ROOT / "alt-cunningham" / "ldt-mvp" / "README.md",
]
LINK = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")


def main() -> int:
    failures: list[str] = []
    checked = 0
    for source in FILES:
        text = source.read_text(encoding="utf-8")
        for raw_target in LINK.findall(text):
            target = raw_target.strip()
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1]
            target = target.split(" ", 1)[0]
            if (
                not target
                or target.startswith(("#", "http://", "https://", "mailto:", "mention://"))
            ):
                continue
            path_part = unquote(target.split("#", 1)[0])
            if not path_part:
                continue
            checked += 1
            resolved = (source.parent / path_part).resolve()
            if not resolved.exists():
                failures.append(f"{source.relative_to(ROOT)} -> {target}")

    if failures:
        print("Broken canonical documentation links:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print(f"Checked {checked} local links across {len(FILES)} canonical files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
