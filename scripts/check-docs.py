#!/usr/bin/env python3
"""校验公开文档链接，并检查人工维护文档的简体中文叙述边界。"""

from __future__ import annotations

import re
import subprocess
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
    ROOT / "nexus-flow" / "README.md",
    *sorted((ROOT / "nexus-flow" / "docs").glob("**/*.md")),
    ROOT / "code-learning" / "README.md",
    *sorted((ROOT / "code-learning" / "docs").glob("**/*.md")),
    ROOT / "assets" / "README.md",
    ROOT / "assets" / "takedown-and-replacement.md",
    ROOT / "digital-human" / "README.md",
    *sorted((ROOT / "digital-human" / "docs").glob("**/*.md")),
    ROOT / "digital-human" / "backend" / "README.md",
    ROOT / "digital-human" / "frontend" / "README.md",
    ROOT / "digital-human" / "scripts" / "README.md",
]
LINK = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
HAN = re.compile(r"[\u3400-\u9fff]")
HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
INLINE_CODE = re.compile(r"`[^`]+`")
URL = re.compile(r"https?://\S+")
WORD = re.compile(r"\b[A-Za-z]{2,}\b")
ENGLISH_STOPWORD = re.compile(
    r"\b(?:a|an|and|as|at|be|by|for|from|in|is|it|of|on|or|"
    r"that|the|this|to|was|when|with)\b",
    re.IGNORECASE,
)

# 这些文件是明确生成、外部许可证或必须保持原文的资产记录。例外只按准确路径
# 或目录登记，避免整个产品树豁免语言检查。
GENERATED_OR_EXTERNAL_DOC_PATHS = {
    "assets/asset-register.md",
    "assets/attribution.md",
    "nexus-flow/docs/e2e-evidence.md",
    "code-learning/docs/question-bank-staging/notice-fe-interview.md",
}
GENERATED_OR_EXTERNAL_DOC_PREFIXES = (
    "digital-human/docs/evidence/backend-runtime/soak-",
    "code-learning/docs/eval/",
    "third-party-licenses/",
)
GENERATED_SCENARIO_DOC = re.compile(r"^docs/e2e-scenarios/\d{2}-.+\.md$")
TECHNICAL_HEADINGS = {
    "Alibaba Cloud ACP learning quizzes",
}


def is_language_exception(relative: str) -> bool:
    return (
        relative in GENERATED_OR_EXTERNAL_DOC_PATHS
        or relative.startswith(GENERATED_OR_EXTERNAL_DOC_PREFIXES)
        or GENERATED_SCENARIO_DOC.fullmatch(relative) is not None
    )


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

    documentation = [
        item
        for item in subprocess.run(
            ["git", "ls-files", "*.md", "*.rst"],
            check=True,
            stdout=subprocess.PIPE,
        ).stdout.decode("utf-8").splitlines()
        if item
        and not is_language_exception(item)
    ]
    for relative in documentation:
        source = ROOT / relative
        text = source.read_text(encoding="utf-8")
        if len(HAN.findall(text)) < 20:
            failures.append(
                f"manual documentation lacks Simplified Chinese prose: {relative}"
            )

        in_fence = False
        for number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith(("```", "~~~")):
                in_fence = not in_fence
                continue
            if in_fence or not stripped:
                continue
            if HAN.search(stripped):
                continue
            heading_match = HEADING.match(stripped)
            if heading_match:
                heading_text = heading_match.group(2).strip()
                if (
                    len(WORD.findall(heading_text)) >= 4
                    and heading_text not in TECHNICAL_HEADINGS
                ):
                    failures.append(
                        f"English heading without Chinese description: "
                        f"{relative}:{number}"
                    )
                continue
            if stripped.startswith(
                (
                    "|",
                    "![",
                    "[![",
                    "<",
                    "http://",
                    "https://",
                )
            ):
                continue
            if line.startswith(("    ", "\t")):
                continue
            prose = URL.sub("", INLINE_CODE.sub("", stripped))
            if (
                len(WORD.findall(prose)) >= 10
                and len(ENGLISH_STOPWORD.findall(prose)) >= 3
            ):
                failures.append(
                    f"English narrative outside a code/table block: {relative}:{number}"
                )

    if failures:
        print("Documentation checks failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print(
        f"Checked {checked} local links across {len(FILES)} canonical files and "
        f"{len(documentation)} manual documentation files."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
