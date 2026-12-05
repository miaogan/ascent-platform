#!/usr/bin/env python3
"""Validate the ERIS-21 per-scenario evidence contract."""

from __future__ import annotations

import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOC_ROOT = ROOT / "docs" / "e2e-scenarios"
REQUIRED_HEADINGS = (
    "## 前置条件",
    "## 测试数据",
    "## 执行步骤",
    "## 预期结果",
    "## 实际结果",
    "## 截图",
    "## 复跑与自动化",
    "## 清理结果",
)
IMAGE_PATTERN = re.compile(r"!\[[^\]]*\]\(([^)]+\.png)\)")


def main() -> int:
    errors: list[str] = []
    readme = DOC_ROOT / "README.md"
    if not readme.is_file():
        errors.append("missing docs/e2e-scenarios/README.md")
        readme_text = ""
    else:
        readme_text = readme.read_text(encoding="utf-8")

    documents = sorted(DOC_ROOT.glob("[0-9][0-9]-*.md"))
    if not documents:
        errors.append("no NN-<slug>.md scenarios found")

    seen_numbers: set[str] = set()
    for document in documents:
        number = document.name[:2]
        if number in seen_numbers:
            errors.append(f"duplicate scenario number {number}")
        seen_numbers.add(number)
        if document.name not in readme_text:
            errors.append(f"{document.name} is missing from README index")

        text = document.read_text(encoding="utf-8")
        for heading in REQUIRED_HEADINGS:
            if heading not in text:
                errors.append(f"{document.name} missing required heading {heading}")

        images = IMAGE_PATTERN.findall(text)
        if not images:
            errors.append(f"{document.name} references no PNG evidence")
        scenario_dir = DOC_ROOT / document.stem
        if not scenario_dir.is_dir():
            errors.append(f"missing screenshot directory {scenario_dir.name}/")
        for image in images:
            image_path = (DOC_ROOT / image).resolve()
            try:
                image_path.relative_to(DOC_ROOT.resolve())
            except ValueError:
                errors.append(f"{document.name} references PNG outside evidence root: {image}")
                continue
            if not image_path.is_file():
                errors.append(f"{document.name} references missing PNG {image}")
                continue
            data = image_path.read_bytes()[:16]
            if len(data) <= 8 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
                errors.append(f"{image} is empty or is not a PNG")

    if errors:
        print("ERIS-21 evidence check failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print(
        f"ERIS-21 evidence check passed: {len(documents)} scenarios, "
        "all indexed and backed by non-empty PNG screenshots."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
