"""Portable v0.0.2 offline negative tests. No release or external trust claims."""
import contextlib
import io
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import library


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "host"
        for kind, singular in (("ideas", "idea"), ("features", "feature")):
            (self.root / kind / "records").mkdir(parents=True)
            schema = self.root / kind / "schema" / "v1"
            schema.mkdir(parents=True)
            src = ROOT / kind / "schema" / "v1" / (singular + ".schema.json")
            (schema / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            (self.root / kind / "INDEX.md").write_text(
                library.index(kind, {}), encoding="utf-8")

    def example(self, kind):
        return json.loads((ROOT / "templates" / (kind + ".example.json")).read_text(encoding="utf-8"))

    def write(self, kind, row):
        (self.root / kind / "records" / (row["id"] + ".json")).write_text(
            json.dumps(row, indent=2) + "\n", encoding="utf-8")

    def test_baseline_still_valid(self):
        self.assertEqual(library.run(ROOT, "check"), 0)

    def test_roundtrip(self):
        self.write("ideas", self.example("idea"))
        feature = self.example("feature")
        feature["idea_ids"] = ["IDEA-000001"]
        self.write("features", feature)
        self.assertEqual(library.run(self.root, "build"), 0)
        self.assertEqual(library.run(self.root, "check"), 0)

    def test_bad_idea_types_fail_without_exception(self):
        for field, bad in (
            ("lifecycle_status", ["adopted"]),
            ("testing", ["tested"]),
            ("related_ideas", 42),
            ("evidence", ["not-an-object"]),
        ):
            with self.subTest(field=field):
                row = self.example("idea")
                row[field] = bad
                self.write("ideas", row)
                errors, _, _ = library.validate(self.root)
                self.assertTrue(any("expected " in e for e in errors), errors)

    def test_bad_feature_types_fail_without_exception(self):
        for field, bad in (
            ("idea_ids", 42),
            ("testing", ["tested"]),
            ("evidence", ["not-an-object"]),
        ):
            with self.subTest(field=field):
                row = self.example("feature")
                row[field] = bad
                self.write("features", row)
                errors, _, _ = library.validate(self.root)
                self.assertTrue(any("expected " in e for e in errors), errors)

    def test_premature_outcome_rejected(self):
        for kind in ("idea", "feature"):
            with self.subTest(kind=kind):
                row = self.example(kind)
                row["testing"] = {"status": "planned", "outcome": "pass", "refs": ["claim"]}
                self.write(kind + "s", row)
                errors, _, _ = library.validate(self.root)
                self.assertIn("premature testing outcome", " ".join(errors))

    def test_unsupported_schema_keywords_rejected(self):
        for kind, singular, keyword, value in (
            ("ideas", "idea", "$ref", "https://untrusted.invalid/schema.json"),
            ("features", "feature", "oneOf", [{"minLength": 4}]),
        ):
            with self.subTest(keyword=keyword):
                p = self.root / kind / "schema" / "v1" / (singular + ".schema.json")
                spec = json.loads(p.read_text(encoding="utf-8"))
                if kind == "ideas":
                    spec[keyword] = value
                else:
                    spec["properties"]["title"][keyword] = value
                p.write_text(json.dumps(spec), encoding="utf-8")
                errors, _, _ = library.validate(self.root)
                self.assertIn("unsupported schema keyword " + keyword, " ".join(errors))

    def test_evidence_paths_reject_windows_drives_controls_and_traversal(self):
        for value in ("C:secret", "C:/secret", "foo:bar", "../outside",
                      "a//b", "a\\b", "x\nname", "x?name", "/etc/passwd"):
            with self.subTest(value=value):
                self.assertFalse(library.safe_repo_path(value))
        self.assertTrue(library.safe_repo_path("src/examples/Example File.md"))

    def _link_or_skip(self, path, target):
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("symlinks unavailable here: " + str(exc))

    def test_build_rejects_symlinked_index_without_overwriting_target(self):
        target = Path(self.temp.name) / "external-index.md"
        target.write_text("UNCHANGED", encoding="utf-8")
        p = self.root / "ideas/INDEX.md"
        p.unlink()
        self._link_or_skip(p, target)
        self.assertEqual(library.run(self.root, "build"), 1)
        self.assertEqual(target.read_text(encoding="utf-8"), "UNCHANGED")

    def test_rejects_symlink_record(self):
        target = Path(self.temp.name) / "external-record.json"
        target.write_text(json.dumps(self.example("idea")), encoding="utf-8")
        self._link_or_skip(self.root / "ideas/records/IDEA-000001.json", target)
        errors, _, _ = library.validate(self.root)
        self.assertIn("symlink record entry forbidden", " ".join(errors))

    def test_rejects_schema_symlink_before_open(self):
        target = Path(self.temp.name) / "external-schema.json"
        target.write_text("not a JSON schema", encoding="utf-8")
        p = self.root / "ideas/schema/v1/idea.schema.json"
        p.unlink()
        self._link_or_skip(p, target)
        errors, _, _ = library.validate(self.root)
        self.assertIn("symlink component forbidden", " ".join(errors))

    def test_oversized_record_rejected(self):
        row = self.example("idea")
        row["summary"] = "X" * (library.MAX_RECORD_BYTES + 1)
        self.write("ideas", row)
        errors, _, _ = library.validate(self.root)
        self.assertIn("oversize record", " ".join(errors))

    def test_nonfinite_json_constant_rejected(self):
        path = self.root / "ideas/records/IDEA-000001.json"
        path.write_text('{"id":"IDEA-000001","title":NaN}', encoding="utf-8")
        errors, _, _ = library.validate(self.root)
        self.assertIn("bad JSON", " ".join(errors))

    def test_schema_maxlength_bad_contract_is_rejected(self):
        p = self.root / "features/schema/v1/feature.schema.json"
        spec = json.loads(p.read_text(encoding="utf-8"))
        spec["properties"]["title"]["minLength"] = 10
        spec["properties"]["title"]["maxLength"] = 2
        p.write_text(json.dumps(spec), encoding="utf-8")
        errors, _, _ = library.validate(self.root)
        self.assertIn("maxLength below minLength", " ".join(errors))

    def test_markdown_title_is_escaped_as_data(self):
        tick = chr(96)
        raw = "[Click](https://example.invalid) *bold* " + tick + "code" + tick
        rendered = library.index("ideas", {
            "IDEA-000001": {"title": raw, "lifecycle_status": "captured",
                            "implementation_status": "not_planned"}
        })
        self.assertNotIn(raw, rendered)
        self.assertIn(r"\[Click\]\(https&#58;//example.invalid\)", rendered)
        self.assertNotIn("https://example.invalid", rendered)
        rows = {"IDEA-000001": {"title": raw, "lifecycle_status": "captured",
                                "implementation_status": "not_planned"}}
        legacy = library.index("ideas", rows, legacy=True)
        self.assertIn(r"\[Click\]\(https://example.invalid\)", legacy)
        self.assertTrue(library.index_matches("ideas", rows, legacy))
        self.assertTrue(library.index_matches("ideas", rows, rendered))
        self.assertIn(r"\*bold\*", rendered)
        self.assertIn("\\" + tick + "code" + "\\" + tick, rendered)



    def priority_bad_input(self, raw):
        folder = self.root / "prioritization"
        folder.mkdir(exist_ok=True)
        path = folder / "assessments.json"
        path.write_bytes(raw)
        before = {p.relative_to(self.root): p.read_bytes()
                  for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(library.prioritize(self.root), 1)
        self.assertEqual(before, {p.relative_to(self.root): p.read_bytes()
                                 for p in self.root.rglob("*") if p.is_file()})

    def priority_document(self):
        return {"schema_version": 1, "basis": library.priority_catalog(self.root)[0],
                "weights": dict(library.PRIORITY_WEIGHTS), "assessments": []}

    def test_priority_rejects_invalid_json_and_weights(self):
        for raw in (b'{"schema_version":1,"schema_version":2}', b'{"x":NaN}',
                    b'"\xff"', b'"\x00"', b'[' * 110 + b']' * 110,
                    b'{"x":"\\ud800"}', b'{}', b'\xef\xbb\xbf{}'):
            with self.subTest(raw=raw[:40]):
                self.priority_bad_input(raw)
        for bad in (-1, 101, True, 48.0):
            doc = self.priority_document()
            doc["weights"]["importance"] = bad
            self.priority_bad_input(json.dumps(doc).encode("utf-8"))

    def test_priority_rejects_invalid_or_duplicate_dependencies(self):
        row = self.example("idea")
        self.write("ideas", row)
        doc = self.priority_document()
        ident = row["id"]
        entry = {"idea_id": ident, "assessment_status": "draft", "disposition": "active",
                 "importance": "high", "urgency": "moderate", "foundational_value": "major",
                 "complexity": "medium", "risk": "low", "readiness": "ready", "confidence": "high",
                 "prerequisites": [], "external_blockers": [], "unresolved_material_risk": False,
                 "reasoning": {k: "Synthetic rationale" for k in library.PRIORITY_REASON_KEYS},
                 "source_references": [f"ideas/records/{ident}.json"]}
        for targets in ([ident], ["IDEA-999999"], ["../outside"], [ident, ident]):
            entry["prerequisites"] = targets
            doc["assessments"] = [entry]
            self.priority_bad_input(json.dumps(doc).encode("utf-8"))
        entry["prerequisites"] = []
        doc["assessments"] = [entry, entry]
        self.priority_bad_input(json.dumps(doc).encode("utf-8"))
        doc["assessments"] = [entry]
        entry["risk"] = []
        self.priority_bad_input(json.dumps(doc).encode("utf-8"))
        entry["risk"] = "low"
        entry["source_references"] = ["../outside"]
        self.priority_bad_input(json.dumps(doc).encode("utf-8"))

    def test_priority_oversize_and_wrong_type(self):
        self.priority_bad_input(b"x" * (library.PRIORITY_MAX_BYTES + 1))
        path = self.root / "prioritization/assessments.json"
        path.unlink()
        path.mkdir()
        self.assertEqual(library.prioritize(self.root), 1)
        self.assertTrue(path.is_dir())

    def test_priority_catalog_rejects_linked_ancestor(self):
        # The root itself is a regular directory reached through a linked
        # ancestor. The existing default validator is intentionally unchanged.
        outer = Path(self.temp.name)
        target = outer / "target"
        target.mkdir()
        actual = target / "catalog"
        self.root.rename(actual)
        link = outer / "linked"
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlinks unavailable")
        self.assertEqual(library.prioritize(link / "catalog"), 1)
        self.assertEqual(library.prioritize(actual, basis_only=True), 0)
        self.assertTrue(actual.is_dir())

    def test_priority_linked_input_rejected(self):
        folder = self.root / "prioritization"
        folder.mkdir()
        outside = Path(self.temp.name) / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        path = folder / "assessments.json"
        try:
            path.hardlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("hard links unavailable")
        self.assertEqual(library.prioritize(self.root), 1)
        self.assertEqual(outside.read_text(encoding="utf-8"), "{}")



    def capture_doc(self):
        return {"schema_version": 1,
                "basis": dict(library.priority_catalog(self.root)[0], target_kind="local"),
                "sources": [{"id": "S000001", "kind": "document", "description": "Synthetic",
                             "locator": None, "attribution": "unknown"}], "items": []}

    def capture_row(self):
        return {"id": "C000001", "classification": "new_idea", "source_ids": ["S000001"],
                "match_disposition": "new", "candidate_ids": [], "target_id": "IDEA-000001",
                "summary": "Synthetic proposal", "rationale": "Synthetic reason", "uncertainties": [],
                "review_state": "retain", "operation": "create_idea", "payload": {"record": self.example("idea")}}

    def capture_bad(self, raw):
        path = self.root / "capture/proposal.json"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(library.capture(self.root, "json"), 1)
        self.assertEqual(before, {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_capture_malformed_and_resource_limits(self):
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'"\xff"', b'"\x00"',
                    b'{"x":"\\ud800"}', b'\xef\xbb\xbf{}', b'{}\r',
                    b'[' * 100 + b']' * 100, b'x' * (library.CAPTURE_MAX_BYTES + 1)):
            with self.subTest(raw=raw[:25]):
                self.capture_bad(raw)
        for field, value in (("schema_version", True), ("schema_version", 2),
                             ("sources", [{}] * 129), ("items", [{}] * 257)):
            doc = self.capture_doc()
            doc[field] = value
            self.capture_bad(json.dumps(doc).encode())
        doc = self.capture_doc()
        doc["sources"][0]["description"] = "x" * (library.CAPTURE_MAX_TEXT + 1)
        self.capture_bad(json.dumps(doc).encode())

    def test_capture_strict_operations_and_protected_fields(self):
        for field, value in (("source_ids", ["S000002"]), ("target_id", "../outside"),
                             ("target_id", "IDEA-１２３４５６"), ("operation", "apply"),
                             ("classification", []), ("review_state", "approved"),
                             ("match_disposition", "unresolved"), ("unknown", True)):
            doc = self.capture_doc()
            row = self.capture_row()
            row[field] = value
            doc["items"] = [row]
            self.capture_bad(json.dumps(doc).encode())
        for field, value in (("lifecycle_status", "adopted"), ("implementation_status", "implemented"),
                             ("testing", {"status": "tested", "outcome": "pass"}), ("importance", "high"),
                             ("evidence", [{"claim": "fabricated"}]), ("decision", {})):
            doc = self.capture_doc()
            row = self.capture_row()
            row["payload"]["record"][field] = value
            doc["items"] = [row]
            self.capture_bad(json.dumps(doc).encode())
        self.write("ideas", self.example("idea"))
        for field in ("id", "origin", "decision", "testing", "evidence", "importance", "implementation_status"):
            doc = self.capture_doc()
            row = self.capture_row()
            row.update(match_disposition="refinement", candidate_ids=["IDEA-000001"],
                       operation="refine_record", payload={"fields": {field: "invalid"}})
            doc["items"] = [row]
            self.capture_bad(json.dumps(doc).encode())

    def test_capture_duplicate_ids_and_creation_collision(self):
        doc = self.capture_doc()
        row = self.capture_row()
        doc["items"] = [row, row]
        self.capture_bad(json.dumps(doc).encode())
        doc["items"] = [row, dict(row, id="C000002")]
        self.capture_bad(json.dumps(doc).encode())
        doc["items"] = [row]
        doc["sources"] *= 2
        self.capture_bad(json.dumps(doc).encode())
        self.write("ideas", self.example("idea"))
        doc = self.capture_doc()
        doc["items"] = [row]
        self.capture_bad(json.dumps(doc).encode())

    def test_capture_unsafe_paths_and_ancestor(self):
        path = self.root / "capture"
        path.write_text("unrelated host file", encoding="utf-8")
        self.assertEqual(library.capture(self.root), 1)
        self.assertEqual(path.read_text(encoding="utf-8"), "unrelated host file")
        path.unlink()
        path.mkdir()
        outside = Path(self.temp.name) / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        proposal = path / "proposal.json"
        try:
            proposal.hardlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("hard links unavailable")
        self.assertEqual(library.capture(self.root), 1)
        self.assertEqual(outside.read_text(encoding="utf-8"), "{}")
        proposal.unlink()
        self._link_or_skip(proposal, outside)
        self.assertEqual(library.capture(self.root), 1)
        proposal.unlink()
        outer = Path(self.temp.name)
        actual = outer / "actual"
        actual.mkdir()
        self.root.rename(actual / "catalog")
        link = outer / "linked"
        try:
            link.symlink_to(actual, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory links unavailable")
        self.assertEqual(library.capture(link / "catalog"), 1)

    def test_capture_dossier_projected_size_and_competing_operations(self):
        row = self.example("idea")
        self.write("ideas", row)
        path = self.root / "context/ideas/IDEA-000001.md"
        path.parent.mkdir(parents=True)
        head = "# IDEA-000001 — Context\n\n[Canonical record](../../ideas/records/IDEA-000001.json)\n\n"
        path.write_bytes(head.encode() + b"x" * (library.MAX_DOSSIER_BYTES - len(head.encode())))
        doc = self.capture_doc()
        item = self.capture_row()
        item.update(match_disposition="refinement", candidate_ids=[row["id"]], operation="append_context",
                    payload={"body": "x"})
        doc["items"] = [item]
        self.capture_bad(json.dumps(doc).encode())
        doc["items"] = [item, dict(item, id="C000002")]
        self.capture_bad(json.dumps(doc).encode())



    def test_capture_malformed_intrinsic_payloads_fail_for_all_review_and_basis_states(self):
        import contextlib
        import io

        self.write("ideas", self.example("idea"))
        self.write("features", self.example("feature"))
        for op, kind, fields in (
            ("refine_record", "idea", {"summary": []}),
            ("refine_record", "idea", {"title": "x"}),
            ("refine_record", "idea", {"categories": []}),
            ("refine_record", "idea", {"categories": ["same", "same"]}),
            ("refine_record", "idea", {"benefits": [1]}),
            ("refine_record", "feature", {"acceptance_criteria": "not a list"}),
            ("refine_record", "feature", {"acceptance_criteria": []}),
            ("create_idea", "idea", {"kind": "invalid"}),
            ("create_idea", "idea", {"origin": {"created_by": "human"}}),
            ("create_idea", "idea", {"origin": {"created_by": "unknown", "source": "Synthetic"}}),
            ("create_idea", "idea", {"related_ideas": ["IDEA-000002"]}),
            ("create_feature", "feature", {"title": []}),
            ("create_feature", "feature", {"idea_ids": [1]}),
        ):
            for review in ("pending", "reject", "defer", "retain"):
                for stale in (False, True):
                    with self.subTest(op=op, kind=kind, fields=fields, review=review, stale=stale):
                        doc = self.capture_doc()
                        row = self.capture_row()
                        row["review_state"] = review
                        if stale:
                            doc["basis"]["digest"] = "0" * 64
                        if op == "refine_record":
                            target = "IDEA-000001" if kind == "idea" else "FEAT-000001"
                            row.update(operation=op, target_id=target, match_disposition="refinement",
                                       candidate_ids=[target], payload={"fields": fields})
                        else:
                            record = self.example(kind)
                            record["id"] = "IDEA-000002" if kind == "idea" else "FEAT-000002"
                            record.update(fields)
                            row.update(operation=op, target_id=record["id"], payload={"record": record})
                        doc["items"] = [row]
                        output = io.StringIO()
                        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                            self.capture_bad(json.dumps(doc).encode())
                        self.assertEqual(output.getvalue(), "")

    def test_capture_proposal_link_limit_is_still_enforced(self):
        links = [f"IDEA-{i:06d}" for i in range(2, 259)]
        for op in ("create_idea", "create_feature", "add_relationships"):
            for count in (256, 257):
                with self.subTest(op=op, count=count):
                    row = self.capture_row()
                    if op == "add_relationships":
                        row.update(operation=op, match_disposition="refinement",
                                   candidate_ids=["IDEA-000001"], payload={"idea_ids": links[:count]})
                    elif op == "create_feature":
                        record = self.example("feature")
                        record["idea_ids"] = links[:count]
                        row.update(operation=op, target_id=record["id"], payload={"record": record})
                    else:
                        row["payload"]["record"]["related_ideas"] = links[:count]
                    if count == 256:
                        library.capture_validate_items([row], {"S000001"})
                    else:
                        with self.assertRaises(ValueError):
                            library.capture_validate_items([row], {"S000001"})



    def search_negative_cli(self, *flags, expected=1, action="search"):
        import subprocess
        command = [sys.executable, "-B", str(ROOT / "tools/library.py"), action,
                   "--root", str(self.root), *flags]
        result = subprocess.run(command, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)
        return result.stderr.decode("utf-8", errors="replace")

    def test_search_invalid_queries_fail_without_success_output(self):
        cases = [
            ("--term", ""), ("--term", "two words"), ("--term", "x" * 1025),
            ("--phrase", " "), ("--field", "unknown"), ("--field", "context"),
            ("--filter", "bad=high"), ("--filter", "importance=urgent"), ("--filter", "category="),
            ("--filter", "associated_feature=IDEA-000001"), ("--id", "../outside"),
            ("--id", "idea-000001"), ("--limit", "0"), ("--limit", "501"), ("--offset", "-1"),
            ("--offset", "1"), ("--expect-basis", "invalid"), ("--source-sha", "b" * 39),
            ("--sort", "relevance", "--direction", "desc"), ("--categories", "--sort", "id"),
            ("--categories", "--excerpt"), ("--title", "old"), ("--context",), ("--basis",),
            ("--expect-empty",), tuple(["--term", "x"] * 33), tuple(["--filter", "kind=other"] * 65),
        ]
        for flags in cases:
            with self.subTest(flags=flags[:2]):
                self.search_negative_cli(*flags, expected=2)
        self.search_negative_cli("--filter", "related_id=IDEA-999999")
        for action in ("check", "build", "reconcile", "relationships", "prioritize", "capture"):
            self.search_negative_cli("--term", "x", expected=2, action=action)

    def test_search_validates_unselected_bad_records_and_dossiers(self):
        self.write("ideas", self.example("idea"))
        self.search_negative_cli("--id", "IDEA-000001", "--expect-basis", "0" * 64)
        bad = self.root / "features/records/FEAT-000001.json"
        bad.write_text('{"id":"FEAT-000001","id":"FEAT-000002"}', encoding="utf-8")
        self.search_negative_cli("--id", "IDEA-000001")
        bad.unlink()
        path = self.root / "context/ideas/IDEA-000001.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"bad dossier")
        self.search_negative_cli("--id", "IDEA-000001")
        path.write_bytes(b"x" * (library.MAX_DOSSIER_BYTES + 1))
        self.search_negative_cli("--id", "IDEA-000001")

    def test_search_linked_inputs_fail_closed(self):
        row = self.example("idea")
        self.write("ideas", row)
        path = self.root / "ideas/records/IDEA-000001.json"
        outside = Path(self.temp.name) / "outside.json"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.hardlink_to(outside)
        except (OSError, NotImplementedError):
            # Existing shared hard-link regression covers unsupported filesystems.
            path.write_bytes(outside.read_bytes())
            return
        self.search_negative_cli("--id", row["id"])
        self.assertEqual(outside.read_bytes(), path.read_bytes())

    def test_search_markdown_inert_previews_and_output_limit(self):
        import contextlib
        import io
        row = self.example("idea")
        row["title"] = "<script>alert(1)</script> https://example.invalid \x1b[31m"
        row["summary"] = "# heading\n[click](https://example.invalid) | control"
        self.write("ideas", row)
        args = library.argparse.Namespace(term=None, phrase=None, field=None, filter=None, id=None,
                                         sort=None, direction=None, categories=False, excerpt=False,
                                         include_context=False, limit=None, offset=None, expect_basis=None,
                                         expect_query=None, source_sha=None, match=None, format="markdown")
        parser = library.argparse.ArgumentParser()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.search(self.root, args, parser), 0)
        text = "\n".join(line for line in output.getvalue().splitlines() if not line.startswith("    "))
        self.assertNotIn("<script>", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\n# heading", text)
        self.assertNotIn("](https://example.invalid)", text)
        old = library.SEARCH_MAX_OUTPUT
        try:
            library.SEARCH_MAX_OUTPUT = 100
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(library.search(self.root, args, parser), 1)
            self.assertEqual(output.getvalue(), "")
        finally:
            library.SEARCH_MAX_OUTPUT = old

    def test_search_schema_extension_does_not_invent_feature_categories(self):
        path = self.root / "features/schema/v1/feature.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema["properties"]["categories"] = {"type": "array", "items": {"type": "string"}}
        path.write_text(json.dumps(schema), encoding="utf-8")
        row = self.example("feature")
        row["categories"] = ["Synthetic extension"]
        self.write("features", row)
        self.assertEqual(library.validate(self.root)[0], [])
        basis, ideas, features, refs = library.priority_catalog(self.root)
        query = {"id": None, "expressions": [{"kind": "term", "value": "synthetic"}],
                 "match": "all", "fields": ["categories"], "include_context": False,
                 "filters": {}, "sort": "relevance", "direction": "asc", "mode": "records",
                 "excerpt": False, "limit": 100, "source_sha": None}
        self.assertEqual(library.search_report(self.root, basis, ideas, features, refs, query, 0)["results"], [])



    def test_search_incompatible_custom_schema_reports_clean_diagnostic(self):
        path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema["properties"]["testing"] = {"type": "string"}
        path.write_text(json.dumps(schema), encoding="utf-8")
        row = self.example("idea")
        row["testing"] = "incompatible host extension"
        self.write("ideas", row)
        diagnostic = self.search_negative_cli("--id", row["id"])
        self.assertIn("unsupported custom catalog structure", diagnostic)
        self.assertNotIn("Traceback", diagnostic)



    def compare_negative(self, *flags, expected=1):
        import subprocess
        result = subprocess.run([sys.executable, str(ROOT / "tools/library.py"), "compare",
                                 "--before-root", str(self.root), "--after-root", str(self.root),
                                 "--format", "json", *flags], capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(b"Traceback", result.stderr)
        return result.stderr.decode("utf-8", errors="replace")

    def test_compare_incompatible_empty_schema_and_unsafe_inputs(self):
        path = self.root / "ideas/schema/v1/idea.schema.json"
        original = path.read_bytes()
        spec = json.loads(original)
        spec["properties"]["title"]["type"] = "integer"
        path.write_text(json.dumps(spec), encoding="utf-8")
        self.assertIn("incompatible standard v1", self.compare_negative("--allow-schema-drift"))
        path.write_bytes(original)
        bad = self.root / "ideas/records/IDEA-999999.json"
        bad.write_text('{"id": "IDEA-999999", "id": "IDEA-999999"}', encoding="utf-8")
        self.assertIn("before catalog", self.compare_negative("--id", "IDEA-000001"))
        bad.unlink()
        bad.mkdir()
        self.compare_negative()

    def test_compare_usage_and_legacy_isolation(self):
        import subprocess
        for flags in (("--root", str(self.root)), ("--term", "x"), ("--context-excerpts",),
                      ("--before-sha", "bad"), ("--limit", "0"), ("--offset", "1")):
            with self.subTest(flags=flags):
                self.compare_negative(*flags, expected=2)
        for command in ("check", "build", "reconcile", "relationships", "prioritize", "capture", "search"):
            run = subprocess.run([sys.executable, str(ROOT / "tools/library.py"), command,
                                  "--before-root", str(self.root)], capture_output=True)
            self.assertEqual(run.returncode, 2)
        run = subprocess.run([sys.executable, str(ROOT / "tools/library.py"), "compare"], capture_output=True)
        self.assertEqual(run.returncode, 2)

    def test_compare_output_limit_no_partial_report(self):
        import contextlib
        import io
        args = library.argparse.Namespace(before_root=self.root, after_root=self.root, before_sha=None,
            after_sha=None, id=None, record_type=None, change=None, domain=None, include_unchanged=False,
            details=False, context_excerpts=False, allow_schema_drift=False, limit=None, offset=None,
            expect_before_basis=None, expect_after_basis=None, expect_comparison=None, format="json")
        old = library.COMPARE_MAX_OUTPUT
        try:
            library.COMPARE_MAX_OUTPUT = 100
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(library.compare(args, library.argparse.ArgumentParser()), 1)
            self.assertEqual(out.getvalue(), "")
        finally:
            library.COMPARE_MAX_OUTPUT = old


    def test_compare_schema_const_type_drift_rejected_even_empty(self):
        path = self.root / "ideas/schema/v1/idea.schema.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["properties"]["schema_version"]["const"] = 1.0
        path.write_text(json.dumps(spec), encoding="utf-8")
        self.assertIn("incompatible standard v1", self.compare_negative("--allow-schema-drift"))

    def test_compare_after_input_invalid_despite_filter(self):
        import shutil
        import subprocess
        after = Path(self.temp.name) / "after"
        shutil.copytree(self.root, after)
        row = self.example("idea")
        path = after / "ideas/records" / (row["id"] + ".json")
        row["related_ideas"] = ["IDEA-999999"]
        path.write_text(json.dumps(row), encoding="utf-8")
        result = subprocess.run([sys.executable, str(ROOT / "tools/library.py"), "compare",
            "--before-root", str(self.root), "--after-root", str(after), "--id", "FEAT-999999"],
            capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"after catalog", result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)


    def test_compare_optional_standard_field_cannot_become_required(self):
        path = self.root / "ideas/schema/v1/idea.schema.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["required"].append("decision")
        path.write_text(json.dumps(spec), encoding="utf-8")
        self.assertIn("incompatible required properties",
                      self.compare_negative("--allow-schema-drift"))
        # The same schema on both sides, even with no records, must fail.
        self.assertIn("incompatible required properties", self.compare_negative())

    def test_compare_rejects_records_missing_from_fingerprinted_inventory(self):
        from unittest.mock import patch
        # Model the precise enumeration/validation window without relying on
        # thread timing. Exercise actual inventory and fingerprint code.
        idea = self.example("idea")
        self.write("ideas", idea)
        original_validate = library.validate
        for kind, side in (("idea", "before"), ("feature", "after")):
            with self.subTest(kind=kind, side=side):
                row = self.example(kind)
                if kind == "idea":
                    row["id"] = "IDEA-000002"
                else:
                    row["idea_ids"] = [idea["id"]]
                section = kind + "s"
                path = self.root / section / "records" / (row["id"] + ".json")
                self.assertFalse(path.exists())

                def validate_with_insert(root):
                    self.write(section, row)
                    return original_validate(root)

                try:
                    with patch.object(library, "validate", side_effect=validate_with_insert):
                        with self.assertRaisesRegex(ValueError,
                                side + " catalog: catalog record membership changed"):
                            library.compare_load(self.root, side, None)
                    self.assertTrue(path.is_file())
                    # Once stable, the same record is valid and fingerprinted.
                    stable = library.compare_load(self.root, side, None)
                    self.assertIn(row["id"], stable["rows"])
                    self.assertIn(path.relative_to(self.root).as_posix(), stable["files"])
                finally:
                    if path.exists():
                        path.unlink()


    def test_history_invalid_descriptors_and_legacy_isolation(self):
        import subprocess
        base = [sys.executable, str(ROOT / "tools/library.py")]
        good = json.dumps({"root": str(self.root)})
        for bad in ('{"root":"a","root":"b"}', '{"root":""}', '{"root":"a","gap_before":true}',
                    '{"root":"a","source_time":"2026-02-30T12:00:00Z"}',
                    '{"root":"a","source_sha":"not-a-sha"}', '{"root":"a","unknown":true}'):
            result = subprocess.run(base + ["history", "--snapshot", bad, "--snapshot", good], capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (2, b""), bad)
        for action in ("check", "build", "reconcile", "relationships", "prioritize", "capture", "search", "compare"):
            result = subprocess.run(base + [action, "--snapshot", good], capture_output=True)
            self.assertEqual(result.returncode, 2)
        for flags in (["--root", str(self.root)], ["--offset", "1"], ["--context-excerpts"], ["--id", "FEAT-000001"]):
            result = subprocess.run(base + ["history", "--snapshot", good, "--snapshot", good] + flags, capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (2, b""))

    def test_history_complete_validation_and_consistent_claims(self):
        import shutil
        import subprocess
        after = Path(self.temp.name) / "after"
        shutil.copytree(self.root, after)
        row = self.example("idea")
        self.write("ideas", row)
        def run(claim):
            descriptors = [{"root": str(x), **({"source_sha": "a" * 40} if claim else {})}
                           for x in (self.root, after)]
            return subprocess.run([sys.executable, str(ROOT / "tools/library.py"), "history",
                "--snapshot", json.dumps(descriptors[0]), "--snapshot", json.dumps(descriptors[1]),
                "--id", "IDEA-999999"], capture_output=True)
        result = run(True)
        self.assertEqual((result.returncode, result.stdout), (1, b""))
        self.assertIn(b"inconsistent claimed source", result.stderr)
        row["related_ideas"] = ["IDEA-999999"]
        (after / "ideas/records" / (row["id"] + ".json")).write_text(json.dumps(row), encoding="utf-8")
        result = run(False)
        self.assertEqual((result.returncode, result.stdout), (1, b""))
        self.assertIn(b"observation 2", result.stderr)

    def test_history_resource_refusal_has_no_partial_stdout(self):
        import contextlib
        import io
        from unittest.mock import patch
        descriptor = json.dumps({"root": str(self.root)})
        argv = ["--snapshot", descriptor, "--snapshot", descriptor, "--format", "json"]
        for name, limit in (("HISTORY_MAX_OUTPUT", 100), ("HISTORY_MAX_BYTES", 1)):
            out = io.StringIO()
            with patch.object(library, name, limit), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(library.history(argv), 1)
            self.assertEqual(out.getvalue(), "")



    def test_history_remaining_aggregate_limits_and_snapshot_bounds(self):
        import contextlib
        import io
        from unittest.mock import patch
        idea = self.example("idea")
        other = dict(idea, id="IDEA-000002", related_ideas=[])
        idea["related_ideas"] = [other["id"]]
        self.write("ideas", idea)
        self.write("ideas", other)
        descriptor = json.dumps({"root": str(self.root)})
        argv = ["--snapshot", descriptor, "--snapshot", descriptor, "--format", "json"]
        for name, limit in (("HISTORY_MAX_RECORDS", 3), ("HISTORY_MAX_EDGES", 1),
                            ("HISTORY_MAX_RECURRENCE", 1)):
            output = io.StringIO()
            diagnostic = io.StringIO()
            with patch.object(library, name, limit), contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostic):
                self.assertEqual(library.history(argv), 1, name)
            self.assertEqual(output.getvalue(), "")
            self.assertIn("limit", diagnostic.getvalue())
        parser = library.history_parser()
        for count in (1, 33):
            args = parser.parse_args(["--snapshot", descriptor] * count)
            with self.assertRaises(ValueError):
                library.history_request(args)
        args = parser.parse_args(["--snapshot", descriptor] * 32)
        descriptors, query = library.history_request(args)
        self.assertEqual(len(descriptors), 32)
        self.assertEqual(query["to_observation"], 32)

    def test_history_sequence_binding_exact_fields_and_relocation(self):
        import hashlib
        import shutil
        source = self.root
        relocated = Path(self.temp.name) / "relocated"
        shutil.copytree(source, relocated)
        def report(roots, gap=False):
            args = library.history_parser().parse_args([
                "--snapshot", json.dumps({"root": str(roots[0])}),
                "--snapshot", json.dumps({"root": str(roots[1]), "gap_before": gap}),
                "--format", "json"])
            descriptors, query = library.history_request(args)
            return library.history_report(descriptors, query, 0)
        first = report([source, source])
        moved = report([source, relocated])
        self.assertEqual(first["sequence_digest"], moved["sequence_digest"])
        self.assertEqual(len(first["sequence"]), 2)
        payload = [{k: v for k, v in item.items() if k not in ("idea_count", "feature_count")}
                   for item in first["sequence"]]
        expected = hashlib.sha256(("provenistem-history-sequence-sha256-v1\0" +
                                  json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
                                 .encode("utf-8")).hexdigest()
        self.assertEqual(first["sequence_digest"]["digest"], expected)
        self.assertNotEqual(report([source, relocated], True)["sequence_digest"], first["sequence_digest"])
        self.assertNotIn("root", first["sequence"][0])


    def traceability_negative_cli(self, *flags, expected=2, action="traceability"):
        import subprocess
        command = [sys.executable, "-B", str(ROOT / "tools/library.py"), action,
                   "--root", str(self.root), *flags]
        result = subprocess.run(command, capture_output=True)
        self.assertEqual(result.returncode, expected,
                         result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)
        return result.stderr.decode("utf-8", errors="replace")

    def test_traceability_invalid_queries_fail_without_success_output(self):
        cases = [
            ("--id", "../outside"), ("--id", "idea-000001"),
            ("--filter", "unknown=value"),
            ("--filter", "lifecycle_status=unknown"),
            ("--filter", "originating_idea=FEAT-000001"),
            ("--filter", "has_evidence=yes"),
            ("--gap", "unknown"),
            ("--limit", "0"), ("--limit", "501"), ("--offset", "-1"),
            ("--offset", "1"),
            ("--offset", "1", "--expect-basis", "a" * 64),
            ("--expect-basis", "invalid"), ("--expect-query", "invalid"),
            tuple(["--filter", "has_evidence=true"] * 65),
        ]
        for flags in cases:
            with self.subTest(flags=flags[:2]):
                self.traceability_negative_cli(*flags, expected=2)
        self.traceability_negative_cli("--id", "IDEA-999999", expected=1)
        self.traceability_negative_cli("--filter", "originating_idea=IDEA-999999", expected=1)
        self.traceability_negative_cli("--gap", "testing_incomplete", expected=2, action="search")

    def test_traceability_validates_unselected_records_before_reporting(self):
        valid = self.example("feature")
        invalid = self.example("feature")
        invalid["id"] = "FEAT-000002"
        invalid["testing"] = "malformed testing state"
        self.write("features", valid)
        self.write("features", invalid)
        self.traceability_negative_cli("--id", valid["id"], expected=1)

    def test_traceability_output_and_request_limits_fail_without_partial_output(self):
        output = io.StringIO()
        diagnostic = io.StringIO()
        with patch.object(library, "TRACEABILITY_MAX_OUTPUT", 1):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostic):
                self.assertEqual(library.traceability(
                    ["--root", str(self.root), "--format", "json"]), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("4 MiB", diagnostic.getvalue())

        parser = library.traceability_parser()
        args = parser.parse_args(["--root", str(self.root)])
        with patch.object(library, "TRACEABILITY_MAX_QUERY", 1):
            with self.assertRaisesRegex(ValueError, "128 KiB"):
                library.traceability_request(args)

    def test_traceability_rejects_incompatible_standard_schema_even_when_empty(self):
        path = self.root / "features/schema/v1/feature.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema["properties"]["schema_version"]["const"] = 2
        path.write_text(json.dumps(schema), encoding="utf-8")
        self.traceability_negative_cli("--format", "json", expected=1)


    def test_record_page_invalid_usage_unknown_ids_and_prior_action_isolation(self):
        for flags in ((), ("--id","../outside"), ("--id","idea-000001"),
                      ("--id","IDEA-000001","--expect-basis","bad"),
                      ("--id","IDEA-000001","--format","json"),
                      ("--id","IDEA-000001","--output","file.md")):
            with self.subTest(flags=flags):
                self.traceability_negative_cli(*flags, action="record-page", expected=2)
        self.traceability_negative_cli("--id","IDEA-999999", action="record-page", expected=1)
        self.traceability_negative_cli("--id","IDEA-000001","--expect-basis","b"*64,
                                       action="record-page", expected=1)
        self.traceability_negative_cli("--id","IDEA-000001","--output","file.md",
                                       action="search", expected=2)

    def test_record_page_complete_catalog_validation_and_output_refusal(self):
        row = self.example("idea")
        self.write("ideas", row)
        invalid = self.example("feature")
        invalid["idea_ids"] = ["IDEA-999999"]
        self.write("features", invalid)
        self.traceability_negative_cli("--id",row["id"], action="record-page", expected=1)
        (self.root / "features/records/FEAT-000001.json").unlink()
        output, diagnostic = io.StringIO(), io.StringIO()
        with patch.object(library, "RECORD_PAGE_MAX_OUTPUT", 1):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostic):
                self.assertEqual(library.record_page(["--root",str(self.root),"--id",row["id"]]), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("4 MiB", diagnostic.getvalue())

    def test_record_page_record_controlled_markdown_is_inert_in_all_contexts(self):
        import html
        payload = "A # heading\n- [x] [link](https://evil.invalid) ![image](https://evil.invalid/img) <script> &lt; @user www.evil.invalid a@evil.invalid #123 \u202e \x60code\x60 \\ literal"
        row = self.example("idea")
        row["title"] = payload
        row["summary"] = payload
        row["origin"]["source"] = payload
        row["benefits"] = [payload]
        row["evidence"] = [{"relation":"context","claim":payload,"repository":"example/repo",
                            "commit":"a"*40,"path":"notes/example.md"}]
        self.write("ideas", row)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.record_page(["--root",str(self.root),"--id",row["id"]]), 0)
        page = output.getvalue()
        for unsafe in ("<script>", "[link](", "![image](", "https://evil.invalid", "@user",
                       "www.evil.invalid", "a@evil.invalid", "#123", "\u202e", "\n- [x]", "\x60code\x60"):
            self.assertNotIn(unsafe,page)
        decoded = html.unescape(page)
        self.assertIn(r"A # heading\u000a- [x]", decoded)
        self.assertIn(r"\u202e", decoded)
        self.assertIn(r"\\ literal", decoded)
        self.assertIn("[Canonical JSON](../records/IDEA-000001.json)",page)

    def test_record_page_rejects_invalid_unselected_dossier(self):
        row = self.example("idea")
        self.write("ideas",row)
        folder = self.root / "context/features"
        folder.mkdir(parents=True)
        (folder / "FEAT-000099.md").write_text("Orphan context",encoding="utf-8")
        self.traceability_negative_cli("--id",row["id"],action="record-page",expected=1)



    def test_category_navigation_rejects_conflicting_and_other_action_arguments(self):
        for flags in (("--navigation",),("--categories","--navigation","--id","IDEA-000001"),
                      ("--categories","--navigation","--filter","category=x"),
                      ("--categories","--navigation","--term","x"),
                      ("--categories","--navigation","--phrase","x"),
                      ("--categories","--navigation","--match","all"),
                      ("--categories","--navigation","--field","title"),
                      ("--categories","--navigation","--include-context"),
                      ("--categories","--navigation","--sort","id"),
                      ("--categories","--navigation","--direction","asc"),
                      ("--categories","--navigation","--excerpt"),
                      ("--categories","--navigation","--source-sha","a"*40),
                      ("--categories","--navigation","--context"),
                      ("--categories","--navigation","--limit","501"),
                      ("--categories","--navigation","--offset","1"),
                      ("--categories","--navigation","--expect-basis","bad")):
            with self.subTest(flags=flags):
                self.search_negative_cli(*flags,expected=2)
        for action in ("check","build","reconcile","relationships","prioritize","capture","compare",
                       "history","traceability","record-page"):
            with self.subTest(action=action):
                self.search_negative_cli("--navigation",action=action,expected=2)

    def test_category_navigation_invalid_catalog_metadata_and_unselected_records(self):
        for bad in (None, [], ["repeat","repeat"], 7, [""]):
            with self.subTest(bad=bad):
                row = self.example("idea")
                if bad is None:
                    row.pop("categories")
                else:
                    row["categories"] = bad
                self.write("ideas",row)
                self.search_negative_cli("--categories","--navigation")
        self.write("ideas",self.example("idea"))
        f = self.example("feature")
        f["idea_ids"] = ["IDEA-999999"]
        self.write("features",f)
        self.search_negative_cli("--categories","--navigation")
        (self.root/"features/records/FEAT-000001.json").unlink()
        folder = self.root/"context/features"
        folder.mkdir(parents=True)
        (folder/"FEAT-000099.md").write_text("orphan",encoding="utf-8")
        self.search_negative_cli("--categories","--navigation")

    def test_category_navigation_safe_rendering_and_output_boundary(self):
        import argparse
        payload = "A # heading\n| [link](https://evil.invalid) <script> @user \u202e"
        row = self.example("idea")
        row["title"] = payload
        row["categories"] = [payload]
        self.write("ideas",row)
        snapshot = library.compare_load(self.root,"test",None)
        query = {"mode":"category_navigation","limit":100}
        report = library.category_navigation_report(snapshot,query,0)
        page = library.category_navigation_markdown(report)
        visible = page.split("Complete structured report (inert data):",1)[0]
        for unsafe in ("<script>","[link](","https://evil.invalid","@user","\u202e","\n| [link]"):
            self.assertNotIn(unsafe,visible)
        self.assertIn("[IDEA-000001](ideas/records/IDEA-000001.json)",visible)
        self.assertEqual(report["results"][0]["category"],payload)
        args = argparse.Namespace(categories=True,id=None,term=None,phrase=None,match=None,field=None,
                                  filter=None,sort=None,direction=None,source_sha=None,include_context=False,
                                  excerpt=False,limit=None,offset=None,expect_basis=None,expect_query=None,format="json")
        output, diagnostic = io.StringIO(), io.StringIO()
        with patch.object(library,"SEARCH_MAX_OUTPUT",1):
            with contextlib.redirect_stdout(output),contextlib.redirect_stderr(diagnostic):
                self.assertEqual(library.category_navigation(self.root,args,argparse.ArgumentParser()),1)
        self.assertEqual(output.getvalue(),"")
        self.assertIn("4 MiB",diagnostic.getvalue())



    def test_project_map_invalid_usage_and_other_action_isolation(self):
        for flags in (("--format","markdown"),("--expect-basis","bad"),
                      ("--output","index.html"),("--id","IDEA-000001"),("--navigation",),
                      ("--categories",),("--limit","1"),("--source-sha","a"*40),("--context",),
                      ("--for","json")):
            with self.subTest(flags=flags):
                self.search_negative_cli(*flags,action="project-map",expected=2)
        self.search_negative_cli("--expect-basis","a"*64,action="project-map",expected=1)
        for action in ("check","build","reconcile","relationships","prioritize","capture","search",
                       "compare","history","traceability","record-page"):
            with self.subTest(action=action):
                self.search_negative_cli("--format","html",action=action,expected=2)

    def test_project_map_rejects_invalid_catalog_and_dossiers(self):
        row = self.example("idea")
        row["categories"] = []
        self.write("ideas",row)
        self.search_negative_cli(action="project-map")
        row = self.example("idea")
        row["related_ideas"] = ["IDEA-999999"]
        self.write("ideas",row)
        self.search_negative_cli(action="project-map")
        self.write("ideas",self.example("idea"))
        f = self.example("feature")
        f["idea_ids"] = ["IDEA-999999"]
        self.write("features",f)
        self.search_negative_cli(action="project-map")
        (self.root/"features/records/FEAT-000001.json").unlink()
        folder = self.root/"context/features"
        folder.mkdir(parents=True)
        (folder/"FEAT-000099.md").write_text("orphan",encoding="utf-8")
        self.search_negative_cli(action="project-map")

    def test_project_map_untrusted_content_inert_and_no_external_resources(self):
        from html.parser import HTMLParser
        payload = '"><script src="https://evil.invalid/x"></script><img src=x onerror="alert(1)"><a href="javascript:alert(1)">evil</a>\n\u202e &lt; \\ literal'
        row = self.example("idea")
        row.update(title=payload,summary=payload,categories=[payload])
        self.write("ideas",row)
        report = library.project_map_report(library.compare_load(self.root,"test",None))
        page = library.project_map_html(report)

        class Inspect(HTMLParser):
            def __init__(self):
                super().__init__()
                self.tags,self.attrs,self.data = [],[],[]

            def handle_starttag(self,tag,attrs):
                self.tags.append(tag)
                self.attrs.extend(attrs)

            def handle_data(self,data):
                self.data.append(data)

        parser = Inspect()
        parser.feed(page)
        for tag in ("script","img","iframe","form","object","embed","link","svg","base"):
            self.assertNotIn(tag,parser.tags)
        for name,value in parser.attrs:
            self.assertFalse(name.startswith("on") or name in ("src","srcset","action","style"))
            if name == "href":
                self.assertTrue(value.startswith("#"))
        self.assertIn("default-src 'none'; script-src 'none'",page)
        self.assertNotIn("\u202e",page)
        self.assertIn(r"\u202e","\n".join(parser.data))
        self.assertIn("&lt;script",page)
        self.assertEqual(report["records"][0]["summary"],payload)
        self.assertEqual(report["categories"][0]["label"],payload)

    def test_project_map_both_formats_refuse_oversized_output(self):
        self.write("ideas",self.example("idea"))
        for fmt in ("html","json"):
            output, diagnostic = io.StringIO(),io.StringIO()
            with patch.object(library,"PROJECT_MAP_MAX_OUTPUT",1):
                with contextlib.redirect_stdout(output),contextlib.redirect_stderr(diagnostic):
                    self.assertEqual(library.project_map(["--root",str(self.root),"--format",fmt]),1)
            self.assertEqual(output.getvalue(),"")
            self.assertIn("16 MiB",diagnostic.getvalue())


    def test_project_map_budget_exact_bytes_and_early_serialization_refusal(self):
        row = self.example("idea")
        row.update(title="Map <&> \u00e9 \u202e", categories=["a", "A", "a|b"])
        self.write("ideas",row)
        snapshot = library.compare_load(self.root,"test",None)
        report = library.project_map_report(snapshot)

        # The original HTML renderer accumulated the same fragments in a list
        # and joined them with LF, including the final LF.
        class OriginalFragments:
            def __init__(self, limit):
                self.parts = []
            def append(self, fragment):
                self.parts.append(fragment)
            def extend(self, fragments):
                self.parts.extend(fragments)
            def finish(self):
                return "\n".join(self.parts) + "\n"

        with patch.object(library,"ProjectMapOutput",OriginalFragments):
            old_html = library.project_map_html(report)
        old_json = json.dumps(report,ensure_ascii=True,indent=2,sort_keys=True) + "\n"
        for fmt,renderer,old in (("html",library.project_map_html,old_html),
                                 ("json",library.project_map_json,old_json)):
            size = len(old.encode("utf-8"))
            exact = library.project_map_report(snapshot,size,fmt)
            self.assertEqual(exact,report)
            self.assertEqual(renderer(exact,size).encode("utf-8"),old.encode("utf-8"))
            with self.assertRaisesRegex(ValueError,"16 MiB"):
                renderer(exact,size-1)
        buffer = library.ProjectMapOutput(5)
        buffer.write("\u00e9")
        buffer.append("a")
        before = bytes(buffer.data)
        with self.assertRaisesRegex(ValueError,"16 MiB"):
            buffer.write("\u00e9")
        self.assertEqual(bytes(buffer.data),before)

    def test_project_map_projection_rejects_dense_origin_expansion_before_render(self):
        row = self.example("idea")
        row.update(title="Origin " + "X"*300, categories=["group-%03d"%i for i in range(40)])
        self.write("ideas",row)
        for i in range(1,41):
            feature = self.example("feature")
            feature.update(id=f"FEAT-{i:06d}",title="Feature " + "Y"*300,idea_ids=[row["id"]])
            self.write("features",feature)
        snapshot = library.compare_load(self.root,"test",None)
        report = library.project_map_report(snapshot)
        for fmt,renderer in (("html",library.project_map_html),("json",library.project_map_json)):
            full = renderer(report)
            size = len(full.encode("utf-8"))
            self.assertEqual(library.project_map_report(snapshot,size,fmt),report)
            # The input catalog fits inherited limits; the repeated derived
            # origin-context references alone exceed this small test budget.
            output, diagnostic = io.StringIO(),io.StringIO()
            with patch.object(library,"PROJECT_MAP_MAX_OUTPUT",20000):
                with patch.object(library,"project_map_html",side_effect=AssertionError("render reached")), \
                     patch.object(library,"project_map_json",side_effect=AssertionError("render reached")):
                    with contextlib.redirect_stdout(output),contextlib.redirect_stderr(diagnostic):
                        self.assertEqual(library.project_map(["--root",str(self.root),"--format",fmt]),1)
            self.assertEqual(output.getvalue(),"")
            self.assertIn("16 MiB",diagnostic.getvalue())


    def test_common_path_inspection_preserves_missing_and_type_distinctions(self):
        leaf = self.root / "ideas/INDEX.md"
        self.assertEqual(library.inspect_managed_path(leaf), leaf.lstat())
        self.assertEqual(library.inspect_managed_path(self.root, kind="directory"),
                         self.root.lstat())
        self.assertEqual(library.inspect_managed_path(self.root, kind="file-or-directory"),
                         self.root.lstat())
        with self.assertRaisesRegex(ValueError, "wrong-type managed path"):
            library.inspect_managed_path(self.root)
        with self.assertRaisesRegex(ValueError, "ancestor is not a directory"):
            library.inspect_managed_path(leaf / "child", allow_missing=True)
        missing = self.root / "missing-parent"
        child = missing / "child"
        original = Path.lstat

        def guard(path, *args, **kwargs):
            if path == child:
                self.fail("inspected a descendant of an absent ancestor")
            return original(path, *args, **kwargs)

        with patch.object(Path, "lstat", guard):
            self.assertIsNone(library.inspect_managed_path(child, allow_missing=True))
            with self.assertRaises(FileNotFoundError):
                library.inspect_managed_path(child)
        self.assertFalse(missing.exists())

        def denied(path, *args, **kwargs):
            if path == leaf:
                raise PermissionError("synthetic inaccessible metadata")
            return original(path, *args, **kwargs)

        with patch.object(Path, "lstat", denied):
            with self.assertRaises(PermissionError):
                library.inspect_managed_path(leaf, allow_missing=True)

    def test_common_path_inspection_rejects_lexical_ancestor_before_descendants(self):
        alias = Path(self.temp.name) / "linked-host"
        try:
            alias.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("directory symlinks unavailable here: " + str(exc))
        original = Path.lstat

        def guard(path, *args, **kwargs):
            if alias in path.parents:
                self.fail("inspected a descendant of an unsafe lexical ancestor")
            return original(path, *args, **kwargs)

        try:
            with patch.object(Path, "lstat", guard):
                for candidate in (alias / "ideas/INDEX.md",
                                  alias / ".." / "host/ideas/INDEX.md"):
                    with self.subTest(candidate=candidate):
                        with self.assertRaisesRegex(ValueError, "linked or reparse"):
                            library.inspect_managed_path(candidate, allow_missing=True)
        finally:
            alias.unlink()

    def test_core_schema_size_refused_before_open(self):
        path = self.root / "ideas/schema/v1/idea.schema.json"
        path.write_bytes(b" " * (library.MAX_SCHEMA_BYTES + 1))
        original = Path.open
        def guard(candidate, *args, **kwargs):
            if candidate == path:
                self.fail("oversized schema opened")
            return original(candidate, *args, **kwargs)
        with patch.object(Path, "open", guard):
            errors, _, _ = library.validate(self.root)
        self.assertIn("oversize schema", " ".join(errors))

    def test_core_record_size_refused_before_open(self):
        path = self.root / "ideas/records/IDEA-000001.json"
        path.write_bytes(b" " * (library.MAX_RECORD_BYTES + 1))
        original = Path.open
        def guard(candidate, *args, **kwargs):
            if candidate == path:
                self.fail("oversized record opened")
            return original(candidate, *args, **kwargs)
        with patch.object(Path, "open", guard):
            errors, _, _ = library.validate(self.root)
        self.assertIn("oversize record", " ".join(errors))

    def test_core_shared_budget_covers_both_schemas_and_sections(self):
        self.write("ideas", self.example("idea"))
        self.write("features", self.example("feature"))
        size = sum(p.stat().st_size for p in self.root.rglob("*.json"))
        with patch.object(library, "MAX_CORE_INPUT_BYTES", size):
            self.assertEqual(library.validate(self.root)[0], [])
        with patch.object(library, "MAX_CORE_INPUT_BYTES", size - 1):
            errors, _, _ = library.validate(self.root)
        self.assertIn("aggregate core input budget exceeded", " ".join(errors))

    def test_core_malformed_consumed_bytes_count_toward_budget(self):
        folder = self.root / "ideas/records"
        (folder / "IDEA-000001.json").write_bytes(b"bad-json")
        (folder / "IDEA-000002.json").write_bytes(b"{}")
        budget = [9]
        errors, rows = library.read_records(self.root, "ideas", {}, budget)
        self.assertEqual(rows, {})
        self.assertEqual(budget, [1])
        self.assertIn("bad JSON", " ".join(errors))
        self.assertIn("aggregate core input budget exceeded", " ".join(errors))

    def test_core_directory_limit_stops_before_materializing_extras(self):
        observed = []
        def entries(path):
            for name in (".gitkeep", "IDEA-000001.json", "IDEA-000002.json"):
                observed.append(name)
                yield path / name
            self.fail("enumeration continued past the entry limit")
        with patch.object(library, "MAX_RECORD_FILES", 2), \
             patch.object(library, "iter_local_entries", entries):
            errors, rows = library.read_records(self.root, "ideas", {})
        self.assertEqual(observed, [".gitkeep", "IDEA-000001.json", "IDEA-000002.json"])
        self.assertEqual(rows, {})
        self.assertIn("too many entries", " ".join(errors))

    def test_core_linked_record_and_schema_rejected(self):
        for path in (self.root / "ideas/schema/v1/idea.schema.json",
                     self.root / "ideas/records/IDEA-000001.json"):
            with self.subTest(path=path):
                if not path.exists():
                    self.write("ideas", self.example("idea"))
                raw = path.read_bytes()
                outside = Path(self.temp.name) / ("outside-" + path.name)
                outside.write_bytes(raw)
                path.unlink()
                try:
                    path.hardlink_to(outside)
                except (OSError, NotImplementedError) as exc:
                    self.skipTest(str(exc))
                try:
                    errors, _, _ = library.validate(self.root)
                    self.assertTrue(errors)
                    self.assertIn("linked managed file", " ".join(errors))
                    self.assertEqual(outside.read_bytes(), raw)
                finally:
                    path.unlink()
                    path.write_bytes(raw)

    def test_core_index_read_and_backup_limits_preserve_both_views(self):
        paths = [self.root / section / "INDEX.md" for section in ("ideas", "features")]
        paths[1].write_bytes(b"x" * 2049)
        before = [p.read_bytes() for p in paths]
        with patch.object(library, "MAX_INDEX_BYTES", 2048):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.root, "check"), 1)
                self.assertEqual(library.run(self.root, "build"), 1)
            self.assertIn("oversize index", output.getvalue())
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertFalse(list(self.root.glob("*/.provenistem-index-*")))

    def test_core_derived_index_limit_fails_before_staging(self):
        self.write("ideas", self.example("idea"))
        feature = self.example("feature")
        feature["idea_ids"] = ["IDEA-000001"]
        feature["title"] = "x" * 200
        self.write("features", feature)
        errors, ideas, feats = library.validate(self.root)
        self.assertEqual(errors, [])
        sizes = [len(library.index(kind, rows).encode("utf-8"))
                 for kind, rows in (("ideas", ideas), ("features", feats))]
        self.assertGreater(sizes[1], sizes[0])
        paths = [self.root / section / "INDEX.md" for section in ("ideas", "features")]
        before = [p.read_bytes() for p in paths]
        with patch.object(library, "MAX_INDEX_BYTES", sizes[1] - 1), \
             patch.object(library, "replace_indexes", side_effect=AssertionError("staging reached")):
            self.assertEqual(library.run(self.root, "build"), 1)
        self.assertEqual([p.read_bytes() for p in paths], before)

    def test_core_index_exact_budget_and_legacy_newlines(self):
        self.write("ideas", self.example("idea"))
        errors, ideas, _ = library.validate(self.root)
        self.assertEqual(errors, [])
        expected = library.index("ideas", ideas)
        size = len(expected.encode("utf-8"))
        with patch.object(library, "MAX_INDEX_BYTES", size):
            self.assertEqual(library.index("ideas", ideas), expected)
        with patch.object(library, "MAX_INDEX_BYTES", size - 1):
            with self.assertRaisesRegex(ValueError, "byte limit"):
                library.index("ideas", ideas)
        self.assertEqual(library.run(self.root, "build"), 0)
        path = self.root / "ideas/INDEX.md"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        before = path.read_bytes()
        self.assertEqual(library.run(self.root, "check"), 0)
        self.assertEqual(path.read_bytes(), before)

    def test_linked_launcher_requires_explicit_catalog_root(self):
        """IA-023-Q02: two valid disposable catalogs and a linked launcher."""
        import shutil
        import subprocess
        self.write("ideas", self.example("idea"))
        other = Path(self.temp.name) / "other-catalog"
        shutil.copytree(self.root, other)
        for catalog in (self.root, other):
            (catalog / "tools").mkdir()
            for section in ("ideas", "features"):
                (catalog / section / "INDEX.md").write_bytes(b"stale synthetic view\n")
        launcher = other / "tools/library.py"
        launcher.write_bytes((ROOT / "tools/library.py").read_bytes())
        alias = self.root / "tools/library.py"
        try:
            alias.symlink_to(launcher)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("file symlinks unavailable: " + str(exc))
        views = [catalog / section / "INDEX.md"
                 for catalog in (self.root, other) for section in ("ideas", "features")]
        before = [path.read_bytes() for path in views]

        def invoke(script, *args):
            return subprocess.run([sys.executable, "-B", str(script), *args],
                                  capture_output=True, timeout=30)

        try:
            for args in (("build",), ("check",), ("traceability", "--format", "json"),
                         ("project-map", "--format", "json"),
                         ("record-page", "--id", "IDEA-000001")):
                with self.subTest(args=args):
                    result = invoke(alias, *args)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(b"unsafe implicit catalog launcher", result.stderr)
                    self.assertEqual([path.read_bytes() for path in views], before)
            explicit = invoke(alias, "build", "--root", str(self.root))
            self.assertEqual(explicit.returncode, 0, explicit.stderr + explicit.stdout)
            self.assertNotEqual([path.read_bytes() for path in views[:2]], before[:2])
            self.assertEqual([path.read_bytes() for path in views[2:]], before[2:])
            self.assertEqual(library.run(self.root, "check"), 0)
            normal = invoke(launcher, "build")
            self.assertEqual(normal.returncode, 0, normal.stderr + normal.stdout)
            self.assertEqual(library.run(other, "check"), 0)
        finally:
            alias.unlink()


    def test_rt006_core_schema_semantics_fail_closed(self):
        idea_path = self.root / "ideas/schema/v1/idea.schema.json"
        original = idea_path.read_bytes()
        spec = json.loads(original)
        spec["properties"]["testing"] = {"type": "array"}
        idea_path.write_text(json.dumps(spec), encoding="utf-8")
        idea = self.example("idea")
        idea["testing"] = ["synthetic-invalid-testing"]
        self.write("ideas", idea)
        errors, _, _ = library.validate(self.root)
        self.assertTrue(errors, "incompatible canonical testing shape accepted")

    def test_rt013_cross_library_identity_collision_refused(self):
        self.write("ideas", self.example("idea"))
        feature_path = self.root / "features/schema/v1/feature.schema.json"
        spec = json.loads(feature_path.read_bytes())
        spec["properties"]["id"]["pattern"] = "^IDEA-[0-9]{6}$"
        feature_path.write_text(json.dumps(spec), encoding="utf-8")
        feature = self.example("feature")
        feature["id"] = "IDEA-000001"
        self.write("features", feature)
        before = {p: p.read_bytes() for p in self.root.rglob("*.json")}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertNotEqual(library.reconcile(self.root, "Example"), 0)
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_rt007_canonical_evidence_sha_rejects_terminal_newline(self):
        feature = self.example("feature")
        feature["evidence"] = [{"kind": "other", "claim": "synthetic",
                                "source_sha": "a" * 40 + "\n",
                                "source_path": "src/example.py",
                                "receipt": "synthetic"}]
        self.write("features", feature)
        self.assertTrue(library.validate(self.root)[0])
        feature["evidence"][0]["source_sha"] = "a" * 40
        self.write("features", feature)
        self.assertEqual(library.validate(self.root)[0], [])

    def test_rt009_enum_and_const_json_identity(self):
        for keyword in ("enum", "const"):
            for good, bad in ((1, True), (0, False), ({"value": 1}, {"value": True})):
                with self.subTest(keyword=keyword, good=good):
                    schema = {keyword: [good] if keyword == "enum" else good}
                    self.assertEqual(library.shape(good, schema, "value"), [])
                    self.assertTrue(library.shape(bad, schema, "value"))
        # Retain the existing concrete-type const contract; enum follows
        # JSON number equality. Do not weaken the standard schema drift gate.
        from decimal import Decimal
        self.assertEqual(library.shape(Decimal("1.0"), {"enum": [1]}, "value"), [])
        self.assertTrue(library.shape(Decimal("1.0"), {"const": 1}, "value"))

    def test_rt010_core_schema_rejects_lone_surrogate(self):
        path = self.root / "ideas/schema/v1/idea.schema.json"
        spec = json.loads(path.read_bytes())
        spec["title"] = "\ud800"
        path.write_text(json.dumps(spec), encoding="utf-8")
        self.assertIn("Unicode", " ".join(library.validate(self.root)[0]))

    def test_rt015_build_expect_empty_never_writes(self):
        import subprocess
        paths = [self.root / section / "INDEX.md" for section in ("ideas", "features")]
        for p in paths:
            p.write_bytes(b"STALE SYNTHETIC INDEX\n")
        before = [p.read_bytes() for p in paths]
        result = subprocess.run([sys.executable, "-B", str(ROOT / "tools/library.py"),
                                 "build", "--root", str(self.root), "--expect-empty"],
                                capture_output=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([p.read_bytes() for p in paths], before)

    def test_rt027_portable_evidence_path_components(self):
        for path in (" ", "src/ /file.py", "src/CON.txt", "src/nul",
                     "src/COM1.txt", "src/LPT9", "src/name.", "src/name ",
                     "src/ab\u202ename.py", "src/ab\u2066name.py"):
            with self.subTest(path=path):
                self.assertFalse(library.safe_repo_path(path))
        for path in ("src/Example File.md", "src/console.txt", "src/COM10.txt"):
            with self.subTest(path=path):
                self.assertTrue(library.safe_repo_path(path))

    def test_rt007_canonical_idea_evidence_and_decision_formats(self):
        idea = self.example("idea")
        idea["evidence"] = [{"relation": "supports", "claim": "synthetic",
                             "repository": "synthetic/repo", "commit": "a" * 40 + "\n",
                             "path": "src/example.py"}]
        self.write("ideas", idea)
        self.assertTrue(library.validate(self.root)[0])
        idea["evidence"][0]["commit"] = "a" * 40
        idea.update(lifecycle_status="adopted", decision={
            "decided_by": "owner", "reason": "Synthetic decision",
            "decided_at": "2026-01-01T00:00:00Z"})
        for stamp in ("2026-02-30T00:00:00Z", "2026-01-01T24:00:00Z",
                      "\u0662\u0660\u0662\u0666-01-01T00:00:00Z",
                      "2026-01-01T00:00:00Z\n"):
            with self.subTest(stamp=stamp):
                idea["decision"]["decided_at"] = stamp
                self.write("ideas", idea)
                self.assertTrue(library.validate(self.root)[0])
        idea["decision"]["decided_at"] = "2024-02-29T23:59:59Z"
        self.write("ideas", idea)
        self.assertEqual(library.validate(self.root)[0], [])


    def test_rt030_string_root_api_parity(self):
        self.assertEqual(library.validate(str(self.root)), library.validate(self.root))

    def test_rt030_string_root_run_api_parity(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(library.run(str(self.root), "check"), 0)

    def test_rt016_all_commands_discoverable(self):
        import subprocess
        tool = [sys.executable, "-B", str(ROOT / "tools/library.py")]
        help_result = subprocess.run(tool + ["--help"], capture_output=True, timeout=30)
        self.assertEqual(help_result.returncode, 0)
        for name in ("check", "build", "reconcile", "relationships", "prioritize",
                     "capture", "search", "compare", "history", "traceability",
                     "record-page", "project-map"):
            self.assertIn(name.encode("ascii"), help_result.stdout)
    def test_rt016_root_first_project_map(self):
        import subprocess
        tool = [sys.executable, "-B", str(ROOT / "tools/library.py")]
        first = subprocess.run(tool + ["--root", str(self.root), "project-map", "--format", "json"],
                               capture_output=True, timeout=30)
        last = subprocess.run(tool + ["project-map", "--root", str(self.root), "--format", "json"],
                              capture_output=True, timeout=30)
        self.assertEqual((first.returncode, last.returncode), (0, 0), first.stderr)
        self.assertEqual(json.loads(first.stdout), json.loads(last.stdout))

    def test_rt025_abbreviated_flags_refused(self):
        import subprocess
        paths = [self.root / section / "INDEX.md" for section in ("ideas", "features")]
        before = [p.read_bytes() for p in paths]
        for args in (
            [str(ROOT / "tools/library.py"), "search", "--root", str(self.root), "--for", "json"],
            [str(ROOT / "tools/adopter.py"), str(self.root / "absent"), "--source", str(ROOT),
             "--prof", "full"],
        ):
            with self.subTest(tool=args[0]):
                result = subprocess.run([sys.executable, "-B", *args], capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertFalse((self.root / "absent").exists())

    def test_rt011_bare_cr_json_rejected_consistently(self):
        row = self.example("idea")
        path = self.root / "ideas/records/IDEA-000001.json"
        path.write_bytes(json.dumps(row, indent=2).replace("\n", "\r").encode("utf-8"))
        self.assertTrue(library.validate(self.root)[0])
        with self.assertRaises(ValueError):
            library.priority_catalog(self.root)
        path.write_bytes(json.dumps(row, indent=2).replace("\n", "\r\n").encode("utf-8"))
        self.assertEqual(library.validate(self.root)[0], [])
        library.priority_catalog(self.root)

    def test_rt008_index_bare_autolinks_and_controls_inert(self):
        row = self.example("idea")
        row["title"] = "https://example.invalid www.example.invalid user@example.invalid \x00\x1b\u202e\u2066"
        rendered = library.index("ideas", {row["id"]: row})
        for token in ("https://example.invalid", "www.example.invalid", "user@example.invalid",
                      "\x00", "\x1b", "\u202e", "\u2066"):
            self.assertNotIn(token, rendered)
        self.assertIn("[IDEA-000001](records/IDEA-000001.json)", rendered)


    def test_026_search_markdown_bidi_controls_are_inert(self):
        row = self.example("idea")
        controls = "\u061c\u200e\u200f"
        row["title"] = "Visible title " + controls
        row["summary"] = "Visible summary " + controls
        self.write("ideas", row)
        args = library.argparse.Namespace(term=None, phrase=None, field=None, filter=None, id=None,
                                         sort=None, direction=None, categories=False, excerpt=False,
                                         include_context=False, limit=None, offset=None, expect_basis=None,
                                         expect_query=None, source_sha=None, match=None, format="markdown")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.search(self.root, args, library.argparse.ArgumentParser()), 0)
        for ch in controls:
            self.assertNotIn(ch, output.getvalue())
            self.assertIn("u%04x" % ord(ch), output.getvalue())
        for ch in controls:
            self.assertNotIn(ch, library.search_plain(ch))
    def test_026_markdown_control_policy_boundaries(self):
        for code in (0, 9, 10, 13, 31, 127, 159, 0x061c, 0x200e, 0x200f,
                     0x2028, 0x202e, 0x2066, 0x2069):
            ch = chr(code)
            with self.subTest(code=code):
                self.assertNotIn(ch, library.search_plain(ch))
                self.assertIn("u%04x" % code, library.search_plain(ch))
                self.assertNotIn(ch, library.cell(ch))
        for ch in (" ", "~", chr(160), "é", "漢", "🙂", chr(0x206a)):
            self.assertEqual(library.search_plain(ch), library.legacy_cell(ch))
        self.assertEqual(library.cell("\r\n"), "  ")
        self.assertEqual(library._report_plain("\n\x1b\x7f"),
                         library.cell(r"\x0a\x1b\x7f"))

    def test_026_report_text_context_boundaries(self):
        value = "Visible \u061c\u200e\u200f"
        for render in (library.cell, library.search_plain,
                       library._report_plain, library.record_page_text,
                       library.project_map_text):
            with self.subTest(renderer=render.__name__):
                rendered = render(value)
                for ch in value[-3:]:
                    self.assertNotIn(ch, rendered)
                self.assertIn("Visible", rendered)
        excerpt = {"text": value, "truncated_before": False, "truncated_after": False}
        self.assertEqual(library.excerpt_text(excerpt), library.search_plain(value))


    def test_027_schema_regex_overflow_controlled_cli(self):
        import subprocess
        schema = self.root / "ideas/schema/v1/idea.schema.json"
        spec = json.loads(schema.read_text(encoding="utf-8"))
        spec["properties"]["title"]["pattern"] = "a{4294967296}"
        schema.write_text(json.dumps(spec), encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "tools/library.py"),
                                 "check", "--root", str(self.root)],
                                capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid pattern", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_027_untrusted_diagnostic_controls_are_visible_cli(self):
        import subprocess
        row = self.example("idea")
        controls = "\u001b\u061c\u200e\u200f\u202e"
        row["unknown_" + controls] = "value"
        self.write("ideas", row)
        for flags in (["check"], ["check", "--context"], ["check", "--expect-empty"],
                      ["reconcile", "--title", "example"]):
            with self.subTest(flags=flags):
                result = subprocess.run([sys.executable, "-B", str(ROOT / "tools/library.py"),
                                         *flags, "--root", str(self.root)],
                                        capture_output=True, encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 1)
                self.assertIn("unknown field unknown_", result.stdout)
                for ch in controls:
                    self.assertNotIn(ch, result.stdout)
                    self.assertIn("u%04x" % ord(ch), result.stdout)
                self.assertNotIn("Traceback", result.stderr)
    def test_027_shared_testing_rules_preserve_diagnostic_order(self):
        for section, kind in (("ideas", "idea"), ("features", "feature")):
            row = self.example(kind)
            row["testing"] = {"status": "tested"}
            self.write(section, row)
            problems, _, _ = library.validate(self.root)
            self.assertTrue(any("tested without outcome and references" in e for e in problems), problems)
            row["testing"] = {"status": "planned", "outcome": "pass", "refs": ["claim"]}
            self.write(section, row)
            problems, _, _ = library.validate(self.root)
            self.assertTrue(any("premature testing outcome" in e for e in problems), problems)
            (self.root / section / "records" / (row["id"] + ".json")).unlink()

    def test_027_valid_custom_regex_and_plain_diagnostics(self):
        schema = self.root / "ideas/schema/v1/idea.schema.json"
        spec = json.loads(schema.read_text(encoding="utf-8"))
        spec["properties"]["title"]["pattern"] = "Example:"
        schema.write_text(json.dumps(spec), encoding="utf-8")
        row = self.example("idea")
        self.write("ideas", row)
        self.assertEqual(library.validate(self.root)[0], [])
        self.assertEqual(library._diagnostic_text("ordinary café 漢字"), "ordinary café 漢字")
        for code in (0, 9, 10, 13, 31, 127, 159, 0x061c, 0x200e, 0x200f,
                     0x2028, 0x202e, 0x2066, 0x2069):
            self.assertEqual(library._diagnostic_text(chr(code)), "\\u%04x" % code)


if __name__ == "__main__":
    unittest.main()
