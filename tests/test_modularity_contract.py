"""Owner-ratified Provenistem modularity and neutral-product checks.

Static product checks, not certification of a real host adapter or external review.
"""
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ModularityContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = json.loads(
            (ROOT / "docs/PORTABILITY-AND-MODULE-CONTRACT.json").read_text(
                encoding="utf-8"
            )
        )
        cls.guide = (ROOT / "docs/PORTABILITY-AND-MODULE-CONTRACT.md").read_text(
            encoding="utf-8"
        )

    def test_owner_architecture_lock(self):
        p = self.policy
        self.assertEqual(p["schema"], "provenistem/standalone-and-optional-integration/v1")
        self.assertEqual(p["owner_decision_id"], "GB-PROVENISTEM-OPTIONAL-RELATIONSHIP-2026-11-12")
        self.assertEqual(p["owner_status"], "OWNER_RATIFIED_ARCHITECTURE")
        self.assertEqual(p["product_id"], "provenistem")
        self.assertEqual(p["architecture_state"], "LOCKED")
        self.assertEqual(p["adapter_implementation_status"], "NOT_IMPLEMENTED")
        self.assertTrue((ROOT / p["source_of_authority"]).is_file())

    def test_owner_locked_simple_ideas_features_scope(self):
        p = self.policy["product_scope"]
        self.assertEqual(p["decision_id"], "PROVENISTEM-SCOPE-2026-11-12")
        self.assertEqual(p["status"], "PRODUCT_SCOPE_LOCKED")
        self.assertEqual(p["primary_mission"], "TRACK_PROJECT_IDEAS_AND_FEATURES")
        self.assertEqual(p["tracks"], [
            "ideas", "features", "relationships", "status", "progress"])
        self.assertTrue(p["no_unapproved_scope_expansion"])
        self.assertTrue(p["later_narrow_scope_supersedes_earlier_broad_descriptions"])
        self.assertIn("general_knowledge_platform", p["excludes"])
        self.assertIn("evidence_attestation", p["excludes"])
        self.assertTrue((ROOT / p["authority"]).is_file())
        self.assertFalse(self.policy["optional_integration"]["adapter_required"])
        self.assertTrue(self.policy["optional_integration"][
            "prefer_minimal_compatible_host_integration"])
        scope = (ROOT / p["authority"]).read_text(encoding="utf-8")
        self.assertIn("Ideas & Features tracker", scope)

    def test_no_host_runtime_dependency(self):
        p = self.policy
        for key in ("standalone", "stores_project_local_ideas_and_features"):
            self.assertTrue(p["product"][key])
        for key in ("requires_host_framework", "requires_runner", "requires_network",
                    "requires_host_credentials", "runtime_imports_host_framework",
                    "can_grant_release_approval", "can_grant_work_authority",
                    "evidence_reference_is_authentication"):
            self.assertFalse(p["product"][key])
        self.assertIn("optional", self.guide.lower())

    def test_no_implicit_enablement_or_catalog_ownership_transfer(self):
        p = self.policy["optional_integration"]
        for key in ("adapter_owned_by_host", "explicit_host_opt_in",
                    "no_mandatory_runtime_dependency", "no_automatic_install",
                    "no_automatic_sync", "no_implicit_schema_conversion",
                    "no_dual_writer_canonical_records", "separate_namespace_on_conflict",
                    "read_only_preflight", "no_clobber_host_data",
                    "no_external_release_authority"):
            self.assertTrue(p[key], key)
        self.assertFalse(p["enabled_by_default"])
        self.assertIn("NAMESPACE_COLLISION", self.guide)

    def test_neutral_future_distribution(self):
        p = self.policy["neutral_distribution"]
        for key in ("ship_unrelated_project_names", "ship_historical_adopter_data",
                    "ship_private_repo_links", "ship_prior_ci_runner_names",
                    "ship_private_evidence_receipts", "ship_customer_data"):
            self.assertFalse(p[key])
        for key in ("use_synthetic_examples", "keep_internal_provenance_outside_package"):
            self.assertTrue(p[key])
        # Consumer Markdown must not contain real owner/repo GitHub links.
        for file in sorted(ROOT.rglob("*.md")):
            if ".git" in file.parts:
                continue
            with self.subTest(document=file.relative_to(ROOT)):
                text = file.read_text(encoding="utf-8")
                self.assertIsNone(
                    re.search(r"https?://github\.com/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", text),
                    "External project-specific GitHub repository URL in neutral product doc",
                )

    def test_no_authority_files_in_standalone_root(self):
        # Empty starter records are checked separately by the distribution
        # gate: python tools/library.py check --expect-empty.
        # Canonical records are legitimate in a populated isolated library.
        for name in ("AGENTS.md", "GOVERNANCE-START.md", "src", "governance", ".github", "ops"):
            self.assertFalse((ROOT / name).exists(), name)

    def test_old_awareness_prohibition_is_superseded_narrowly(self):
        text = (ROOT / "docs/ONE-WAY-BOUNDARY.md").read_text(encoding="utf-8")
        self.assertIn("may know that Provenistem exists", text)
        self.assertIn("No upstream registration", text)
        self.assertIn("No upstream modification", text)
        self.assertIn("No runtime dependency", text)
        self.assertIn("No automatic synchronization", text)
        self.assertIn("NAMESPACE_COLLISION", text)
        self.assertNotIn("must remain **agnostic** to the existence", text)

    def test_engineering_laws_match_approved_wording(self):
        expected = "<!-- engineering-laws:start -->\n1. **Independence:** Every tool must remain independently installable, usable, versioned and maintained.\n2. **Composability:** Installing additional tools expands the agent's capabilities without creating mandatory dependencies.\n3. **Portability:** No mandatory AI provider, model, agent harness or paid execution service.\n4. **Persistence:** Project knowledge, decisions, progress and evidence survive the termination of an AI session.\n5. **Verification:** Development claims must be supported by reproducible, revision-bound evidence.\n6. **Owner authority:** The human retains control over scope, architectural decisions, integration and releases.\n<!-- engineering-laws:end -->"
        start, end = "<!-- engineering-laws:start -->", "<!-- engineering-laws:end -->"
        for name in ("README.md", "LIBRARY-AGENT-GUIDE.md"):
            with self.subTest(document=name):
                document = (ROOT / name).read_text(encoding="utf-8")
                self.assertEqual(document.count(start), 1)
                self.assertEqual(document.count(end), 1)
                self.assertEqual(document[document.index(start):document.index(end) + len(end)],
                                 expected)

    def test_laws_reconcile_with_existing_scope_and_integration_decisions(self):
        for name in ("PRODUCT-SCOPE-LOCK.md", "PORTABILITY-AND-MODULE-CONTRACT.md"):
            with self.subTest(document=name):
                document = (ROOT / "docs" / name).read_text(encoding="utf-8")
                self.assertIn("ENGINEERING-ECOSYSTEM-LAWS-001", document)
                self.assertIn("(../README.md#owner-approved-engineering-ecosystem-laws)", document)
                self.assertIn("(../LIBRARY-AGENT-GUIDE.md#owner-approved-engineering-ecosystem-laws)", document)
                self.assertIn("No new execution, write, integration or release authority", document)
        self.assertEqual(self.policy["adapter_implementation_status"], "NOT_IMPLEMENTED")
        self.assertFalse(self.policy["optional_integration"]["adapter_required"])
        self.assertFalse(self.policy["product"]["evidence_reference_is_authentication"])
        self.assertTrue(self.policy["release_guards"]["doc_lock_not_runtime_enforcement"])

    def test_v002_release_remains_historical(self):
        g = self.policy["release_guards"]
        self.assertTrue(g["v002_historical_tag_immutable"])
        self.assertTrue(g["forward_clean_candidate_required"])
        self.assertTrue(g["adapter_not_shipped_in_v002"])
        self.assertTrue(g["requires_new_owner_decision_for_architecture_change"])
        self.assertTrue(g["doc_lock_not_runtime_enforcement"])

    def test_028_quickstart_bounds_and_routes(self):
        for filename, start, end, limit in (
            ("README.md", "## Human quickstart", "## Technical reference", 600),
            ("LIBRARY-AGENT-GUIDE.md", "## Agent quickstart", "## Command map", 700),
        ):
            text = (ROOT / filename).read_text(encoding="utf-8")
            entry = text.split(start, 1)[1].split(end, 1)[0]
            self.assertLessEqual(len(entry.split()), limit)
            for required in ("ideas", "features", "check", "build", "docs/ADOPTION.md"):
                self.assertIn(required, entry)
        guide = (ROOT / "LIBRARY-AGENT-GUIDE.md").read_text(encoding="utf-8")
        command_map = guide.split("## Command map", 1)[1].split("## Detailed reference", 1)[0]
        for action in ("check", "build", "reconcile", "relationships", "prioritize",
                       "capture", "search", "compare", "history", "traceability",
                       "record-page", "project-map"):
            self.assertIn("| `" + action, command_map)
        adoption = (ROOT / "docs/ADOPTION.md").read_text(encoding="utf-8")
        for required in ("## Recovery", "NAMESPACE_COLLISION", "CONFLICT_DIRECTORY",
                         "REVIEW_LOCAL_DIFFERENCE", "offset zero", "never delete host records"):
            self.assertIn(required, adoption)


if __name__ == "__main__":
    unittest.main()
