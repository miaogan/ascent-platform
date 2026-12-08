#!/usr/bin/env python3
"""Guard the tracked public tree against common accidental disclosures."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 2 * 1024 * 1024
DOCUMENT_MEDIA_MAX_BYTES = 3 * 1024 * 1024
DOCUMENT_MEDIA_PREFIXES = ("docs/assets/ascent-capability-showcase/",)
FORBIDDEN_NAMES = {
    "AGENTS.md",
    ".env",
    ".env.local",
    "id_rsa",
    "id_ed25519",
    "deploy.env",
}
FORBIDDEN_PARTS = {
    ".trae",
    ".uploads",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "node_modules",
    ".venv",
}
FORBIDDEN_SUFFIXES = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".log",
}
ALLOWED_EXAMPLES = {".env.example", ".env.production.example"}
TEXT_SUFFIXES = {
    "",
    ".md",
    ".txt",
    ".py",
    ".go",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".conf",
    ".ini",
    ".sh",
    ".ps1",
    ".sql",
    ".xml",
    ".html",
    ".css",
    ".mod",
    ".sum",
    ".example",
}
SECRET_PATTERNS = {
    "private-key": re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY"),
    "github-token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,})\b"),
    "aws-access-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "slack-token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    "openai-style-key": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
}
PATH_PATTERNS = {
    "windows-user-path": re.compile(r"\b[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s]+", re.I),
    "windows-workspace-path": re.compile(r"\b[A-Za-z]:[\\/]+work_space[\\/]", re.I),
    "windows-absolute-path": re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]+"),
    "unix-user-path": re.compile(r"(?<![\w.])/(?:Users|home)/[^/\s]+"),
}


def tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
    )
    return [item for item in result.stdout.decode("utf-8").split("\0") if item]


def main() -> int:
    failures: list[str] = []
    warnings: list[str] = []
    files = [relative for relative in tracked_files() if (ROOT / relative).is_file()]
    max_file = ("", 0)

    for relative in files:
        path = ROOT / relative
        name = path.name
        parts = set(path.parts)
        size = path.stat().st_size
        if size > max_file[1]:
            max_file = (relative, size)
        if name in FORBIDDEN_NAMES and not name.endswith(tuple(ALLOWED_EXAMPLES)):
            failures.append(f"forbidden filename: {relative}")
        if parts & FORBIDDEN_PARTS:
            failures.append(f"forbidden path component: {relative}")
        if path.suffix.lower() in FORBIDDEN_SUFFIXES:
            failures.append(f"forbidden extension: {relative}")
        size_limit = (
            DOCUMENT_MEDIA_MAX_BYTES
            if relative.startswith(DOCUMENT_MEDIA_PREFIXES)
            else MAX_BYTES
        )
        if size > size_limit:
            failures.append(
                f"large tracked file ({size} bytes, limit {size_limit}): {relative}"
            )
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, pattern in SECRET_PATTERNS.items():
            if label == "openai-style-key" and not relative.startswith("digital-human/"):
                continue
            if pattern.search(text):
                failures.append(f"{label}: {relative}")
        for label, pattern in PATH_PATTERNS.items():
            if (
                label in {"windows-absolute-path", "windows-workspace-path"}
                and not relative.startswith("digital-human/")
            ):
                continue
            if pattern.search(text):
                failures.append(f"{label}: {relative}")

    required = [
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "CHANGELOG.md",
        "LICENSE",
        "NOTICE",
        "assets/asset-passports.json",
        "assets/asset-register.md",
        "assets/attribution.md",
        "assets/license-whitelist.json",
        "assets/local-only-inventory.json",
        "assets/schema/asset-passport.schema.json",
        "docs/release.md",
        "code-learning/README.md",
        "nexus-flow/README.md",
    ]
    for relative in required:
        if relative not in files:
            failures.append(f"missing required file: {relative}")

    if failures:
        print("Public-tree check failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    for warning in warnings:
        print(f"warning: {warning}")
    print(
        f"Public-tree check passed: {len(files)} files; "
        f"largest {max_file[0]} ({max_file[1]} bytes)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
