import math
import tempfile
import unittest
from pathlib import Path

import rag_eval

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "examples" / "demo" / "manifest.json"
GOLDEN_PATH = ROOT / "eval" / "golden.jsonl"


class DatasetContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = rag_eval.load_manifest(MANIFEST_PATH)
        cls.cases = rag_eval.load_cases(GOLDEN_PATH)
        cls.documents = cls.manifest["_document_by_id"]

    def test_dataset_has_at_least_one_hundred_independent_queries(self):
        self.assertGreaterEqual(len(self.cases), 100)
        self.assertEqual(len({case.query for case in self.cases}), len(self.cases))

    def test_required_categories_are_covered(self):
        categories = {case.category for case in self.cases}
        self.assertTrue(
            {
                "exact_fact",
                "paraphrase",
                "multihop",
                "table",
                "version_conflict",
                "tenant_negative",
                "unanswerable",
            }.issubset(categories)
        )

    def test_every_relevant_id_resolves_to_a_manifest_document(self):
        for case in self.cases:
            for identifier in case.relevant | case.forbidden:
                self.assertIn(identifier, self.documents, case.id)

    def test_negative_cases_do_not_claim_relevant_evidence(self):
        negatives = [case for case in self.cases if not case.answerable]
        self.assertGreater(len(negatives), 0)
        for case in negatives:
            self.assertFalse(case.relevant, case.id)

    def test_tenant_negatives_declare_forbidden_documents(self):
        tenant_cases = [case for case in self.cases if case.category == "tenant_negative"]
        self.assertGreater(len(tenant_cases), 0)
        for case in tenant_cases:
            self.assertIn("other-tenant-secret", case.forbidden)

    def test_manifest_expected_citations_match_golden_ids(self):
        by_id = {case.id: case for case in self.cases}
        checked = 0
        for document in self.manifest["documents"]:
            for query in document.get("answerable_queries") or []:
                case = by_id[query["id"]]
                self.assertEqual(set(query["expected_citations"]), case.relevant)
                checked += 1
        self.assertGreater(checked, 10)

    def test_manifest_files_exist(self):
        for document in self.manifest["documents"]:
            relative = document.get("source_path") or document.get("path")
            self.assertTrue((ROOT / "examples" / "demo" / relative).is_file(), relative)

    def test_queries_are_not_verbatim_source_lines(self):
        source_lines = set()
        for document in self.manifest["documents"]:
            relative = document.get("source_path") or document.get("path")
            path = ROOT / "examples" / "demo" / relative
            source_lines.update(
                line.strip()
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        for case in self.cases:
            self.assertNotIn(case.query, source_lines, case.id)

    def test_review_status_is_truthful(self):
        review = self.manifest["review"]
        self.assertEqual(review["human_reviewers"], [])
        self.assertEqual(review["status"], "pending_independent_second_reviewer")


class MetricMathTest(unittest.TestCase):
    @staticmethod
    def chunk(chunk_id, file_name):
        return {"chunk_id": chunk_id, "meta": {"file_name": file_name}}

    def test_ndcg_prefers_relevant_first(self):
        relevant = {"a.md"}
        first = [self.chunk("1", "a.md"), self.chunk("2", "b.md")]
        second = [self.chunk("2", "b.md"), self.chunk("1", "a.md")]
        self.assertEqual(rag_eval.ndcg_at_k(first, relevant), 1.0)
        self.assertLess(rag_eval.ndcg_at_k(second, relevant), 0.7)

    def test_mrr_and_recall_use_file_name_metadata(self):
        chunks = [
            self.chunk("1", "b.md"),
            self.chunk("2", "a.md"),
            self.chunk("3", "c.md"),
        ]
        relevant = {"a.md", "c.md"}
        self.assertAlmostEqual(rag_eval.recall_at_k(chunks, relevant), 1.0)
        self.assertAlmostEqual(rag_eval.mrr(chunks, relevant), 0.5)

    def test_citation_precision_counts_irrelevant_citations(self):
        chunks = [
            self.chunk("1", "a.md"),
            self.chunk("2", "b.md"),
            self.chunk("3", "b.md"),
            self.chunk("4", "b.md"),
        ]
        self.assertAlmostEqual(rag_eval.citation_precision(chunks, {"a.md"}), 0.25)

    def test_summary_separates_answerable_negative_and_tenant_metrics(self):
        retrieval = [
            rag_eval.RetrievalResult(
                id="a",
                query="a",
                category="exact_fact",
                answerable=True,
                relevant=["a.md"],
                forbidden=[],
                retrieved=["1"],
                matched_forbidden=[],
                latency_ms=10,
                recall=1,
                mrr=1,
                ndcg=1,
            ),
            rag_eval.RetrievalResult(
                id="n",
                query="n",
                category="tenant_negative",
                answerable=False,
                relevant=[],
                forbidden=["secret.md"],
                retrieved=["2"],
                matched_forbidden=[],
                latency_ms=20,
                recall=0,
                mrr=0,
                ndcg=0,
            ),
        ]
        chat = [
            rag_eval.ChatResult(
                id="n",
                query="n",
                category="tenant_negative",
                answerable=False,
                citations=0,
                valid_citations=0,
                relevant_citations=0,
                has_inline_marker=False,
                rejected=True,
            )
        ]
        metrics = rag_eval.summarize(retrieval, chat)
        self.assertEqual(metrics["recall_at_k"], 1.0)
        self.assertEqual(metrics["tenant_isolation_pass_rate"], 1.0)
        self.assertEqual(metrics["no_answer_reject_rate"], 1.0)
        self.assertEqual(metrics["negative_query_count"], 1.0)

    def test_tenant_leak_fails_isolation_metric(self):
        retrieval = [
            rag_eval.RetrievalResult(
                id="n",
                query="n",
                category="tenant_negative",
                answerable=False,
                relevant=[],
                forbidden=["secret.md"],
                retrieved=["secret"],
                matched_forbidden=["secret.md"],
                latency_ms=1,
                recall=0,
                mrr=0,
                ndcg=0,
            )
        ]
        self.assertEqual(
            rag_eval.summarize(retrieval, [])["tenant_isolation_pass_rate"], 0.0
        )


class DatasetLoadingTest(unittest.TestCase):
    def test_unanswerable_case_without_relevance_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "golden.jsonl"
            path.write_text(
                '{"id":"x","query":"no evidence","answerable":false,"relevant_ids":[]}\n',
                encoding="utf-8",
            )
            cases = rag_eval.load_cases(path)
        self.assertFalse(cases[0].answerable)

    def test_answerable_case_without_relevance_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "golden.jsonl"
            path.write_text(
                '{"id":"x","query":"q","answerable":true,"relevant_ids":[]}\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                rag_eval.load_cases(path)

    def test_manifest_ids_map_to_file_names(self):
        manifest = rag_eval.load_manifest(MANIFEST_PATH)
        self.assertEqual(
            rag_eval.resolve_document_id("nf-retrieval", manifest),
            "02-retrieval-pipeline.md",
        )

    def test_modes_declare_the_expected_routes(self):
        self.assertEqual(rag_eval.retrieval_routes("keyword"), ["bm25"])
        self.assertEqual(rag_eval.retrieval_routes("semantic"), ["vector"])
        self.assertEqual(rag_eval.retrieval_routes("hybrid"), ["vector", "bm25"])
        self.assertEqual(rag_eval.retrieval_routes("hybrid-rerank"), ["vector", "bm25"])

    def test_percentile_is_bounded(self):
        values = [1.0, 2.0, 3.0, 4.0]
        self.assertEqual(rag_eval.percentile(values, 50), 2.0)
        self.assertEqual(rag_eval.percentile(values, 100), 4.0)
        self.assertFalse(math.isnan(rag_eval.percentile([], 95)))


if __name__ == "__main__":
    unittest.main()
