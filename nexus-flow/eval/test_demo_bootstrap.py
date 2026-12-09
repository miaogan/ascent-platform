import hashlib
import importlib.util
import json
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "examples" / "demo" / "manifest.json"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


seed = load_module("seed_demo_data", ROOT / "scripts" / "seed_demo_data.py")


class SeedManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.documents = cls.manifest["documents"]
        cls.knowledge_bases = {
            item["logical_id"]: item for item in cls.manifest["knowledge_bases"]
        }

    def test_document_ids_and_file_names_are_unique(self):
        self.assertEqual(len({item["id"] for item in self.documents}), len(self.documents))
        self.assertEqual(
            len({item["file_name"] for item in self.documents}), len(self.documents)
        )

    def test_every_document_points_at_a_manifest_knowledge_base(self):
        for document in self.documents:
            self.assertIn(document["knowledge_base"], self.knowledge_bases, document["id"])

    def test_primary_and_other_tenant_documents_are_separated(self):
        primary = {
            item["file_name"]
            for item in self.documents
            if item["tenant"] == "primary" and item["knowledge_base"] == "demo_main"
        }
        other = {
            item["file_name"]
            for item in self.documents
            if item["tenant"] == seed.OTHER_TENANT
        }
        self.assertTrue(primary)
        self.assertTrue(other)
        self.assertFalse(primary & other)

    def test_required_formats_are_present(self):
        formats = {item["format"] for item in self.documents}
        self.assertTrue({"markdown", "csv", "pdf"}.issubset(formats))

    def test_supersession_is_symmetric(self):
        by_id = {item["id"]: item for item in self.documents}
        self.assertEqual(by_id["nf-release-v1"]["superseded_by"], "nf-release-v2")
        self.assertEqual(by_id["nf-release-v2"]["supersedes"], "nf-release-v1")

    def test_manifest_source_and_license_are_explicit(self):
        self.assertEqual(self.manifest["license"], "LicenseRef-Ascent-First-Party")
        self.assertEqual(self.manifest["source"]["type"], "self_authored")

    def test_pdf_generation_is_deterministic_and_offline(self):
        pdf_doc = next(item for item in self.documents if item["format"] == "pdf")
        first = seed.materialize_document(pdf_doc)
        second = seed.materialize_document(pdf_doc)
        self.assertEqual(first, second)
        self.assertTrue(first.startswith(b"%PDF-1.4"))
        self.assertEqual(
            hashlib.sha256(first).hexdigest(), hashlib.sha256(second).hexdigest()
        )

    def test_csv_is_utf8_text(self):
        csv_doc = next(item for item in self.documents if item["format"] == "csv")
        content = seed.materialize_document(csv_doc).decode("utf-8")
        self.assertIn("recall_at_5", content)
        self.assertGreaterEqual(len(content.splitlines()), 5)

    def test_demo_api_key_uses_ignored_secrets_directory(self):
        self.assertIn("deploy/secrets", seed.DEMO_API_KEY_FILE.as_posix())
        self.assertNotEqual(seed.DEMO_API_KEY_FILE.parent, ROOT)

    def test_local_models_have_immutable_revisions_and_licenses(self):
        path = ROOT / "examples" / "demo" / "model-dependencies.json"
        dependencies = json.loads(path.read_text(encoding="utf-8"))
        by_role = {item["role"]: item for item in dependencies["models"]}
        self.assertEqual(
            by_role["embedding"]["revision"],
            "5617a9f61b028005a4858fdac845db406aefb181",
        )
        self.assertEqual(by_role["embedding"]["license"], "MIT")
        self.assertEqual(
            by_role["rerank"]["revision"],
            "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e",
        )
        self.assertEqual(by_role["rerank"]["license"], "Apache-2.0")

    def test_repeated_seed_skips_existing_documents_without_upload(self):
        primary = [
            item for item in self.documents
            if item["tenant"] == "primary" and item["knowledge_base"] == "demo_main"
        ]
        tasks = [
            {
                "file_name": item["file_name"],
                "status": "COMPLETED",
                "content_hash": seed.document_fingerprint(item),
            }
            for item in primary
        ]
        with mock.patch.object(seed, "list_tasks", return_value=tasks), mock.patch.object(
            seed, "request"
        ) as request:
            uploaded = seed.upload_docs("token", "kb")
        self.assertEqual(uploaded, [])
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
