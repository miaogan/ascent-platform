"""Contract checks for RAG evaluation and prompt-governance documentation."""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCHEMAS = REPO / "nexus-flow" / "docs" / "schemas"


def _load(name: str) -> dict:
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))


class RagDocumentationContractTests(unittest.TestCase):
    def test_schemas_and_examples_are_parseable(self) -> None:
        for name in (
            "ragas-run.schema.json",
            "ragas-run.example.json",
            "prompt-asset.schema.json",
            "prompt-asset.example.json",
        ):
            with self.subTest(name=name):
                self.assertIsInstance(_load(name), dict)

    def test_prompt_example_hash_matches_content(self) -> None:
        asset = _load("prompt-asset.example.json")
        digest = hashlib.sha256(asset["content"].encode("utf-8")).hexdigest()
        self.assertEqual(digest, asset["content_sha256"])
        self.assertEqual(asset["lifecycle"], "candidate")
        self.assertEqual(asset["review"]["status"], "pending")

    def test_run_example_is_not_mistaken_for_evidence(self) -> None:
        run = _load("ragas-run.example.json")
        self.assertEqual(run["status"], "not_run")
        self.assertIsNone(run["report"])
        self.assertIsNone(run["exit_code"])
        self.assertEqual(run["sample_count"], 120)

    def test_docs_are_reachable_from_indexes(self) -> None:
        root_index = (REPO / "docs" / "README.md").read_text(encoding="utf-8")
        nexus_index = (REPO / "nexus-flow" / "docs" / "README.md").read_text(
            encoding="utf-8"
        )
        for target in (
            "rag-evaluation-closed-loop.md",
            "prompt-governance.md",
            "rag-eval-prompt-traceability.md",
        ):
            with self.subTest(target=target):
                self.assertIn(target, root_index)
                self.assertIn(target, nexus_index)


if __name__ == "__main__":
    unittest.main()
