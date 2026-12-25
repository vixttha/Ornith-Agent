"""Offline standard-library regression tests for the optional template."""
import copy
import contextlib
import hashlib
import io
import subprocess
import json
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import library


def example(kind):
    return json.loads((ROOT / "templates" / f"{kind}.example.json").read_text(encoding="utf-8"))


class LibraryTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for kind in ("ideas", "features"):
            (self.root / kind / "records").mkdir(parents=True)
            schema = (self.root / kind / "schema" / "v1")
            schema.mkdir(parents=True)
            src = ROOT / kind / "schema" / "v1" / f"{'idea' if kind == 'ideas' else 'feature'}.schema.json"
            (schema / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            (self.root / kind / "INDEX.md").write_text(library.index(kind, {}), encoding="utf-8")

    def write(self, kind, row):
        (self.root / kind / "records" / (row["id"] + ".json")).write_text(
            json.dumps(row, indent=2) + "\n", encoding="utf-8")


    def navigation_fixture(self):
        idea = example("idea")
        feature = example("feature")
        feature["idea_ids"] = [idea["id"]]
        self.write("ideas", idea)
        self.write("features", feature)
        return {
            "ideas": idea,
            "features": feature,
        }

    def navigation_snapshot(self):
        return {p.relative_to(self.root): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file()}

    def navigation_report(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.reconcile(self.root, "example"), 0)
        return json.loads(output.getvalue())

    def test_028_action_help_discovery_is_read_only(self):
        commands = ("check", "build", "reconcile", "relationships", "prioritize",
                    "capture", "search", "compare", "history", "traceability",
                    "record-page", "project-map")
        before = self.navigation_snapshot()
        for action in commands:
            with self.subTest(action=action):
                result = subprocess.run([sys.executable, "-B", str(ROOT / "tools/library.py"),
                                         action, "--help"], capture_output=True,
                                        encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)
                if action not in ("history", "traceability", "record-page", "project-map"):
                    self.assertIn("All other actions are read-only", " ".join(result.stdout.split()))
                self.assertEqual(result.stderr, "")
        self.assertEqual(self.navigation_snapshot(), before)

    def test_027_one_validation_per_check_operation(self):
        from unittest.mock import patch
        for count in (0, 1):
            if count:
                self.navigation_fixture()
                self.assertEqual(library.run(self.root, "build"), 0)
            before = self.navigation_snapshot()
            for empty, context in ((False, False), (False, True), (True, False), (True, True)):
                with self.subTest(count=count, empty=empty, context=context):
                    output = io.StringIO()
                    with patch.object(library, "validate", wraps=library.validate) as validated:
                        with contextlib.redirect_stdout(output):
                            result = library._check_options(self.root, expect_empty=empty, context=context)
                    self.assertEqual(validated.call_count, 1)
                    self.assertEqual(result, int(bool(count and empty)))
                    if count and empty:
                        self.assertEqual(output.getvalue(), "FAIL: starter must contain zero canonical records\n")
                    else:
                        self.assertIn("index check; STRUCTURE ONLY", output.getvalue())
                        self.assertEqual("context checked;" in output.getvalue(), context)
                    self.assertEqual(self.navigation_snapshot(), before)

    def test_027_priority_preflight_retains_strict_text_order(self):
        self.navigation_fixture()
        schema = self.root / "ideas/schema/v1/idea.schema.json"
        schema.write_text("not JSON", encoding="utf-8")
        record = self.root / "features/records/FEAT-000001.json"
        record.write_bytes(b"\xef\xbb\xbf" + record.read_bytes())
        with self.assertRaisesRegex(ValueError, "invalid text in priority input"):
            library.priority_catalog(self.root)

    def test_navigation_build_resolves_records_and_preserves_bytes(self):
        rows = self.navigation_fixture()
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "build"), 0)
        for section, row in rows.items():
            ident = row["id"]
            index_path = self.root / section / "INDEX.md"
            raw = index_path.read_bytes()
            link = f"[{ident}](records/{ident}.json)"
            self.assertIn(link.encode("ascii"), raw)
            self.assertNotIn(b"\r", raw)
            self.assertTrue((index_path.parent / "records" / (ident + ".json")).is_file())
            self.assertEqual(raw.count(link.encode("ascii")), 1)
            # Explicit byte oracle shared by both operating systems; not generated by library.index.
            singular = "idea" if section == "ideas" else "feature"
            heading = section.title()
            expected = (
                f"# {heading} — index (derived)\n\n"
                f"> Generated from canonical {singular} records. This index is a convenience view; "
                f"the records in `{section}/records/` are authoritative. Optional generator: "
                "`python tools/library.py build`.\n\n"
                f"| ID | {singular.title()} | Lifecycle | Implementation |\n"
                "| --- | --- | --- | --- |\n"
                f"| {link} | {row['title']} | {row['lifecycle_status']} | not\\_planned |\n"
            ).encode("utf-8")
            self.assertEqual(raw, expected)
        after = self.navigation_snapshot()
        for path, data in before.items():
            if path.name != "INDEX.md":
                self.assertEqual(after[path], data)
        self.assertEqual(library.run(self.root, "build"), 0)
        self.assertEqual(self.navigation_snapshot(), after)
        self.assertEqual(library.run(self.root, "check"), 0)

    def test_navigation_legacy_and_mixed_indexes_are_read_only(self):
        rows = self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        linked = {section: (self.root / section / "INDEX.md").read_bytes()
                  for section in rows}
        # Independently specified historic row syntax, not a current renderer flag.
        legacy = {}
        for section, row in rows.items():
            ident = row["id"]
            self.assertIn(f"[{ident}](records/{ident}.json)".encode(), linked[section])
            legacy[section] = linked[section].replace(
                f"[{ident}](records/{ident}.json)".encode(), ident.encode())
        for combination in (("legacy", "legacy"), ("legacy", "linked"),
                            ("linked", "legacy"), ("linked", "linked")):
            with self.subTest(combination=combination):
                for section, mode in zip(rows, combination):
                    (self.root / section / "INDEX.md").write_bytes(
                        (legacy if mode == "legacy" else linked)[section])
                before = self.navigation_snapshot()
                self.assertEqual(library.run(self.root, "check"), 0)
                self.assertEqual(self.navigation_report()["stale_indexes"], [])
                self.assertEqual(self.navigation_snapshot(), before)
        # Stale legacy content must not be accepted just because it has plain IDs.
        (self.root / "ideas/INDEX.md").write_bytes(
            legacy["ideas"].replace(b"| captured |", b"| triaged |"))
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "check"), 1)
        self.assertEqual(self.navigation_report()["stale_indexes"], ["ideas"])
        self.assertEqual(self.navigation_snapshot(), before)
        # Authorized build converts accurate old indexes, not canonical records.
        for section, data in legacy.items():
            (self.root / section / "INDEX.md").write_bytes(data)
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "build"), 0)
        for section, data in linked.items():
            self.assertEqual((self.root / section / "INDEX.md").read_bytes(), data)
        for path, data in before.items():
            if path.name != "INDEX.md":
                self.assertEqual((self.root / path).read_bytes(), data)

    def test_navigation_wrong_targets_and_stale_rows_are_rejected(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        path = self.root / "ideas/INDEX.md"
        original = path.read_bytes()
        target = b"records/IDEA-000001.json"
        self.assertIn(target, original)
        row = next(line for line in original.splitlines(keepends=True)
                   if b"[IDEA-000001]" in line)
        for changed in (original.replace(target, b"../features/records/FEAT-000001.json"),
                        original.replace(target, b"https://example.invalid/a.json"),
                        original.replace(target, b"records/IDEA-999999.json"),
                        original.replace(target, b"records/%2e%2e%2fescape.json"),
                        original.replace(row, b""),
                        original + row,
                        original.replace(b"Example: improve a project workflow", b"Wrong title"),
                        original.replace(b"| captured |", b"| triaged |")):
            with self.subTest(changed=changed):
                path.write_bytes(changed)
                before = self.navigation_snapshot()
                self.assertEqual(library.run(self.root, "check"), 1)
                self.assertEqual(self.navigation_report()["stale_indexes"], ["ideas"])
                self.assertEqual(self.navigation_snapshot(), before)
        path.write_bytes(original)
        self.assertEqual(library.run(self.root, "check"), 0)

    def test_navigation_custom_safe_identifier(self):
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["id"]["pattern"] = "^CUSTOM-[A-Za-z0-9_]+$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = example("idea")
        row["id"] = "CUSTOM-a_b"
        self.write("ideas", row)
        self.assertEqual(library.run(self.root, "build"), 0)
        raw = (self.root / "ideas/INDEX.md").read_bytes()
        self.assertIn(br"[CUSTOM-a\_b](records/CUSTOM-a_b.json)", raw)
        self.assertEqual(library.run(self.root, "check"), 0)

    def test_navigation_unsafe_custom_id_does_not_write_indexes(self):
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["id"]["pattern"] = "^CUSTOM-.+$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        for ident in ("CUSTOM-%2foutside", "CUSTOM-a)b", "CUSTOM-a b", "CUSTOM-a#b"):
            with self.subTest(ident=ident):
                row = example("idea")
                row["id"] = ident
                self.write("ideas", row)
                # An accurate old-format index is still accepted without a write.
                legacy = library.index("ideas", {ident: row}, linked=False)
                (self.root / "ideas/INDEX.md").write_bytes(legacy.encode("utf-8"))
                before = self.navigation_snapshot()
                self.assertEqual(library.run(self.root, "check"), 0)
                self.assertEqual(self.navigation_report()["stale_indexes"], [])
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(library.run(self.root, "build"), 1)
                self.assertIn("unsafe", output.getvalue().lower())
                self.assertEqual(self.navigation_snapshot(), before)
                (self.root / "ideas/records" / (ident + ".json")).unlink()

    def test_navigation_empty_indexes_are_unchanged(self):
        # Use actual distributed LF bytes, not platform-default write_text newlines.
        for section in ("ideas", "features"):
            (self.root / section / "INDEX.md").write_bytes(
                (ROOT / section / "INDEX.md").read_bytes())
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "build"), 0)
        self.assertEqual(self.navigation_snapshot(), before)

    def relationship_fixture(self):
        first = example("idea")
        second = {**example("idea"), "id": "IDEA-000002", "related_ideas": [first["id"]]}
        first["related_ideas"] = [second["id"]]
        isolated = {**example("idea"), "id": "IDEA-000003", "related_ideas": []}
        for row in (first, second, isolated):
            self.write("ideas", row)
        for number, ids in ((1, [second["id"], first["id"]]), (2, [first["id"]]), (3, [])):
            self.write("features", {**example("feature"),
                       "id": f"FEAT-{number:06d}", "idea_ids": ids})

    def relationship_query(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tools/library.py"),
                               "relationships", "--root", str(self.root), *args],
                              capture_output=True)

    def test_relationship_direct_reverse_and_cycle(self):
        self.relationship_fixture()
        before = self.navigation_snapshot()
        result = self.relationship_query("--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = {r["id"]: r for r in json.loads(result.stdout)["records"]}
        def ids(key, field):
            return [r["id"] for r in rows[key][field]]
        self.assertEqual(list(rows), ["FEAT-000001", "FEAT-000002", "FEAT-000003",
                                     "IDEA-000001", "IDEA-000002", "IDEA-000003"])
        self.assertEqual(ids("IDEA-000001", "associated_features"), ["FEAT-000001", "FEAT-000002"])
        self.assertEqual(ids("IDEA-000002", "associated_features"), ["FEAT-000001"])
        self.assertEqual(ids("FEAT-000001", "originating_ideas"), ["IDEA-000001", "IDEA-000002"])
        self.assertEqual(ids("IDEA-000001", "referenced_ideas"), ["IDEA-000002"])
        self.assertEqual(ids("IDEA-000001", "referencing_ideas"), ["IDEA-000002"])
        for key in ("IDEA-000003", "FEAT-000003"):
            for field in ("originating_ideas", "associated_features", "referenced_ideas", "referencing_ideas"):
                self.assertEqual(ids(key, field), [])
        self.assertEqual(self.navigation_snapshot(), before)

    def test_relationship_exact_selection_and_direction(self):
        self.relationship_fixture()
        row = example("idea")
        row["related_ideas"] = []
        self.write("ideas", row)
        result = self.relationship_query("--id", row["id"], "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["record_id"], row["id"])
        self.assertEqual(len(report["records"]), 1)
        selected = report["records"][0]
        self.assertEqual(selected["referenced_ideas"], [])
        self.assertEqual([r["id"] for r in selected["referencing_ideas"]], ["IDEA-000002"])
        self.assertEqual(selected["associated_features"][0]["testing_status"], "untested")
        self.assertEqual(selected["associated_features"][0]["kind"], "feature")

    def test_relationship_markdown_and_json_parity(self):
        self.relationship_fixture()
        before = self.navigation_snapshot()
        query = ["--id", "IDEA-000001"]
        result = self.relationship_query(*query, "--format", "json")
        md = self.relationship_query(*query, "--format", "markdown")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(md.returncode, 0, md.stderr)
        row = json.loads(result.stdout)["records"][0]
        data = [row] + [item for key in ("originating_ideas", "associated_features",
                "referenced_ideas", "referencing_ideas") for item in row[key]]
        for item in data:
            self.assertTrue((self.root / item["path"]).is_file())
            self.assertIn(f"[{item['id']}]({item['path']})".encode(), md.stdout)
        self.assertNotIn(b"FEAT-000003", md.stdout)
        self.assertNotIn(b"\r", md.stdout)
        self.assertNotIn(b"\r", result.stdout)
        self.assertEqual(md.stdout, self.relationship_query(*query).stdout)
        self.assertEqual(result.stdout, self.relationship_query(*query, "--format", "json").stdout)
        self.assertEqual(self.navigation_snapshot(), before)

    def test_relationship_empty_and_unknown_id(self):
        before = self.navigation_snapshot()
        empty = self.relationship_query("--format", "json")
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertEqual(json.loads(empty.stdout)["records"], [])
        self.assertIn(b"No canonical records", self.relationship_query().stdout)
        unknown = self.relationship_query("--id", "IDEA-999999", "--format", "json")
        self.assertNotEqual(unknown.returncode, 0)
        self.assertEqual(unknown.stdout, b"")
        self.assertIn(b"unknown record ID", unknown.stderr)
        self.assertEqual(self.navigation_snapshot(), before)

    def test_relationship_invalid_reference_and_legacy_unsafe_id(self):
        self.write("features", {**example("feature"), "idea_ids": ["IDEA-999999"]})
        result = self.relationship_query("--format", "json")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"unresolved idea", result.stderr)
        (self.root / "features/records/FEAT-000001.json").unlink()
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["id"]["pattern"] = "^CUSTOM-.+$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = {**example("idea"), "id": "CUSTOM-a#b"}
        self.write("ideas", row)
        (self.root / "ideas/INDEX.md").write_bytes(
            library.index("ideas", {row["id"]: row}, linked=False).encode("utf-8"))
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "check"), 0)
        for fmt in ("json", "markdown"):
            result = self.relationship_query("--format", fmt)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"unsafe record ID", result.stderr)
        self.assertEqual(self.navigation_snapshot(), before)

    def test_relationship_markdown_escapes_record_text(self):
        row = {**example("idea"), "title": "Text | [evil](https://invalid.example) <script> café"}
        self.write("ideas", row)
        result = self.relationship_query()
        self.assertEqual(result.returncode, 0, result.stderr)
        md = result.stdout.decode("utf-8")
        self.assertIn("&#124;", md)
        self.assertIn("&lt;script&gt;", md)
        self.assertNotIn("[evil](https://invalid.example)", md)
        self.assertIn("café", md)
        raw = self.relationship_query("--format", "json")
        self.assertEqual(json.loads(raw.stdout)["records"][0]["title"], row["title"])

    def test_relationship_custom_id_collision_is_not_silently_combined(self):
        schema_path = self.root / "features/schema/v1/feature.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["id"]["pattern"] = "^IDEA-[0-9]{6}$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        idea = example("idea")
        self.write("ideas", idea)
        self.write("features", {**example("feature"), "id": idea["id"], "idea_ids": [idea["id"]]})
        before = self.navigation_snapshot()
        result = self.relationship_query("--format", "json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"ambiguous record ID", result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(self.navigation_snapshot(), before)

    def test_relationship_cli_options_do_not_change_existing_commands(self):
        for action in ("check", "build", "reconcile"):
            for extra in (["--id", "IDEA-000001"], ["--format", "json"]):
                cmd = [sys.executable, str(ROOT / "tools/library.py"), action,
                       "--root", str(self.root), *extra]
                self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        for extra in (["--title", "x"], ["--expect-empty"]):
            self.assertNotEqual(self.relationship_query(*extra).returncode, 0)

    def dossier(self, section="ideas", ident="IDEA-000001", body="Context café — example.",
                newline="\n"):
        path = self.root / "context" / section / (ident + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        content = (f"# {ident} — Context\n\n"
                   f"[Canonical record](../../{section}/records/{ident}.json)\n\n"
                   f"{body}\n").replace("\n", newline)
        path.write_bytes(content.encode("utf-8"))
        return path

    def context_query(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tools/library.py"),
                               "check", "--root", str(self.root), "--context", *args],
                              capture_output=True)

    def test_context_optional_and_legacy_unrelated_paths(self):
        before = self.navigation_snapshot()
        self.assertEqual(self.context_query("--expect-empty").returncode, 0)
        self.assertEqual(before, self.navigation_snapshot())
        (self.root / "context").write_bytes(b"unrelated host file")
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "check"), 0)
        result = self.context_query()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"wrong-type context entry", result.stdout)
        self.assertNotIn(b"PASS:", result.stdout)
        self.assertEqual(before, self.navigation_snapshot())

    def test_context_two_kinds_multiple_dossiers_and_unicode(self):
        self.navigation_fixture()
        second = {**example("idea"), "id": "IDEA-000002"}
        self.write("ideas", second)
        self.assertEqual(library.run(self.root, "build"), 0)
        first = self.dossier()
        self.dossier("ideas", second["id"], newline="\r\n")
        self.dossier("features", "FEAT-000001", body="Unknown details.\n[External data](https://invalid.example)")
        (self.root / "context/README.md").write_bytes(b"# Host navigation")
        (self.root / "context/unrelated.txt").write_bytes(b"Unrelated")
        before = self.navigation_snapshot()
        result = self.context_query()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"context checked", result.stdout)
        self.assertIn("café".encode(), first.read_bytes())
        self.assertEqual(before, self.navigation_snapshot())

    def test_context_malformed_heading_backlink_body_and_encoding(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        path = self.dossier()
        valid = path.read_bytes()
        variants = (
            (valid.replace(b"# IDEA-000001", b"# IDEA-999999"), b"heading"),
            (valid.replace(b"../../ideas/", b"../../features/"), b"backlink"),
            (valid.replace(b"../../ideas/", b"https://invalid.example/"), b"backlink"),
            (b"# IDEA-000001 \xe2\x80\x94 Context\n\n", b"backlink"),
            (valid.split(b"\n\n")[0] + b"\n\n" + valid.split(b"\n\n")[1] + b"\n\n", b"empty dossier"),
            (b"\xff" + valid, b"UTF-8"),
            (b"\xef\xbb\xbf" + valid, b"BOM"),
            (valid + b"\x00", b"NUL"),
            (valid + b"\r", b"carriage return"),
            (b"", b"heading"),
        )
        for raw, diagnostic in variants:
            with self.subTest(diagnostic=diagnostic):
                path.write_bytes(raw)
                before = self.navigation_snapshot()
                result = self.context_query()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stdout)
                self.assertNotIn(b"PASS:", result.stdout)
                self.assertEqual(before, self.navigation_snapshot())

    def test_context_orphan_and_case_mismatch(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        for ident in ("IDEA-999999", "idea-000001"):
            path = self.dossier(ident=ident)
            before = self.navigation_snapshot()
            result = self.context_query()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"orphan dossier or case-mismatched", result.stdout)
            self.assertEqual(before, self.navigation_snapshot())
            path.unlink()

    def test_context_unsafe_and_wrong_type_entries(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        path = self.dossier(ident="CUSTOM-a#b")
        result = self.context_query()
        self.assertIn(b"unsafe dossier ID", result.stdout)
        self.assertNotEqual(result.returncode, 0)
        path.unlink()
        wrong = path.parent / "unexpected.txt"
        wrong.write_bytes(b"data")
        self.assertIn(b"Markdown dossier filename", self.context_query().stdout)
        wrong.unlink()
        path.mkdir()
        self.assertIn(b"wrong-type context entry", self.context_query().stdout)
        path.rmdir()
        (self.root / "context/README.md").mkdir()
        self.assertIn(b"wrong-type context entry", self.context_query().stdout)

    def test_context_symlink_entries_are_not_read(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        path = self.dossier()
        target = self.root / "external.md"
        target.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        result = self.context_query()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"linked or wrong-type", result.stdout)
        self.assertTrue(path.is_symlink())
        path.unlink()
        path.parent.rmdir()
        try:
            path.parent.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        result = self.context_query()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"linked or wrong-type", result.stdout)

    def test_context_hard_link_and_linked_orientation(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        path = self.dossier()
        target = self.root / "external.md"
        target.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.hardlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        result = self.context_query()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"linked or wrong-type", result.stdout)
        self.assertEqual(path.read_bytes(), target.read_bytes())
        path.unlink()
        self.dossier()
        orientation = self.root / "context/README.md"
        orientation.hardlink_to(target)
        result = self.context_query()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"context/README.md", result.stdout)
        self.assertIn(b"linked or wrong-type", result.stdout)

    def test_context_size_and_entry_bounds(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        path = self.dossier()
        data = path.read_bytes()
        limit = 256 * 1024
        path.write_bytes(data + b"x" * (limit - len(data)))
        self.assertEqual(self.context_query().returncode, 0)
        path.write_bytes(path.read_bytes() + b"x")
        self.assertIn(b"oversized dossier", self.context_query().stdout)
        path.write_bytes(data)
        self.dossier(ident="IDEA-000002")
        original = library.MAX_RECORD_FILES
        try:
            library.MAX_RECORD_FILES = 1
            problems = library.validate_context(self.root, {"IDEA-000001": {}}, {})
            self.assertTrue(any("too many context entries" in p for p in problems))
        finally:
            library.MAX_RECORD_FILES = original

    def test_context_custom_safe_and_unsafe_legacy_ids(self):
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["id"]["pattern"] = "^CUSTOM-.+$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        safe = {**example("idea"), "id": "CUSTOM-a_b"}
        unsafe = {**example("idea"), "id": "CUSTOM-a#b"}
        for row in (safe, unsafe):
            self.write("ideas", row)
        (self.root / "ideas/INDEX.md").write_bytes(
            library.index("ideas", {row["id"]: row for row in (safe, unsafe)},
                          linked=False).encode("utf-8"))
        self.dossier(ident=safe["id"])
        self.assertEqual(self.context_query().returncode, 0)
        self.dossier(ident=unsafe["id"])
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "check"), 0)
        self.assertIn(b"unsafe dossier ID", self.context_query().stdout)
        self.assertEqual(before, self.navigation_snapshot())

    def test_context_case_colliding_canonical_ids(self):
        # Exercise collision detection independent of filesystem case sensitivity.
        path = self.dossier()
        problems = library.validate_context(self.root, {
            "IDEA-000001": {}, "idea-000001": {}}, {})
        self.assertTrue(any("case-colliding canonical record IDs" in p for p in problems))
        alternate = path.with_name("idea-000001.md")
        if not alternate.exists():
            alternate.write_bytes(path.read_bytes())
            problems = library.validate_context(self.root, {"IDEA-000001": {}}, {})
            self.assertTrue(any("case-colliding dossier filename" in p for p in problems))

    def test_context_does_not_change_existing_operations(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        old = self.navigation_snapshot()
        rel = self.relationship_query("--format", "json").stdout
        md = self.relationship_query("--format", "markdown").stdout
        report = self.navigation_report()
        self.dossier()
        before = self.navigation_snapshot()
        self.assertEqual(library.run(self.root, "check"), 0)
        self.assertEqual(library.run(self.root, "build"), 0)
        self.assertEqual(self.relationship_query("--format", "json").stdout, rel)
        self.assertEqual(self.relationship_query("--format", "markdown").stdout, md)
        self.assertEqual(self.navigation_report(), report)
        self.assertEqual(before, self.navigation_snapshot())
        for path, data in old.items():
            self.assertEqual(data, before[path])
        for action, extra in (("build", []), ("reconcile", ["--title", "example"]),
                              ("relationships", ["--format", "json"])):
            result = subprocess.run([sys.executable, str(ROOT / "tools/library.py"),
                                     action, "--root", str(self.root), "--context", *extra],
                                    capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"--context requires check", result.stderr)
        self.assertEqual(before, self.navigation_snapshot())

    def test_current_library_is_valid_even_when_populated(self):
        self.assertEqual(library.run(ROOT, "check"), 0)

    def test_examples_pass_schema(self):
        self.assertFalse(library.shape(example("idea"), json.loads(
            (ROOT / "ideas/schema/v1/idea.schema.json").read_text()), "idea"))
        self.assertFalse(library.shape(example("feature"), json.loads(
            (ROOT / "features/schema/v1/feature.schema.json").read_text()), "feature"))

    def test_round_trip_indexes(self):
        idea = example("idea")
        feature = example("feature")
        feature["idea_ids"] = [idea["id"]]
        self.write("ideas", idea)
        self.write("features", feature)
        self.assertEqual(library.run(self.root, "build"), 0)
        self.assertEqual(library.run(self.root, "check"), 0)
        self.assertIn(idea["title"], (self.root / "ideas/INDEX.md").read_text())

    def test_reconcile_populated_stale_catalog_is_read_only(self):
        idea = example("idea")
        idea["title"] = "Preserve Project Progress"
        feature = example("feature")
        feature["idea_ids"] = [idea["id"]]
        self.write("ideas", idea)
        self.write("features", feature)
        before = {p.relative_to(self.root): p.read_bytes()
                  for p in self.root.rglob("*") if p.is_file()}
        for _ in range(2):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.reconcile(self.root, "  PRESERVE  project progress "), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["stale_indexes"], ["ideas", "features"])
            self.assertEqual({x["id"]: x["match"] for x in result["matches"]},
                             {idea["id"]: "literal", feature["id"]: "related"})
        after = {p.relative_to(self.root): p.read_bytes()
                 for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_reconcile_invalid_catalog_and_empty_query_fail_closed(self):
        self.write("features", {**example("feature"), "idea_ids": ["IDEA-999999"]})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(library.reconcile(self.root, "example"), 1)
            self.assertEqual(library.reconcile(self.root, " "), 1)

    def test_reconcile_cli_no_match_is_not_acceptance(self):
        self.write("ideas", example("idea"))
        self.assertEqual(library.run(self.root, "build"), 0)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/library.py"), "reconcile",
             "--root", str(self.root), "--title", "nonexistent literal"],
            capture_output=True, text=True, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report["matches"], [])
        self.assertEqual(report["stale_indexes"], [])
        self.assertIn("owner review required", report["scope"])

    def test_stale_index_is_rejected(self):
        self.write("ideas", example("idea"))
        self.assertEqual(library.run(self.root, "check"), 1)

    def test_missing_idea_link_is_rejected(self):
        feature = example("feature")
        feature["idea_ids"] = ["IDEA-000999"]
        self.write("features", feature)
        self.assertIn("unresolved idea", " ".join(library.validate(self.root)[0]))

    def test_decision_needed_for_adoption(self):
        idea = example("idea")
        idea["lifecycle_status"] = "adopted"
        self.write("ideas", idea)
        self.assertIn("without recorded decision", " ".join(library.validate(self.root)[0]))

    def test_false_verified_feature_rejected(self):
        feat = example("feature")
        feat["lifecycle_status"] = "verified"
        self.write("features", feat)
        self.assertIn("unsupported verified", " ".join(library.validate(self.root)[0]))

    def test_unsafe_evidence_path_rejected(self):
        feat = example("feature")
        feat["evidence"] = [{"kind":"test", "claim":"test", "source_sha":"a"*40,
                             "source_path":"../outside", "receipt":"claimed"}]
        self.write("features", feat)
        self.assertIn("unsafe evidence path", " ".join(library.validate(self.root)[0]))

    def test_unknown_root_field_rejected(self):
        idea = example("idea")
        idea["automatic_release"] = True
        self.write("ideas", idea)
        self.assertIn("unknown field automatic_release", " ".join(library.validate(self.root)[0]))

    def test_wrong_filename_rejected(self):
        p = self.root / "ideas/records/IDEA-999999.json"
        p.write_text(json.dumps(example("idea")), encoding="utf-8")
        self.assertIn("mismatched ID", " ".join(library.validate(self.root)[0]))

    def test_generic_examples_have_no_source_product_records(self):
        for kind in ("idea", "feature"):
            self.assertNotIn("PRIVATE-HOST-RECORD-DO-NOT-SHIP", json.dumps(example(kind)))
        self.assertNotIn("Governance-Branch", json.dumps(example("idea")))



    def priority_fixture(self, count=3):
        for i in range(1, count + 1):
            row = example("idea")
            row["id"] = f"IDEA-{i:06d}"
            row["related_ideas"] = []
            self.write("ideas", row)
        basis, ideas, features, refs = library.priority_catalog(self.root)
        rows = []
        for ident in sorted(ideas):
            rows.append({
                "idea_id": ident, "assessment_status": "reviewed",
                "disposition": "active", "importance": "high", "urgency": "moderate",
                "foundational_value": "major", "complexity": "medium", "risk": "low",
                "readiness": "ready", "confidence": "high", "prerequisites": [],
                "external_blockers": [], "unresolved_material_risk": False,
                "reasoning": {k: "Synthetic rationale." for k in library.PRIORITY_REASON_KEYS},
                "source_references": [f"ideas/records/{ident}.json"],
                "review": {"reviewed_by": "owner", "reviewed_at": "2026-01-01T00:00:00Z",
                           "reason": "Synthetic review."},
            })
        return {"schema_version": 1, "basis": basis, "weights": dict(library.PRIORITY_WEIGHTS),
                "assessments": rows}

    def priority_write(self, doc):
        folder = self.root / "prioritization"
        folder.mkdir(exist_ok=True)
        (folder / "assessments.json").write_text(json.dumps(doc), encoding="utf-8")

    def priority_result(self, doc=None, fmt="json"):
        if doc is not None:
            self.priority_write(doc)
        before = self.navigation_snapshot()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.prioritize(self.root, output_format=fmt), 0)
        self.assertEqual(before, self.navigation_snapshot())
        return json.loads(output.getvalue()) if fmt == "json" else output.getvalue()

    def test_priority_blank_and_absent(self):
        self.assertEqual(self.priority_result()["idea_count"], 0)
        self.priority_fixture()
        result = self.priority_result()
        self.assertEqual(result["idea_count"], 3)
        self.assertEqual(result["freshness"], "absent")
        self.assertEqual(result["ready_recommendations"], [])
        self.assertTrue(all(r["reasons"] == ["unassessed"] for r in result["records"]))

    def test_priority_review_timestamp_calendar_and_time(self):
        doc = self.priority_fixture(1)
        row = doc["assessments"][0]
        for value in ("2026-01-01T00:00:00Z", "2024-02-29T23:59:59Z",
                      "2000-02-29T00:00:00Z", "0001-01-01T00:00:00Z",
                      "9999-12-31T23:59:59Z"):
            with self.subTest(valid=value):
                row["review"]["reviewed_at"] = value
                self.assertEqual(self.priority_result(doc)["ready_recommendations"],
                                 [row["idea_id"]])
        for value in ("2026-02-30T25:61:61Z", "2026-02-29T00:00:00Z",
                      "1900-02-29T00:00:00Z", "2026-04-31T00:00:00Z",
                      "0000-01-01T00:00:00Z", "2026-00-01T00:00:00Z",
                      "2026-13-01T00:00:00Z", "2026-01-00T00:00:00Z",
                      "2026-01-32T00:00:00Z", "2026-01-01T24:00:00Z",
                      "2026-01-01T00:60:00Z", "2026-01-01T00:00:60Z",
                      "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00.0Z",
                      "\u0662\u0660\u0662\u0666-01-01T00:00:00Z", None, 2026):
            with self.subTest(invalid=value):
                row["review"]["reviewed_at"] = value
                self.priority_write(doc)
                before = self.navigation_snapshot()
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    self.assertEqual(library.prioritize(self.root, output_format="json"), 1)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn("invalid review metadata", stderr.getvalue())
                self.assertEqual(before, self.navigation_snapshot())

    def test_priority_exact_scoring_and_ties(self):
        doc = self.priority_fixture()
        a, b, c = doc["assessments"]
        a.update(importance="critical", urgency="immediate", foundational_value="transformative",
                 complexity="trivial")
        c.update(importance="low", urgency="none", foundational_value="none", complexity="very_high")
        result = self.priority_result(doc)
        self.assertEqual([r["score"] for r in result["records"]], ["100", "67", "12"])
        self.assertEqual(result["ready_recommendations"], [a["idea_id"], b["idea_id"], c["idea_id"]])
        doc["assessments"].reverse()
        self.assertEqual(result, self.priority_result(doc))
        b.update(importance="critical", urgency="immediate", foundational_value="transformative",
                 complexity="trivial")
        self.assertEqual(self.priority_result(doc)["ready_recommendations"][:2], [a["idea_id"], b["idea_id"]])
        doc["weights"] = {"importance": 1, "urgency": 0, "foundational_value": 0, "relative_ease": 99}
        self.assertEqual(self.priority_result(doc)["records"][2]["score"], "0.25")
        c["urgency"] = "unknown"
        self.assertIsNone(self.priority_result(doc)["records"][2]["score"])

    def test_priority_readiness_risk_confidence_and_draft(self):
        doc = self.priority_fixture(5)
        a, b, c, d, e = doc["assessments"]
        a["readiness"] = "not_ready"
        b["risk"] = "unknown"
        c["confidence"] = "low"
        d["assessment_status"] = "draft"
        del d["review"]
        result = self.priority_result(doc)
        self.assertEqual(result["ready_recommendations"], [e["idea_id"]])
        self.assertEqual(len(result["implementation_priority"]), 4)
        self.assertEqual(len(result["importance_ranking"]), 4)
        markdown = self.priority_result(fmt="markdown")
        for ident in [r["idea_id"] for r in result["records"]]:
            self.assertIn(ident, markdown)
        self.assertIn("draft assessment", markdown)
        self.assertIn("unresolved or unknown risk", markdown)

    def test_priority_cycles_and_independent_candidates(self):
        doc = self.priority_fixture(4)
        a, b, c, d = doc["assessments"]
        a["prerequisites"] = [b["idea_id"]]
        b["prerequisites"] = [a["idea_id"]]
        c["prerequisites"] = [a["idea_id"]]
        result = self.priority_result(doc)
        self.assertEqual(result["ready_recommendations"], [d["idea_id"]])
        self.assertTrue(all("dependency cycle or dependent on cycle" in r["reasons"]
                            for r in result["records"][:3]))

    def test_priority_fulfillment_requires_review_and_evidence(self):
        doc = self.priority_fixture()
        a, b, c = doc["assessments"]
        b["prerequisites"] = [a["idea_id"]]
        c["prerequisites"] = [b["idea_id"]]
        a["disposition"] = "fulfilled"
        result = self.priority_result(doc)
        self.assertEqual(result["ready_recommendations"], [])
        self.assertIn("fulfillment not established", result["records"][0]["reasons"])
        feature = example("feature")
        feature.update(lifecycle_status="verified", implementation_status="implemented",
                       idea_ids=[a["idea_id"]],
                       testing={"status": "tested", "outcome": "pass", "refs": ["fixture"]},
                       evidence=[{"kind": "test", "claim": "Synthetic evidence",
                                  "source_sha": "a"*40, "source_path": "src/example.py",
                                  "receipt": "fixture"}])
        self.write("features", feature)
        doc["basis"] = library.priority_catalog(self.root)[0]
        a["source_references"].append(f"features/records/{feature['id']}.json")
        result = self.priority_result(doc)
        self.assertTrue(result["records"][0]["fulfilled"])
        self.assertEqual(result["ready_recommendations"], [b["idea_id"]])
        self.assertFalse(result["records"][2]["eligible"])

    def test_026_actual_report_renderers_keep_bidi_data_inert(self):
        controls = "\u061c\u200e\u200f"
        idea = example("idea")
        idea["title"] = "Visible idea " + controls
        idea["summary"] = "Visible summary " + controls
        idea["categories"] = ["Visible category " + controls]
        feature = example("feature")
        feature["title"] = "Visible feature " + controls
        feature["idea_ids"] = [idea["id"]]

        def check_visible(markdown, token):
            visible = "\n".join(line for line in markdown.splitlines()
                                if not line.startswith("    "))
            self.assertIn(token, visible)
            for ch in controls:
                self.assertNotIn(ch, visible)
                self.assertIn("u%04x" % ord(ch), visible)

        self.write("ideas", idea)
        self.write("features", feature)
        for flags, token in (((), "Visible idea"),
                             (("--categories",), "Visible category"),
                             (("--categories", "--navigation"), "Visible idea")):
            check_visible(self.search_cli(*flags, fmt="markdown"), token)
        check_visible(self.relationship_query().stdout.decode("utf-8"), "Visible idea")
        check_visible(self.priority_result(fmt="markdown"), "Visible idea")
        report = self.capture_result()
        report["diagnostics"].append({"message": "Visible diagnostic " + controls})
        check_visible(library.capture_markdown(report), "Visible diagnostic")
        a, b = self.compare_fixture()
        self.compare_put(b, idea)
        self.compare_put(b, feature)
        check_visible(self.compare_cli(a, b, fmt="markdown"), "Visible idea")
        history = self.history_cli([a, b], "--details")
        self.assertEqual(history.returncode, 0, history.stderr)
        check_visible(history.stdout.decode("utf-8"), "Visible idea")
        check_visible(self.traceability_cli(b, "--details", fmt="markdown"), "Visible feature")
        self.assertEqual(next(row for row in self.search_cli()["results"]
                              if row["id"] == idea["id"])["title"], idea["title"])

    def test_026_catalog_digest_framing_parity(self):
        def expected():
            digest = hashlib.sha256(b"provenistem-catalog-sha256-v1\0")
            paths = sorted(path for path in self.root.rglob("*")
                           if path.suffix == ".json")
            for path in paths:
                name = path.relative_to(self.root).as_posix().encode("utf-8")
                raw = path.read_bytes().replace(b"\r\n", b"\n")
                for part in (name, raw):
                    digest.update(len(part).to_bytes(8, "big"))
                    digest.update(part)
            return digest.hexdigest()
        self.assertEqual(library.priority_catalog(self.root)[0]["digest"], expected())
        self.navigation_fixture()
        self.assertEqual(library.priority_catalog(self.root)[0]["digest"], expected())
        snapshot = library.compare_load(self.root, "fixture", None)
        self.assertEqual(snapshot["basis"]["digest"], expected())
        path = self.root / "ideas/records/IDEA-000001.json"
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(library.priority_catalog(self.root)[0]["digest"], expected())

    def test_priority_basis_newline_and_derived_exclusions(self):
        doc = self.priority_fixture()
        before = doc["basis"]
        self.priority_write(doc)
        index = self.root / "ideas/INDEX.md"
        index.write_text("derived", encoding="utf-8")
        self.assertEqual(library.priority_catalog(self.root)[0], before)
        p = self.root / "ideas/records/IDEA-000001.json"
        p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(library.priority_catalog(self.root)[0], before)
        d = self.root / "context/ideas"
        d.mkdir(parents=True)
        (d / "IDEA-000001.md").write_text(
            "# IDEA-000001 — Context\n\n[Canonical record](../../ideas/records/IDEA-000001.json)\n\nSynthetic context.\n",
            encoding="utf-8")
        self.assertNotEqual(library.priority_catalog(self.root)[0], before)
        stale = self.priority_result()
        self.assertEqual(stale["freshness"], "stale")
        self.assertEqual(stale["ready_recommendations"], [])
        self.assertEqual(stale["implementation_priority"], [])

    def test_priority_related_ideas_not_dependencies_and_canonical_exclusion(self):
        doc = self.priority_fixture()
        a, b, c = doc["assessments"]
        p = self.root / "ideas/records/IDEA-000001.json"
        row = json.loads(p.read_text(encoding="utf-8"))
        row["related_ideas"] = [b["idea_id"]]
        self.write("ideas", row)
        doc["basis"] = library.priority_catalog(self.root)[0]
        b["external_blockers"] = ["Synthetic external blocker"]
        result = self.priority_result(doc)
        self.assertEqual(result["ready_recommendations"], [a["idea_id"], c["idea_id"]])
        row.update(lifecycle_status="parked", decision={"decided_by": "owner",
                   "decided_at": "2026-01-01T00:00:00Z", "reason": "Synthetic decision."})
        self.write("ideas", row)
        doc["basis"] = library.priority_catalog(self.root)[0]
        result = self.priority_result(doc)
        self.assertIn("conflicting active disposition", result["records"][0]["reasons"])
        self.assertEqual(result["ready_recommendations"], [c["idea_id"]])

    def test_priority_original_basis_and_rating_differences(self):
        doc = self.priority_fixture(1)
        doc["basis"]["source_sha"] = "a" * 40
        result = self.priority_result(doc)
        self.assertEqual(result["assessment_basis"], doc["basis"])
        row = result["records"][0]
        self.assertEqual(row["rating_differences"], {
            k: {"canonical": row["canonical_" + k], "assessed": row["assessment"][k]}
            for k in ("importance", "complexity")
            if row["canonical_" + k] != row["assessment"][k]})
        p = self.root / "ideas/records/IDEA-000001.json"
        idea = json.loads(p.read_text(encoding="utf-8"))
        idea["summary"] += " Changed."
        self.write("ideas", idea)
        stale = self.priority_result()
        self.assertEqual(stale["assessment_basis"], doc["basis"])
        self.assertNotEqual(stale["basis"]["digest"], doc["basis"]["digest"])
        self.assertEqual(stale["ready_recommendations"], [])
        markdown = self.priority_result(fmt="markdown")
        self.assertIn(doc["basis"]["digest"], markdown)
        self.assertIn("a" * 40, markdown)
        self.assertIn("Rating differences:", markdown)

    def test_priority_cli_basis_and_option_boundaries(self):
        self.priority_fixture()
        args = [sys.executable, "-B", str(ROOT / "tools/library.py"), "prioritize",
                "--root", str(self.root)]
        result = subprocess.run(args + ["--basis"], capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), library.priority_catalog(self.root)[0])
        for flags in (["--basis", "--format", "json"], ["--context"], ["--title", "x"], ["--id", "IDEA-000001"]):
            self.assertNotEqual(subprocess.run(args + flags, capture_output=True).returncode, 0)



    def capture_document(self):
        return {"schema_version": 1,
                "basis": dict(library.priority_catalog(self.root)[0], target_kind="local"),
                "sources": [{"id": "S000001", "kind": "conversation", "description": "Synthetic discussion",
                             "locator": None, "attribution": "joint"}], "items": []}

    def capture_item(self, number, operation, target, payload, disposition="new",
                     candidates=None, review="retain", classification="new_idea"):
        return {"id": f"C{number:06d}", "classification": classification,
                "source_ids": ["S000001"], "match_disposition": disposition,
                "candidate_ids": candidates or [], "target_id": target,
                "summary": "Synthetic proposal", "rationale": "Synthetic explanation",
                "uncertainties": [], "review_state": review, "operation": operation, "payload": payload}

    def capture_write(self, doc):
        path = self.root / "capture/proposal.json"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes((json.dumps(doc, indent=2) + "\n").encode("utf-8"))
        return path

    def capture_result(self, doc=None, expected=0, fmt="json"):
        if doc is not None:
            self.capture_write(doc)
        before = self.navigation_snapshot()
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            self.assertEqual(library.capture(self.root, fmt), expected)
        self.assertEqual(self.navigation_snapshot(), before)
        return json.loads(stream.getvalue()) if fmt == "json" else stream.getvalue()

    def test_capture_optional_empty_and_raw_digest(self):
        absent = self.capture_result()
        self.assertEqual(absent["freshness"], "no_proposal")
        self.assertIsNone(absent["proposal_digest"])
        doc = self.capture_document()
        current = self.capture_result(doc)
        self.assertEqual(current["freshness"], "current")
        self.assertEqual(current["items"], [])
        path = self.root / "capture/proposal.json"
        self.assertEqual(current["proposal_digest"], library.hashlib.sha256(path.read_bytes()).hexdigest())
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        second = self.capture_result()
        self.assertNotEqual(second["proposal_digest"], current["proposal_digest"])
        self.assertEqual(second["current_basis"], current["current_basis"])
        self.assertEqual(self.capture_result(), second)

    def test_capture_new_records_retained_references_and_dossier(self):
        idea, feat = example("idea"), example("feature")
        feat["idea_ids"] = [idea["id"]]
        doc = self.capture_document()
        doc["items"] = [
            self.capture_item(3, "create_context", idea["id"], {"body": "Synthetic rationale."}),
            self.capture_item(2, "create_feature", feat["id"], {"record": feat}, classification="feature_proposal"),
            self.capture_item(1, "create_idea", idea["id"], {"record": idea}),
        ]
        result = self.capture_result(doc)
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual([x["item"]["id"] for x in result["items"]], ["C000001", "C000002", "C000003"])
        self.assertEqual(result["items"][0]["proposed_change"]["after"], idea)
        self.assertEqual(result["items"][1]["proposed_change"]["after"], feat)
        change = result["items"][2]["proposed_change"]
        self.assertEqual(change["path"], "context/ideas/IDEA-000001.md")
        self.assertEqual(change["addition"], "# IDEA-000001 — Context\n\n[Canonical record](../../ideas/records/IDEA-000001.json)\n\nSynthetic rationale.\n")
        self.assertFalse((self.root / "context").exists())
        for review in ("pending", "reject", "defer"):
            doc["items"][2]["review_state"] = review
            blocked = self.capture_result(doc, expected=1)
            self.assertEqual({d["item_id"] for d in blocked["diagnostics"]}, {"C000002", "C000003"})
        doc["items"][0]["review_state"] = doc["items"][1]["review_state"] = "defer"
        self.assertEqual(self.capture_result(doc)["diagnostics"], [])

    def test_capture_refinement_additive_links_and_raw_append(self):
        row = example("idea")
        row.update(lifecycle_status="adopted", decision={"decided_by": "owner",
                   "decided_at": "2026-01-01T00:00:00Z", "reason": "Synthetic historic decision."})
        self.write("ideas", row)
        other = example("idea")
        other["id"] = "IDEA-000002"
        self.write("ideas", other)
        path = self.root / "context/ideas" / (row["id"] + ".md")
        path.parent.mkdir(parents=True)
        raw = ("# IDEA-000001 — Context\r\n\r\n[Canonical record](../../ideas/records/IDEA-000001.json)"
               "\r\n\r\nOld context.\r\n").encode("utf-8")
        path.write_bytes(raw)
        doc = self.capture_document()
        common = {"disposition": "refinement", "candidates": [row["id"]], "classification": "idea_refinement"}
        doc["items"] = [
            self.capture_item(1, "refine_record", row["id"], {"fields": {"summary": "A refined description for review."}}, **common),
            self.capture_item(2, "add_relationships", row["id"], {"idea_ids": [other["id"]]}, **common),
            self.capture_item(3, "append_context", row["id"], {"body": "New context."}, **common),
        ]
        result = self.capture_result(doc)
        self.assertEqual(result["items"][0]["proposed_change"]["before"], {"summary": row["summary"]})
        self.assertEqual(result["items"][1]["proposed_change"]["after"], {"related_ideas": [other["id"]]})
        change = result["items"][2]["proposed_change"]
        self.assertEqual(change["original_digest"], library.hashlib.sha256(raw).hexdigest())
        self.assertEqual(change["projected_digest"], library.hashlib.sha256(raw + b"\n\nNew context.\n").hexdigest())
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(json.loads((self.root / "ideas/records/IDEA-000001.json").read_text(encoding="utf-8")), row)
        doc["items"][2]["operation"] = "create_context"
        self.assertIn("existence mismatch", str(self.capture_result(doc, expected=1)["diagnostics"]))

    def test_capture_conflicts_unresolved_claims_and_all_classifications(self):
        row = example("idea")
        self.write("ideas", row)
        doc = self.capture_document()
        for n, classification in enumerate(sorted(library.CAPTURE_CLASSES), 1):
            item = self.capture_item(n, "no_change", None, {}, disposition="unresolved",
                                     classification=classification, review="pending")
            item["uncertainties"] = ["Insufficient evidence."]
            doc["items"].append(item)
        doc["items"].append(self.capture_item(20, "no_change", row["id"], {},
                             disposition="conflict", candidates=[row["id"]], classification="decision"))
        result = self.capture_result(doc)
        self.assertEqual(len(result["items"]), 14)
        self.assertTrue(all("contextual reconciliation required" in x["review_blockers"] for x in result["items"]))
        self.assertTrue(any("claim is not verified evidence" in x["review_blockers"] for x in result["items"]))
        self.assertIn("no permission", result["authority"])
        markdown = self.capture_result(fmt="markdown")
        self.assertIn("Freshness: current", markdown)
        self.assertIn(result["proposal_digest"], markdown)
        self.assertIn("C000020", markdown)

    def test_capture_stale_removed_targets_and_index_exclusion(self):
        row = example("idea")
        self.write("ideas", row)
        doc = self.capture_document()
        doc["items"] = [self.capture_item(1, "no_change", row["id"], {}, disposition="same",
                                          candidates=[row["id"]])]
        first = self.capture_result(doc)
        (self.root / "ideas/INDEX.md").write_text("stale derived view", encoding="utf-8")
        self.assertEqual(first, self.capture_result())
        (self.root / "ideas/records/IDEA-000001.json").unlink()
        stale = self.capture_result(expected=1)
        self.assertEqual(stale["freshness"], "stale")
        self.assertIsNone(stale["items"][0]["proposed_change"])
        self.assertIn("no current-record preflight", str(stale["diagnostics"]))
        self.assertEqual(stale["proposal_basis"], doc["basis"])

    def test_capture_cli_flags_and_git_binding(self):
        doc = self.capture_document()
        doc["basis"].update(target_kind="git", repository="example/project", branch="Provenistem", source_sha="a" * 40)
        self.capture_write(doc)
        args = [sys.executable, "-B", str(ROOT / "tools/library.py"), "capture", "--root", str(self.root)]
        result = subprocess.run(args + ["--format", "json"], capture_output=True, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report["proposal_basis"], doc["basis"])
        self.assertIn("independently confirm", report["target_binding"])
        for flags in (["--basis"], ["--context"], ["--title", "x"], ["--id", "IDEA-000001"], ["--expect-empty"], ["--apply"]):
            self.assertEqual(subprocess.run(args + flags, capture_output=True).returncode, 2)
        self.assertIn(b"Conversation capture", subprocess.run(args, capture_output=True, check=True).stdout)



    def test_capture_projected_links_preserve_canonical_capacity(self):
        # Both canonical kinds already have 256 links. The proposal adds one,
        # then refines a record that already contains 257 links.
        links = [f"IDEA-{i:06d}" for i in range(2, 259)]
        for ident in links:
            row = example("idea")
            row["id"] = ident
            self.write("ideas", row)
        idea, feature = example("idea"), example("feature")
        idea["related_ideas"] = links[:256]
        feature["idea_ids"] = links[:256]
        for section, row in (("ideas", idea), ("features", feature)):
            self.write(section, row)
        self.assertEqual(library.validate(self.root)[0], [])
        for section, row, key in (("ideas", idea, "related_ideas"),
                                  ("features", feature, "idea_ids")):
            with self.subTest(section=section):
                doc = self.capture_document()
                common = {"disposition": "refinement", "candidates": [row["id"]],
                          "classification": "relationship"}
                doc["items"] = [self.capture_item(1, "add_relationships", row["id"],
                                {"idea_ids": links[256:]}, **common)]
                result = self.capture_result(doc)
                self.assertEqual(result["diagnostics"], [])
                self.assertEqual(result["items"][0]["proposed_change"]["after"][key], links)
                row[key] = links[:]
                self.write(section, row)
                doc = self.capture_document()
                doc["items"] = [self.capture_item(1, "refine_record", row["id"],
                                {"fields": {"summary": "A valid descriptive refinement."}}, **common)]
                self.assertEqual(self.capture_result(doc)["diagnostics"], [])
                self.assertEqual(library.validate(self.root)[0], [])

    def test_capture_nonretained_contextual_findings_remain_advisory(self):
        doc = self.capture_document()
        item = self.capture_item(1, "refine_record", "IDEA-000001",
                                 {"fields": {"summary": "A valid descriptive refinement."}},
                                 disposition="refinement", candidates=["IDEA-000001"],
                                 review="pending", classification="idea_refinement")
        doc["items"] = [item]
        for review in ("pending", "reject", "defer", "retain"):
            item["review_state"] = review
            report = self.capture_result(doc, expected=int(review == "retain"))
            self.assertEqual(report["freshness"], "current")
            self.assertEqual(len(report["diagnostics"]), 1)
            self.assertEqual(report["diagnostics"][0]["blocking"], review == "retain")



    def search_cli(self, *flags, expected=0, fmt="json"):
        args = [sys.executable, "-B", str(ROOT / "tools/library.py"), "search",
                "--root", str(self.root), "--format", fmt, *flags]
        result = subprocess.run(args, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", errors="replace"))
        if expected:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
            return result.stderr.decode("utf-8", errors="replace")
        return json.loads(result.stdout) if fmt == "json" else result.stdout.decode("utf-8")

    def search_fixture(self):
        idea = example("idea")
        idea.update(title="Straße combat", summary="A persistent map with literal .* punctuation.",
                    importance="high", complexity="low", categories=["Navigation", "Combat"],
                    benefits=["faster onboarding"], risks=["network dependency"])
        other = example("idea")
        other.update(id="IDEA-000002", title="Combat", summary="Map alternative and Straße combat.",
                     importance="critical", complexity="very_high", categories=["Combat"],
                     related_ideas=[idea["id"]])
        idea["related_ideas"] = [other["id"]]
        feature = example("feature")
        feature.update(title="Map combat support", idea_ids=[idea["id"]],
                       lifecycle_status="implemented", implementation_status="implemented",
                       acceptance_criteria=["Verify offline mode"])
        feature["evidence"] = [{"kind": "implementation", "claim": "Recorded source assertion",
                                "source_sha": "a" * 40, "source_path": "src/example.py",
                                "receipt": "Not independently verified"}]
        self.write("ideas", idea)
        self.write("ideas", other)
        self.write("features", feature)
        path = self.root / "context/ideas/IDEA-000001.md"
        path.parent.mkdir(parents=True)
        path.write_text("# IDEA-000001 — Context\n\n[Canonical record](../../ideas/records/IDEA-000001.json)\n\n"
                        "Alternative    approach: local-only exploration.\n", encoding="utf-8")
        return idea, other, feature

    def test_search_empty_exact_and_read_only(self):
        self.assertEqual(self.search_cli()["pagination"]["total_matches"], 0)
        self.search_fixture()
        before = self.navigation_snapshot()
        report = self.search_cli("--id", "IDEA-000001")
        self.assertEqual([x["id"] for x in report["results"]], ["IDEA-000001"])
        self.assertTrue(report["results"][0]["exact_id_match"])
        self.assertIn("Exact canonical ID matched.", self.search_cli("--id", "IDEA-000001", fmt="markdown"))
        self.assertFalse(self.search_cli("--term", "combat")["results"][0]["exact_id_match"])
        self.assertEqual(self.search_cli("--id", "IDEA-999999")["results"], [])
        self.assertEqual(self.search_cli("--term", "no-such-match")["results"], [])
        self.assertEqual(self.navigation_snapshot(), before)

    def test_search_terms_phrases_fields_and_tiers(self):
        self.search_fixture()
        result = self.search_cli("--term", "COMBAT")
        self.assertEqual([r["id"] for r in result["results"]],
                         ["IDEA-000002", "FEAT-000001", "IDEA-000001"])
        self.assertEqual(result["results"][0]["text_matches"][0]["tier"], 2)
        result = self.search_cli("--phrase", "STRASSE    combat")
        self.assertEqual([r["id"] for r in result["results"]], ["IDEA-000001", "IDEA-000002"])
        self.assertEqual(result["results"][0]["text_matches"][0]["tier"], 2)
        self.assertEqual(self.search_cli("--term", ".*")["pagination"]["total_matches"], 1)
        self.assertEqual(self.search_cli("--term", "faster")["results"], [])
        self.assertEqual(self.search_cli("--term", "faster", "--field", "benefits")["results"][0]["id"],
                         "IDEA-000001")
        self.assertEqual(self.search_cli("--phrase", "combat a persistent")["results"], [])
        self.assertEqual(self.search_cli("--term", "combat", "--term", "persistent")["pagination"]["total_matches"], 1)
        self.assertEqual(self.search_cli("--term", "combat", "--term", "persistent", "--match", "any")["pagination"]["total_matches"], 3)
        self.assertEqual(self.search_cli("--term", "IDEA-000001", "--field", "id")["results"][0]["text_matches"][0]["tier"], 1)

    def test_search_explicit_dossier_and_evidence_fields(self):
        self.search_fixture()
        self.assertEqual(self.search_cli("--phrase", "local-only exploration")["results"], [])
        result = self.search_cli("--phrase", "alternative approach", "--field", "context",
                                 "--include-context", "--excerpt")
        row = result["results"][0]
        self.assertEqual(row["id"], "IDEA-000001")
        self.assertEqual(row["text_matches"][0]["tier"], 6)
        self.assertIn("alternative approach", row["excerpt"]["text"])
        self.assertTrue(row["excerpt"]["normalized"])
        self.assertEqual(self.search_cli("--term", "IDEA-000001", "--field", "context",
                                         "--include-context")["results"], [])
        checks = (("categories", "Navigation"), ("risks", "network"), ("origin_source", "discussion"),
                  ("acceptance_criteria", "offline"), ("evidence_claims", "assertion"),
                  ("title", "Straße"), ("summary", "punctuation"))
        for field, term in checks:
            with self.subTest(field=field):
                self.assertTrue(self.search_cli("--term", term, "--field", field)["results"])
        self.assertEqual(self.search_cli("--term", "src/example.py", "--field", "evidence_claims")["results"], [])
        self.assertEqual(self.search_cli("--term", "approach", "--include-context")["results"][0]["excerpt"], None)

    def test_search_filter_boolean_and_all_dimensions(self):
        self.search_fixture()
        def ids(*filters):
            flags = [arg for f in filters for arg in ("--filter", f)]
            return {r["id"] for r in self.search_cli(*flags)["results"]}
        self.assertEqual(ids("record_type=idea", "importance=critical", "importance=high",
                             "lifecycle_status=captured", "complexity=low"), {"IDEA-000001"})
        self.assertEqual(ids("record_type=feature", "importance=high"), set())
        checks = {
            "record_type=feature": {"FEAT-000001"},
            "kind=process": {"IDEA-000001", "IDEA-000002"},
            "lifecycle_status=implemented": {"FEAT-000001"},
            "implementation_status=implemented": {"FEAT-000001"},
            "testing_status=untested": {"IDEA-000001", "IDEA-000002", "FEAT-000001"},
            "testing_outcome=missing": {"IDEA-000001", "IDEA-000002", "FEAT-000001"},
            "importance=high": {"IDEA-000001"},
            "complexity=very_high": {"IDEA-000002"},
            "category=Navigation": {"IDEA-000001"},
            "category_presence=not_applicable": {"FEAT-000001"},
            "origin_created_by=human": {"IDEA-000001", "IDEA-000002"},
            "decision_presence=absent": {"IDEA-000001", "IDEA-000002"},
            "evidence_presence=present": {"FEAT-000001"},
            "context_presence=present": {"IDEA-000001"},
            "originating_idea=IDEA-000001": {"FEAT-000001"},
            "associated_feature=FEAT-000001": {"IDEA-000001"},
            "referenced_idea=IDEA-000001": {"IDEA-000002"},
            "referencing_idea=IDEA-000002": {"IDEA-000001"},
            "related_id=IDEA-000001": {"IDEA-000002", "FEAT-000001"},
            "associated_feature_presence=absent": {"IDEA-000002"},
        }
        self.assertEqual(len(checks), 20)
        for clause, expected in checks.items():
            with self.subTest(clause=clause):
                self.assertEqual(ids(clause), expected)
        self.assertEqual(ids("category=navigation"), set())

    def test_search_recorded_state_distinct_from_derived(self):
        idea, _, _ = self.search_fixture()
        idea["importance"] = "unknown"
        idea["lifecycle_status"] = "parked"
        idea["decision"] = {"decided_by": "owner", "decided_at": "2026-01-01T00:00:00Z",
                            "reason": "Keep scope bounded."}
        self.write("ideas", idea)
        result = self.search_cli("--term", "bounded", "--field", "decision_reason")
        row = result["results"][0]
        self.assertEqual(row["importance"], {"state": "unknown", "value": "unknown"})
        self.assertEqual(row["implementation_status"], "not_planned")
        self.assertEqual(row["associated_feature_facts"]["implementation_status"], {"implemented": 1})
        self.assertEqual(row["decision_presence"], "present")
        feat = self.search_cli("--id", "FEAT-000001")["results"][0]
        self.assertEqual(feat["importance"], {"state": "inapplicable", "value": None})
        self.assertEqual(feat["testing_outcome"], {"state": "missing", "value": None})
        self.assertIsNone(feat["associated_feature_facts"])

    def test_search_explicit_sort_and_stable_ties(self):
        idea, other, feature = self.search_fixture()
        def ids(*flags):
            return [r["id"] for r in self.search_cli(*flags)["results"]]
        self.assertEqual(ids("--sort", "importance"), ["IDEA-000002", "IDEA-000001", "FEAT-000001"])
        self.assertEqual(ids("--sort", "complexity", "--direction", "desc"),
                         ["IDEA-000002", "IDEA-000001", "FEAT-000001"])
        self.assertEqual(ids("--sort", "id", "--direction", "desc"),
                         ["IDEA-000002", "IDEA-000001", "FEAT-000001"])
        self.assertEqual(ids("--sort", "title"), ["IDEA-000002", "FEAT-000001", "IDEA-000001"])
        idea["title"] = other["title"] = feature["title"] = "Same title"
        for section, row in (("ideas", idea), ("ideas", other), ("features", feature)):
            self.write(section, row)
        self.assertEqual(ids("--sort", "title", "--direction", "desc"),
                         ["FEAT-000001", "IDEA-000001", "IDEA-000002"])

    def test_search_categories_and_pagination_bindings(self):
        self.search_fixture()
        report = self.search_cli("--categories", "--limit", "1")
        self.assertEqual(report["results"], [{"category": "Combat", "idea_count": 2}])
        self.assertEqual(report["category_summary"], {"total_categories": 2, "matching_records": 3,
                                                       "absent": 0, "inapplicable": 1})
        bindings = ["--expect-basis", report["basis"]["digest"], "--expect-query", report["query_digest"]["digest"]]
        next_page = self.search_cli("--categories", "--limit", "1", "--offset", "1", *bindings)
        self.assertEqual(next_page["results"], [{"category": "Navigation", "idea_count": 1}])
        self.assertIsNone(next_page["pagination"]["next_offset"])
        self.assertEqual(self.search_cli("--categories", "--limit", "1", "--offset", "99",
                                         *bindings)["results"], [])
        filt = self.search_cli("--categories", "--filter", "category=Navigation")
        self.assertEqual(filt["results"], [{"category": "Combat", "idea_count": 1},
                                            {"category": "Navigation", "idea_count": 1}])

    def test_search_digest_determinism_and_continuation(self):
        idea, _, _ = self.search_fixture()
        flags = ["--term", "COMBAT", "--filter", "record_type=idea", "--limit", "1"]
        first = self.search_cli(*flags)
        second = self.search_cli("--filter", "record_type=idea", "--limit", "1", "--term", "combat",
                                 "--term", " COMBAT ")
        self.assertEqual(first, second)
        self.assertEqual(first["basis"], library.priority_catalog(self.root)[0])
        bindings = ["--expect-basis", first["basis"]["digest"],
                    "--expect-query", first["query_digest"]["digest"]]
        page = self.search_cli(*flags, "--offset", "1", *bindings)
        self.assertEqual(first["pagination"]["total_matches"], 2)
        self.assertNotEqual(page["results"][0]["id"], first["results"][0]["id"])
        self.search_cli(*flags, "--offset", "1", expected=2)
        self.search_cli(*flags, "--offset", "1", "--match", "any", *bindings, expected=1)
        (self.root / "ideas/INDEX.md").write_text("stale derived view", encoding="utf-8")
        self.assertEqual(first, self.search_cli(*flags))
        idea["summary"] = "Changed canonical description."
        self.write("ideas", idea)
        self.search_cli(*flags, "--offset", "1", *bindings, expected=1)

    def test_search_markdown_json_parity_and_claimed_sha(self):
        self.search_fixture()
        flags = ["--term", "combat", "--source-sha", "a" * 40, "--excerpt"]
        report = self.search_cli(*flags)
        markdown = self.search_cli(*flags, fmt="markdown")
        block = "\n".join(line[4:] for line in markdown.splitlines() if line.startswith("    "))
        self.assertEqual(json.loads(block), report)
        self.assertIn("[IDEA-000001](ideas/records/IDEA-000001.json)", markdown)
        self.assertIn("[Context dossier](context/ideas/IDEA-000001.md)", markdown)
        self.assertEqual(report["source_sha"], "a" * 40)
        self.assertIn("no evidence authentication", report["authority"])
        self.assertIn("source SHA verification", report["authority"])



    def test_search_dossier_basis_and_excluded_packets(self):
        self.search_fixture()
        first = self.search_cli("--limit", "1")
        for folder, name in (("capture", "proposal.json"), ("prioritization", "assessments.json")):
            path = self.root / folder / name
            path.parent.mkdir()
            path.write_text("Not a search input", encoding="utf-8")
        self.assertEqual(first, self.search_cli("--limit", "1"))
        dossier = self.root / "context/ideas/IDEA-000001.md"
        dossier.write_bytes(dossier.read_bytes() + b"Another valid context line.\n")
        self.assertNotEqual(first["basis"], self.search_cli("--limit", "1")["basis"])
        self.search_cli("--limit", "1", "--offset", "1", "--expect-basis",
                        first["basis"]["digest"], "--expect-query", first["query_digest"]["digest"], expected=1)

    def test_search_preview_limits_do_not_limit_canonical_text(self):
        idea, _, _ = self.search_fixture()
        idea["title"] = "a" * 201 + " needle"
        idea["summary"] = "b" * 241 + " suffix"
        self.write("ideas", idea)
        report = self.search_cli("--term", "needle", "--excerpt")
        row = report["results"][0]
        self.assertEqual(len(row["title"]), 200)
        self.assertTrue(row["title_truncated"])
        self.assertEqual(len(row["summary"]), 240)
        self.assertTrue(row["summary_truncated"])
        self.assertIn("needle", row["excerpt"]["text"])
        self.assertLessEqual(len(row["excerpt"]["text"]), 160)
        self.assertEqual(self.search_cli("--term", "suffix")["pagination"]["total_matches"], 1)



    def compare_fixture(self):
        before = self.root / "before"
        after = self.root / "after"
        for folder in (before, after):
            for kind, singular in (("ideas", "idea"), ("features", "feature")):
                (folder / kind / "records").mkdir(parents=True)
                schema = folder / kind / "schema/v1"
                schema.mkdir(parents=True)
                src = ROOT / kind / "schema/v1" / (singular + ".schema.json")
                (schema / src.name).write_bytes(src.read_bytes())
        return before, after

    def compare_put(self, root, row, **kwargs):
        section = "ideas" if row["id"].startswith("IDEA") else "features"
        (root / section / "records" / (row["id"] + ".json")).write_text(
            json.dumps(row, **kwargs) + "\n", encoding="utf-8")

    def compare_cli(self, before, after, *flags, fmt="json", expected=0):
        result = subprocess.run([sys.executable, str(ROOT / "tools/library.py"), "compare",
                                 "--before-root", str(before), "--after-root", str(after),
                                 "--format", fmt, *flags], capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", errors="replace"))
        if expected:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
            return result.stderr.decode("utf-8", errors="replace")
        return json.loads(result.stdout) if fmt == "json" else result.stdout.decode("utf-8")

    def test_compare_empty_identical_and_read_only(self):
        a, b = self.compare_fixture()
        self.assertEqual(self.compare_cli(a, b)["results"], [])
        idea = example("idea")
        self.compare_put(a, idea)
        self.compare_put(b, idea)
        snapshot = self.navigation_snapshot()
        report = self.compare_cli(a, b)
        self.assertEqual(report["summary"]["combined"]["classifications"]["unchanged"], 1)
        self.assertEqual(report["results"], [])
        self.assertEqual(self.compare_cli(a, a, "--include-unchanged")["results"][0]["classification"], "unchanged")
        self.assertEqual(self.compare_cli(a, b, "--id", idea["id"])["results"][0]["id"], idea["id"])
        self.assertEqual(self.compare_cli(a, b, "--id", "IDEA-999999")["results"], [])
        self.assertEqual(self.navigation_snapshot(), snapshot)

    def test_compare_five_classes_and_reversed_direction(self):
        a, b = self.compare_fixture()
        for i in range(1, 6):
            row = example("idea")
            row["id"] = f"IDEA-{i:06d}"
            if i != 1:
                self.compare_put(a, row, indent=2)
            if i == 2:
                continue
            if i == 3:
                row["summary"] += " Changed"
            self.compare_put(b, row, indent=4 if i == 4 else 2)
        report = self.compare_cli(a, b, "--include-unchanged")
        self.assertEqual(report["summary"]["combined"]["classifications"], dict.fromkeys(library.COMPARE_CLASSES, 1))
        self.assertEqual([r["classification"] for r in report["results"]],
                         ["added", "removed", "modified", "representation_only", "unchanged"])
        self.assertEqual(self.compare_cli(b, a)["results"][0]["classification"], "removed")

    def test_compare_membership_order_and_exact_value_identity(self):
        a, b = self.compare_fixture()
        row = example("idea")
        row["categories"] = ["A", "B"]
        row["benefits"] = ["X", "Y"]
        self.compare_put(a, row)
        row["categories"].reverse()
        self.compare_put(b, row)
        report = self.compare_cli(a, b)
        self.assertEqual(report["results"][0]["classification"], "representation_only")
        self.assertEqual(report["results"][0]["domains"], ["representation"])
        row["benefits"].reverse()
        self.compare_put(b, row)
        self.assertEqual(self.compare_cli(a, b)["results"][0]["classification"], "modified")
        self.assertEqual(library.compare_value_digest(library.Decimal("1.000")), library.compare_value_digest(1))
        self.assertNotEqual(library.compare_value_digest(True), library.compare_value_digest(1))
        self.assertNotEqual(library.compare_value_digest(library.Decimal("1.000000000000000000001")),
                            library.compare_value_digest(1))
        self.assertEqual(library.compare_value_digest(library.Decimal("1E+50000")),
                         library.compare_value_digest(library.Decimal("10E+49999")))

    def test_compare_relationship_reverse_effects_and_progress(self):
        a, b = self.compare_fixture()
        idea = example("idea")
        other = copy.deepcopy(idea)
        other["id"] = "IDEA-000002"
        idea["related_ideas"] = [other["id"]]
        other["related_ideas"] = [idea["id"]]
        for root in (a, b):
            self.compare_put(root, idea)
            self.compare_put(root, other)
        feature = example("feature")
        feature["idea_ids"] = [idea["id"]]
        self.compare_put(b, feature)
        report = self.compare_cli(a, b, "--domain", "relationships")
        self.assertEqual(report["relationships"]["canonical_edges"]["added"], 1)
        self.assertEqual([r["id"] for r in report["results"]], [feature["id"], idea["id"]])
        affected = report["results"][1]
        self.assertEqual(affected["classification"], "unchanged")
        self.assertEqual(affected["relationships"]["associated_features"]["added_count"], 1)
        self.assertEqual(affected["associated_feature_facts"]["after"]["count"], 1)
        self.assertEqual(report["progress"]["feature"]["lifecycle_status"]["transitions"], [])
        self.assertEqual(report["progress"]["feature"]["importance"], {"state": "inapplicable"})

    def test_compare_decision_evidence_occurrences_and_missing_states(self):
        a, b = self.compare_fixture()
        row = example("idea")
        row["evidence"] = [{"relation": "context", "claim": "Synthetic", "repository": "example",
                            "commit": "a"*40, "path": "src/example.py"}]*2
        self.compare_put(a, row)
        row["evidence"] = row["evidence"][:1]
        row["lifecycle_status"] = "parked"
        row["decision"] = {"decided_by": "owner", "decided_at": "2026-01-01T00:00:00Z", "reason": "Later"}
        self.compare_put(b, row)
        result = self.compare_cli(a, b, "--details")["results"][0]
        self.assertEqual(result["decision"]["classification"], "added")
        changes = {x["path"]: x for x in result["field_changes"]}
        self.assertEqual(changes["/evidence"]["collection"]["removed_count"], 1)
        self.assertEqual(changes["/evidence"]["collection"]["unchanged_count"], 1)
        self.assertEqual(changes["/decision"]["before"]["state"], "missing")
        self.assertEqual(result["after"]["testing_outcome"]["state"], "missing")
        self.assertEqual(library.compare_occurrences(["x", "y", "x"], ["x", "x", "y"])["sequence"], "reordered")

    def test_compare_dossier_independent_and_bounded_excerpt(self):
        a, b = self.compare_fixture()
        row = example("idea")
        for root, body in ((a, "A"*300), (b, "A"*200+"B"*100)):
            self.compare_put(root, row)
            path = root / "context/ideas" / (row["id"] + ".md")
            path.parent.mkdir(parents=True)
            path.write_text(f"# {row['id']} — Context\n\n[Canonical record](../../ideas/records/{row['id']}.json)\n\n{body}\n", encoding="utf-8")
        result = self.compare_cli(a, b)["results"][0]
        self.assertEqual(result["classification"], "unchanged")
        self.assertEqual(result["dossier"]["classification"], "modified")
        self.assertNotIn("excerpts", result["dossier"])
        result = self.compare_cli(a, b, "--details", "--context-excerpts")["results"][0]
        self.assertEqual(result["dossier"]["excerpts"]["after"]["change_start"], 200)
        self.assertLessEqual(len(result["dossier"]["excerpts"]["after"]["text"]), 160)

    def test_compare_filters_global_totals_and_binding(self):
        a, b = self.compare_fixture()
        for i in range(1, 4):
            row = example("idea")
            row["id"] = f"IDEA-{i:06d}"
            self.compare_put(b, row)
        first = self.compare_cli(a, b, "--limit", "1", "--change", "added")
        self.assertEqual(first, self.compare_cli(a, b, "--change", "added", "--change", "added", "--limit", "1"))
        binding = ["--expect-before-basis", first["before"]["basis"]["digest"],
                   "--expect-after-basis", first["after"]["basis"]["digest"],
                   "--expect-comparison", first["request_digest"]["digest"]]
        page = self.compare_cli(a, b, "--limit", "1", "--change", "added", "--offset", "1", *binding)
        self.assertEqual(first["summary"], page["summary"])
        self.assertEqual(page["results"][0]["id"], "IDEA-000002")
        self.assertEqual(self.compare_cli(a, b, "--limit", "1", "--change", "added", "--offset", "9", *binding)["results"], [])
        self.compare_cli(a, b, "--offset", "1", expected=2)
        self.compare_cli(a, b, "--limit", "2", "--change", "added", "--offset", "1", *binding, expected=1)
        self.compare_put(a, row)
        self.compare_cli(a, b, "--limit", "1", "--change", "added", "--offset", "1", *binding, expected=1)

    def test_compare_markdown_parity_and_side_paths(self):
        a, b = self.compare_fixture()
        row = example("idea")
        row["title"] = "<script>example</script> https://example.invalid"
        self.compare_put(b, row)
        flags = ("--before-sha", "a"*40, "--after-sha", "b"*40)
        report = self.compare_cli(a, b, *flags)
        markdown = self.compare_cli(a, b, *flags, fmt="markdown")
        block = "\n".join(l[4:] for l in markdown.splitlines() if l.startswith("    "))
        self.assertEqual(json.loads(block), report)
        visible = "\n".join(l for l in markdown.splitlines() if not l.startswith("    "))
        self.assertNotIn("<script>", visible)
        self.assertNotIn("https://example.invalid", visible)
        self.assertEqual(report["results"][0]["after"]["side"], "after")
        self.assertEqual(report["before"]["source_sha"], "a"*40)
        self.assertIn("no evidence authentication", report["authority"])


    def test_compare_schema_representation_and_annotation_changes(self):
        a, b = self.compare_fixture()
        path = b / "ideas/schema/v1/idea.schema.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["required"].reverse()
        spec["properties"]["kind"]["enum"].reverse()
        path.write_text(json.dumps(spec, sort_keys=True), encoding="utf-8")
        result = self.compare_cli(a, b)["schema_comparison"]["idea"]
        self.assertEqual(result["classification"], "representation_only")
        self.assertFalse(result["annotations_changed"])
        spec["title"] = "Synthetic annotated schema"
        path.write_text(json.dumps(spec), encoding="utf-8")
        result = self.compare_cli(a, b)["schema_comparison"]["idea"]
        self.assertTrue(result["annotation_only_changed"])
        self.assertFalse(result["validation_structure_changed"])
        spec["properties"]["host_note"] = {"type": "string", "title": "Synthetic note"}
        path.write_text(json.dumps(spec), encoding="utf-8")
        result = self.compare_cli(a, b, "--allow-schema-drift")["schema_comparison"]["idea"]
        self.assertEqual(result["classification"], "compatible_drift")
        self.assertTrue(result["annotations_changed"])

    def test_compare_occurrence_order_with_additions_and_removals(self):
        for a, b, added, removed, sequence in (
                (["a", "b"], ["b", "a", "c"], 1, 0, "mixed"),
                (["c", "a", "b"], ["b", "a"], 0, 1, "mixed"),
                (["a", "b"], ["a", "b", "c"], 1, 0, "additions"),
                (["a", "a", "b"], ["a", "b", "a"], 0, 0, "reordered")):
            result = library.compare_occurrences(a, b, True)
            self.assertEqual((result["added_count"], result["removed_count"], result["sequence"]),
                             (added, removed, sequence))
        bounded = library.compare_occurrences([], list(range(25)), True)
        self.assertEqual(bounded["added_count"], 25)
        self.assertEqual(len(bounded["added"]["entries"]), 20)
        self.assertTrue(bounded["added"]["truncated"])

    def test_compare_dossier_administrative_separators_and_removal(self):
        a, b = self.compare_fixture()
        row = example("idea")
        for root, separator in ((a, "\n"), (b, "\n\n\n")):
            self.compare_put(root, row)
            path = root / "context/ideas" / (row["id"] + ".md")
            path.parent.mkdir(parents=True)
            path.write_text(f"# {row['id']} — Context\n{separator}[Canonical record](../../ideas/records/{row['id']}.json)\n{separator}Stable body.\n", encoding="utf-8")
        dossier = self.compare_cli(a, b, "--details", "--context-excerpts")["results"][0]["dossier"]
        self.assertEqual(dossier["classification"], "modified")
        self.assertFalse(dossier["body_changed"])
        self.assertNotIn("excerpts", dossier)
        (b / "context/ideas" / (row["id"] + ".md")).unlink()
        dossier = self.compare_cli(a, b, "--details", "--context-excerpts")["results"][0]["dossier"]
        self.assertEqual(dossier["classification"], "removed")
        self.assertIsNone(dossier["after"])
        self.assertIsNone(dossier["excerpts"]["after"])

    def test_compare_actual_status_transitions_and_associated_facts(self):
        a, b = self.compare_fixture()
        idea = example("idea")
        feature = example("feature")
        feature["idea_ids"] = [idea["id"]]
        for root in (a, b):
            self.compare_put(root, idea)
        self.compare_put(a, feature)
        feature["lifecycle_status"] = "planned"
        feature["implementation_status"] = "planned"
        self.compare_put(b, feature)
        report = self.compare_cli(a, b, "--domain", "relationships")
        self.assertEqual(report["progress"]["feature"]["lifecycle_status"]["transitions"],
                         [{"before": "proposed", "after": "planned", "count": 1}])
        self.assertEqual(report["relationships"]["canonical_edges"]["added"], 0)
        self.assertEqual(report["results"][0]["id"], idea["id"])
        self.assertEqual(report["results"][0]["classification"], "unchanged")
        self.assertTrue(report["results"][0]["derived_relationship_affected"])


    def test_compare_combined_progress_preserves_applicability(self):
        a, b = self.compare_fixture()
        idea = example("idea")
        feature = example("feature")
        feature["idea_ids"] = [idea["id"]]
        for root in (a, b):
            self.compare_put(root, idea)
            self.compare_put(root, feature)
        idea["importance"] = "high"
        feature["lifecycle_status"] = "planned"
        feature["implementation_status"] = "planned"
        self.compare_put(b, idea)
        self.compare_put(b, feature)
        report = self.compare_cli(a, b)
        combined = report["progress"]["combined"]
        self.assertEqual(sum(combined["lifecycle_status"]["before"].values()), 2)
        self.assertEqual(combined["importance"]["before"]["inapplicable"], 1)
        self.assertEqual(combined["importance"]["after"]["high"], 1)
        self.assertEqual(combined["lifecycle_status"]["transitions"],
                         [{"before": "proposed", "after": "planned", "count": 1}])
        markdown = self.compare_cli(a, b, "--details", fmt="markdown")
        self.assertIn("| lifecycle_status | proposed | planned | 1 |", markdown)

    def test_compare_dossier_text_is_lazy_and_digest_checked(self):
        a, b = self.compare_fixture()
        row = example("idea")
        self.compare_put(a, row)
        path = a / "context/ideas" / (row["id"] + ".md")
        path.parent.mkdir(parents=True)
        path.write_text(f"# {row['id']} — Context\n\n[Canonical record](../../ideas/records/{row['id']}.json)\n\nInitial body.\n", encoding="utf-8")
        snapshot = library.compare_load(a, "before", None)
        dossier = snapshot["dossiers"][row["id"]]
        self.assertNotIn("body", dossier)
        self.assertEqual(library.compare_dossier_text(snapshot, dossier, "before"), "Initial body.\n")
        path.write_bytes(path.read_bytes() + b"Changed.\n")
        with self.assertRaisesRegex(ValueError, "before catalog dossier: dossier changed"):
            library.compare_dossier_text(snapshot, dossier, "before")


    def history_cli(self, roots, *flags):
        args = [sys.executable, str(ROOT / "tools/library.py"), "history"]
        for root in roots:
            descriptor = root if isinstance(root, dict) else {"root": str(root)}
            args += ["--snapshot", json.dumps(descriptor)]
        return subprocess.run(args + list(flags), capture_output=True)

    def test_history_recurrence_presence_and_baseline(self):
        import shutil
        a, b = self.compare_fixture()
        c = a.parent / "history-c"
        d = a.parent / "history-d"
        shutil.copytree(a, c)
        shutil.copytree(a, d)
        row = example("idea")
        for root in (a, d):
            self.compare_put(root, row)
        changed = copy.deepcopy(row)
        changed["summary"] += " Different recorded rationale."
        self.compare_put(b, changed)
        result = self.history_cli([a, b, c, d], "--id", row["id"], "--include-initial", "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual([r["presence"] for r in report["results"]],
                         ["initial_presence", "continued_presence", "disappearance", "reappearance"])
        rec = {r["projection"]: r for r in report["results"][-1]["recurrence"]}
        self.assertEqual(rec["summary"]["last_matching_observation"], 1)
        self.assertTrue(rec["summary"]["separated_by_absence"])
        self.assertEqual(report["summary"]["reappearances"], 1)
        self.assertEqual(report["summary"]["unique_ideas"], 1)
        self.assertEqual([x["present"] for x in report["selection"]["presence"]], [True, True, False, True])

    def test_history_order_gap_filters_and_binding(self):
        a, b = self.compare_fixture()
        row = example("idea")
        self.compare_put(a, row)
        row["summary"] += " Revised history."
        self.compare_put(b, row)
        roots = [{"root": str(a), "source_time": "2026-11-29T12:00:00Z"},
                 {"root": str(b), "source_time": "2026-11-28T12:00:00Z", "gap_before": True},
                 {"root": str(b)}]
        options = ("--id", row["id"], "--limit", "1", "--format", "json")
        run = self.history_cli(roots, *options)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["adjacent_pairs"][0]["coverage"], "declared_gap")
        self.assertEqual(report["pagination"]["total"], 2)
        self.assertEqual(report["summary"]["classifications"]["unchanged"], 1)
        bindings = ("--offset", "1", "--expect-sequence", report["sequence_digest"]["digest"],
                    "--expect-history", report["request_digest"]["digest"])
        next_page = self.history_cli(roots, *options, *bindings)
        self.assertEqual(next_page.returncode, 0, next_page.stderr)
        self.assertEqual(json.loads(next_page.stdout)["results"][0]["classification"], "unchanged")
        roots[1]["label"] = "Changed metadata"
        stale = self.history_cli(roots, *options, *bindings)
        self.assertEqual((stale.returncode, stale.stdout), (1, b""))

    def test_history_decision_recurrence_is_not_authority(self):
        a, b = self.compare_fixture()
        row = example("idea")
        row["lifecycle_status"] = "adopted"
        row["decision"] = {"decided_by": "owner", "decided_at": "2026-11-29T12:00:00Z", "reason": "Synthetic decision A."}
        self.compare_put(a, row)
        row["decision"]["reason"] = "Synthetic decision B."
        self.compare_put(b, row)
        result = self.history_cli([a, b, a, a], "--id", row["id"], "--details", "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertIn("timestamp_difference", report["results"][0]["dimensions"])
        self.assertIn("decision", {r["projection"] for r in report["results"][1]["recurrence"]})
        self.assertEqual(report["results"][2]["recurrence"], [])
        self.assertIn("no independent", report["authority"])

    def test_history_associated_status_swap_and_markdown_parity(self):
        a, b = self.compare_fixture()
        row = example("idea")
        for root in (a, b):
            self.compare_put(root, row)
        for root, statuses in ((a, ("proposed", "planned")), (b, ("planned", "proposed"))):
            for i, state in enumerate(statuses, 1):
                feature = example("feature")
                feature["id"] = f"FEAT-{i:06d}"
                feature["idea_ids"] = [row["id"]]
                feature["lifecycle_status"] = state
                feature["implementation_status"] = "planned" if state == "planned" else "not_planned"
                self.compare_put(root, feature)
        options = ("--details", "--history-dimension", "associated_features")
        raw = self.history_cli([a, b], *options, "--format", "json")
        self.assertEqual(raw.returncode, 0, raw.stderr)
        report = json.loads(raw.stdout)
        transition = report["results"][0]
        self.assertEqual(transition["classification"], "unchanged")
        self.assertEqual(transition["associated_status_changes"]["changed_count"], 2)
        self.assertTrue(transition["derived_relationship_affected"])
        md = self.history_cli([a, b], *options)
        self.assertEqual(md.returncode, 0, md.stderr)
        block = md.stdout.decode("utf-8").split("Complete structured report (inert data):\n\n", 1)[1]
        self.assertEqual(json.loads("\n".join(x[4:] for x in block.splitlines())), report)

    def test_history_both_absent_and_empty_selection(self):
        a, b = self.compare_fixture()
        row = example("idea")
        self.compare_put(b, row)
        result = self.history_cli([a, a, b], "--id", row["id"], "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(len(report["results"]), 1)
        self.assertEqual(report["results"][0]["observation"], 3)
        self.assertEqual(report["selection"]["presence"][1]["state"], "continued_absence")
        missing = self.history_cli([a, b], "--id", "IDEA-999999", "--format", "json")
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertEqual(json.loads(missing.stdout)["results"], [])



    def test_history_initial_absence_is_not_continued_absence(self):
        a, b = self.compare_fixture()
        row = example("idea")
        self.compare_put(b, row)
        result = self.history_cli([a, a, b, a, a, b], "--id", row["id"],
                                  "--include-initial", "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual([x["state"] for x in report["selection"]["presence"]],
                         ["record_absent", "continued_absence", "appearance",
                          "disappearance", "continued_absence", "reappearance"])
        self.assertEqual([r["observation"] for r in report["results"]], [3, 4, 6])
        self.assertEqual(report["summary"]["initial_presence"], 0)
        self.assertEqual(report["summary"]["appearances"], 2)
        self.assertEqual(report["summary"]["reappearances"], 1)
        self.assertEqual(report["summary"]["disappearances"], 1)
        self.assertEqual(report["summary"]["classifications"]["added"], 2)
        self.assertEqual(report["summary"]["classifications"]["removed"], 1)



    def test_history_all_recurrence_projections_and_dossier_disclosure(self):
        a, b = self.compare_fixture()
        row = example("idea")
        row["lifecycle_status"] = "parked"
        row["decision"] = {"decided_by": "owner", "decided_at": "2026-01-01T00:00:00Z", "reason": "Recorded reason A"}
        row["evidence"] = [{"relation": "contradicts", "claim": "Synthetic claim A",
                            "repository": "example", "commit": "a" * 40, "path": "src/a.py"}]
        self.compare_put(a, row)
        changed = copy.deepcopy(row)
        changed["title"] = "Synthetic alternative B"
        changed["summary"] = "Synthetic alternative summary B"
        changed["origin"]["source"] = "Synthetic source B"
        changed["decision"]["reason"] = "Recorded reason B"
        changed["evidence"][0]["claim"] = "Synthetic claim B"
        self.compare_put(b, changed)
        for root, body in ((a, "A" * 300), (b, "A" * 200 + "B" * 100)):
            path = root / "context/ideas" / (row["id"] + ".md")
            path.parent.mkdir(parents=True)
            path.write_text(f"# {row['id']} — Context\n\n[Canonical record](../../ideas/records/{row['id']}.json)\n\n{body}\n", encoding="utf-8")
        run = self.history_cli([a, b, a, a], "--id", row["id"], "--format", "json")
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        first, recur, repeat = report["results"]
        expected = {"semantic_record", "record_representation", "title", "summary", "origin_source",
                    "decision", "decision_reason", "dossier_full", "dossier_body", "evidence"}
        self.assertEqual({r["projection"] for r in recur["recurrence"]}, expected)
        self.assertEqual(report["summary"]["recurring_projections"], 10)
        self.assertEqual(report["summary"]["recurrence_groups"], 1)
        self.assertEqual(repeat["recurrence"], [])
        for item in recur["recurrence"]:
            self.assertEqual((item["observation"], item["first_matching_observation"],
                              item["last_matching_observation"], item["earlier_matches"],
                              item["separated_by_absence"]), (3, 1, 1, 1, False))
        self.assertNotIn("excerpts", first["dossier"])
        self.assertEqual(first["contradiction_references"]["added_count"], 1)
        self.assertEqual(first["contradiction_references"]["removed_count"], 1)
        detail = self.history_cli([a, b, a], "--details", "--context-excerpts", "--format", "json")
        self.assertEqual(detail.returncode, 0, detail.stderr)
        dossier = json.loads(detail.stdout)["results"][0]["dossier"]
        self.assertEqual(dossier["after"]["observation"], 2)
        self.assertEqual(dossier["excerpts"]["after"]["change_start"], 200)
        self.assertLessEqual(len(dossier["excerpts"]["after"]["text"]), 160)

    def test_history_representation_projection_and_exact_typed_values(self):
        a, b = self.compare_fixture()
        row = example("idea")
        row["categories"] = ["A", "B"]
        self.compare_put(a, row)
        row["categories"].reverse()
        self.compare_put(b, row)
        run = self.history_cli([a, b, a], "--format", "json")
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual([r["classification"] for r in report["results"]], ["representation_only"] * 2)
        self.assertEqual({r["projection"] for r in report["results"][1]["recurrence"]}, {"record_representation"})
        self.assertEqual(report["summary"]["classifications"]["representation_only"], 2)
        # Reuse the exact typed value projection without introducing invalid canonical schemas.
        snap = library.compare_load(a, "fixture", None)
        rec = snap["ideas"][row["id"]]
        rec["benefits"] = [library.Decimal("1.000")]
        first = library.history_projections(snap, row["id"])["semantic_record"]
        rec["benefits"] = [1]
        self.assertEqual(library.history_projections(snap, row["id"])["semantic_record"], first)
        rec["benefits"] = [True]
        self.assertNotEqual(library.history_projections(snap, row["id"])["semantic_record"], first)

    def test_history_direct_reverse_and_evidence_occurrence_changes(self):
        a, b = self.compare_fixture()
        row = example("idea")
        other = copy.deepcopy(row)
        other["id"] = "IDEA-000002"
        e = {"relation": "contradicts", "claim": "Synthetic contradiction",
             "repository": "example", "commit": "a" * 40, "path": "src/a.py"}
        f = dict(e, claim="Synthetic second contradiction")
        row["evidence"] = [e, f, e]
        self.compare_put(a, row)
        self.compare_put(a, other)
        row["related_ideas"] = [other["id"]]
        row["evidence"] = [e, e, f]
        self.compare_put(b, row)
        self.compare_put(b, other)
        run = self.history_cli([a, b, a], "--details", "--format", "json")
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        forward, reverse, back, back_reverse = report["results"]
        self.assertEqual(forward["relationships"]["referenced_ideas"]["added_count"], 1)
        self.assertFalse(forward["relationships"]["referenced_ideas"]["derived"])
        self.assertEqual(reverse["classification"], "unchanged")
        self.assertTrue(reverse["relationships"]["referencing_ideas"]["derived"])
        self.assertEqual(reverse["relationships"]["referencing_ideas"]["added_count"], 1)
        self.assertEqual(back_reverse["relationships"]["referencing_ideas"]["removed_count"], 1)
        occ = forward["contradiction_references"]
        self.assertEqual((occ["before_count"], occ["after_count"], occ["unchanged_count"],
                          occ["added_count"], occ["removed_count"], occ["sequence"]),
                         (3, 3, 3, 0, 0, "reordered"))
        self.assertIn("contradiction_reference", forward["dimensions"])
        self.assertIn("evidence", {r["projection"] for r in back["recurrence"]})

    def test_history_combined_filters_accounting_and_freshness(self):
        a, b = self.compare_fixture()
        row = example("idea")
        other = copy.deepcopy(row)
        other["id"] = "IDEA-000002"
        self.compare_put(a, row)
        self.compare_put(a, other)
        row["summary"] += " Revised."
        self.compare_put(b, row)
        self.compare_put(b, other)
        extra = copy.deepcopy(other)
        extra["id"] = "IDEA-000003"
        self.compare_put(b, extra)
        roots = [a, b, a]
        flags = ["--format", "json", "--from-observation", "2", "--to-observation", "2",
                 "--change", "modified", "--change", "added", "--domain", "description",
                 "--history-dimension", "rationale", "--limit", "1"]
        run = self.history_cli(roots, *flags)
        self.assertEqual(run.returncode, 0, run.stderr)
        first = json.loads(run.stdout)
        self.assertEqual(first["pagination"]["total"], 2)
        self.assertEqual(first["results"][0]["id"], "IDEA-000001")
        self.assertEqual(first["summary"]["classifications"],
                         {"added": 1, "removed": 1, "modified": 2, "representation_only": 0, "unchanged": 2})
        binding = ["--expect-sequence", first["sequence_digest"]["digest"],
                   "--expect-history", first["request_digest"]["digest"]]
        for offset, ids in ((1, ["IDEA-000003"]), (9, [])):
            run = self.history_cli(roots, *flags, *binding, "--offset", str(offset))
            self.assertEqual(run.returncode, 0, run.stderr)
            page = json.loads(run.stdout)
            self.assertEqual(page["summary"], first["summary"])
            self.assertEqual([r["id"] for r in page["results"]], ids)
        for seq, options in (([b, a, a], flags), (roots, flags + ["--limit", "2"])):
            run = self.history_cli(seq, *options, *binding, "--offset", "1")
            self.assertEqual((run.returncode, run.stdout), (1, b""))
        row["summary"] += " Further revision."
        self.compare_put(b, row)
        run = self.history_cli(roots, *flags, *binding, "--offset", "1")
        self.assertEqual((run.returncode, run.stdout), (1, b""))

    def test_history_schema_drift_and_inert_bounded_markdown(self):
        a, b = self.compare_fixture()
        spec_path = b / "ideas/schema/v1/idea.schema.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["properties"]["host_note"] = {"type": "string"}
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        row = example("idea")
        self.compare_put(a, row)
        row["summary"] = "<script>bad</script> [link](https://example.invalid) " + "X" * 300
        row["host_note"] = "Synthetic extension"
        self.compare_put(b, row)
        run = self.history_cli([a, b], "--format", "json")
        self.assertEqual((run.returncode, run.stdout), (1, b""))
        options = ["--allow-schema-drift", "--details"]
        run = self.history_cli([a, b], *options, "--format", "json")
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["adjacent_pairs"][0]["schema_comparison"]["idea"]["classification"], "compatible_drift")
        self.assertTrue(report["results"][0]["after_state"]["summary_truncated"])
        self.assertEqual(len(report["results"][0]["after_state"]["summary"]), 240)
        run = self.history_cli([a, b], *options)
        self.assertEqual(run.returncode, 0, run.stderr)
        visible = run.stdout.decode("utf-8").split("Complete structured report (inert data):", 1)[0]
        self.assertNotIn("<script>", visible)
        self.assertNotIn("](https://example.invalid)", visible)
        self.assertIn("(truncated)", visible)
        spec["properties"]["schema_version"]["const"] = 2
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run = self.history_cli([a, b], *options, "--format", "json")
        self.assertEqual((run.returncode, run.stdout), (1, b""))


    def traceability_cli(self, root, *flags, fmt="json", expected=0):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/library.py"), "traceability",
             "--root", str(root), "--format", fmt, *flags], capture_output=True)
        self.assertEqual(result.returncode, expected,
                         result.stderr.decode("utf-8", errors="replace"))
        if expected:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
            return result.stderr.decode("utf-8", errors="replace")
        return json.loads(result.stdout) if fmt == "json" else result.stdout.decode("utf-8")

    def test_traceability_empty_catalog_and_read_only(self):
        _, root = self.compare_fixture()
        before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        report = self.traceability_cli(root)
        self.assertEqual(report["report_schema_version"], 1)
        self.assertEqual(report["summary"]["catalog_counts"], {"ideas": 0, "features": 0})
        self.assertEqual(report["summary"]["matching_features"], 0)
        self.assertEqual(report["features"], [])
        self.assertEqual(report["pagination"]["next_offset"], None)
        self.assertEqual(report["scope"]["release_membership"], "NOT_ASSERTED")
        self.assertEqual({p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}, before)
        markdown = self.traceability_cli(root, fmt="markdown")
        self.assertIn("# Feature traceability matrix (derived)", markdown)
        self.assertIn("No matching features.", markdown)
        block = markdown.split("Complete structured report (inert data):\n\n", 1)[1]
        parsed = json.loads("\n".join(line[4:] for line in block.splitlines()))
        self.assertEqual(parsed, report)

    def test_traceability_direct_multi_idea_and_reverse_relationships(self):
        _, root = self.compare_fixture()
        first = example("idea")
        second = copy.deepcopy(first)
        second["id"] = "IDEA-000002"
        third = copy.deepcopy(first)
        third["id"] = "IDEA-000003"
        first["related_ideas"] = [second["id"]]
        self.compare_put(root, first)
        self.compare_put(root, second)
        self.compare_put(root, third)
        feature_one = example("feature")
        feature_one["id"] = "FEAT-000001"
        feature_one["idea_ids"] = [second["id"]]
        feature_two = copy.deepcopy(feature_one)
        feature_two["id"] = "FEAT-000002"
        feature_two["idea_ids"] = [first["id"], second["id"]]
        self.compare_put(root, feature_one)
        self.compare_put(root, feature_two)

        all_features = self.traceability_cli(root)
        self.assertEqual([row["id"] for row in all_features["features"]],
                         ["FEAT-000001", "FEAT-000002"])
        selected_first = self.traceability_cli(root, "--id", first["id"])
        self.assertEqual([row["id"] for row in selected_first["features"]], ["FEAT-000002"])
        selected_second = self.traceability_cli(root, "--id", second["id"])
        self.assertEqual([row["id"] for row in selected_second["features"]],
                         ["FEAT-000001", "FEAT-000002"])
        multi = next(row for row in all_features["features"] if row["id"] == "FEAT-000002")
        self.assertEqual([idea["id"] for idea in multi["originating_ideas"]],
                         [first["id"], second["id"]])
        selected_feature = self.traceability_cli(root, "--id", "FEAT-000001")
        self.assertEqual([row["id"] for row in selected_feature["features"]], ["FEAT-000001"])
        empty_idea = self.traceability_cli(root, "--id", third["id"])
        self.assertEqual(empty_idea["features"], [])
        self.assertEqual(empty_idea["pagination"]["total_matches"], 0)
        self.traceability_cli(root, "--id", "IDEA-999999", expected=1)

    def test_traceability_all_seven_observations_preserve_independent_states(self):
        _, root = self.compare_fixture()
        idea = example("idea")
        self.compare_put(root, idea)

        no_origin = example("feature")
        no_origin["id"] = "FEAT-000001"
        no_origin["idea_ids"] = []
        self.compare_put(root, no_origin)

        planned = example("feature")
        planned["id"] = "FEAT-000002"
        planned["idea_ids"] = [idea["id"]]
        planned["lifecycle_status"] = "planned"
        planned["implementation_status"] = "planned"
        planned["testing"]["status"] = "planned"
        self.compare_put(root, planned)

        other_evidence = {
            "kind": "other", "claim": "Recorded contextual evidence.",
            "source_sha": "a" * 40, "source_path": "notes/context.md", "receipt": "receipt-other"
        }
        implemented_without_impl_evidence = example("feature")
        implemented_without_impl_evidence["id"] = "FEAT-000003"
        implemented_without_impl_evidence["idea_ids"] = [idea["id"]]
        implemented_without_impl_evidence["lifecycle_status"] = "implemented"
        implemented_without_impl_evidence["implementation_status"] = "implemented"
        implemented_without_impl_evidence["evidence"] = [other_evidence]
        self.compare_put(root, implemented_without_impl_evidence)

        implementation_evidence = {
            "kind": "implementation", "claim": "Implementation was recorded.",
            "source_sha": "b" * 40, "source_path": "src/example.py", "receipt": "receipt-implementation"
        }
        test_evidence = {
            "kind": "test", "claim": "A failing test result was recorded.",
            "source_sha": "c" * 40, "source_path": "tests/test_example.py", "receipt": "receipt-test"
        }
        tested_nonpass = example("feature")
        tested_nonpass["id"] = "FEAT-000004"
        tested_nonpass["idea_ids"] = [idea["id"]]
        tested_nonpass["lifecycle_status"] = "implemented"
        tested_nonpass["implementation_status"] = "implemented"
        tested_nonpass["testing"] = {"status": "tested", "outcome": "fail", "refs": ["CI run 17"]}
        tested_nonpass["evidence"] = [implementation_evidence, test_evidence]
        self.compare_put(root, tested_nonpass)

        report = self.traceability_cli(root, "--details")
        by_id = {row["id"]: row for row in report["features"]}
        self.assertEqual(set(by_id["FEAT-000001"]["observations"]),
                         {"no_originating_idea", "implementation_not_planned",
                          "no_recorded_evidence", "testing_incomplete"})
        self.assertEqual(set(by_id["FEAT-000002"]["observations"]),
                         {"implementation_incomplete", "no_recorded_evidence", "testing_incomplete"})
        self.assertEqual(set(by_id["FEAT-000003"]["observations"]),
                         {"no_implementation_evidence", "testing_incomplete"})
        self.assertEqual(by_id["FEAT-000004"]["observations"], ["testing_nonpass"])
        self.assertEqual(by_id["FEAT-000004"]["recorded_status"]["implementation"], "implemented")
        self.assertEqual(by_id["FEAT-000004"]["recorded_status"]["testing"]["outcome"],
                         {"state": "known", "value": "fail"})
        self.assertEqual(by_id["FEAT-000004"]["release_membership"], "NOT_ASSERTED")
        self.assertEqual(by_id["FEAT-000004"]["evidence_summary"]["items"],
                         [implementation_evidence, test_evidence])
        self.assertEqual(by_id["FEAT-000004"]["recorded_status"]["testing"]["references"]["items"],
                         ["CI run 17"])
        self.assertEqual(report["summary"]["observation_counts"]["testing_nonpass"], 1)
        self.assertEqual(report["summary"]["observation_counts"]["no_implementation_evidence"], 1)
        self.assertEqual(report["summary"]["observation_counts"]["no_originating_idea"], 1)

    def test_traceability_filters_are_or_within_and_and_across_fields(self):
        _, root = self.compare_fixture()
        idea = example("idea")
        self.compare_put(root, idea)
        for number, lifecycle, implementation, testing in (
                (1, "proposed", "not_planned", "untested"),
                (2, "planned", "planned", "planned"),
                (3, "implemented", "implemented", "untested"),
                (4, "implemented", "implemented", "tested")):
            row = example("feature")
            row["id"] = f"FEAT-{number:06d}"
            row["lifecycle_status"] = lifecycle
            row["implementation_status"] = implementation
            row["idea_ids"] = [] if number == 1 else [idea["id"]]
            row["testing"] = {"status": testing}
            if number == 3:
                row["evidence"] = [{
                    "kind": "other", "claim": "Implementation evidence not asserted.",
                    "source_sha": "d" * 40, "source_path": "notes/other.md", "receipt": "other"
                }]
            if number == 4:
                row["testing"] = {"status": "tested", "outcome": "fail", "refs": ["run 4"]}
                row["evidence"] = [
                    {"kind": "implementation", "claim": "Implemented.",
                     "source_sha": "e" * 40, "source_path": "src/main.py", "receipt": "impl"},
                    {"kind": "test", "claim": "Test failed.",
                     "source_sha": "f" * 40, "source_path": "tests/test_main.py", "receipt": "test"},
                ]
            self.compare_put(root, row)

        combined = self.traceability_cli(
            root, "--filter", "lifecycle_status=planned",
            "--filter", "lifecycle_status=implemented",
            "--filter", "testing_status=untested")
        self.assertEqual([row["id"] for row in combined["features"]], ["FEAT-000003"])
        test_evidence = self.traceability_cli(root, "--filter", "evidence_kind=test")
        self.assertEqual([row["id"] for row in test_evidence["features"]], ["FEAT-000004"])
        no_origin = self.traceability_cli(root, "--filter", "has_originating_idea=false")
        self.assertEqual([row["id"] for row in no_origin["features"]], ["FEAT-000001"])
        nonpass = self.traceability_cli(root, "--filter", "testing_outcome=fail")
        self.assertEqual([row["id"] for row in nonpass["features"]], ["FEAT-000004"])
        gap_union = self.traceability_cli(root, "--gap", "testing_incomplete",
                                          "--gap", "testing_nonpass")
        self.assertEqual([row["id"] for row in gap_union["features"]],
                         ["FEAT-000001", "FEAT-000002", "FEAT-000003", "FEAT-000004"])
        reordered = self.traceability_cli(
            root, "--filter", "lifecycle_status=implemented",
            "--filter", "lifecycle_status=planned")
        duplicated = self.traceability_cli(
            root, "--filter", "lifecycle_status=planned",
            "--filter", "lifecycle_status=implemented",
            "--filter", "lifecycle_status=planned")
        self.assertEqual(reordered["query_digest"], duplicated["query_digest"])

    def test_traceability_details_markdown_json_parity_and_inert_content(self):
        _, root = self.compare_fixture()
        idea = example("idea")
        idea["title"] = "<script>idea</script> [external](https://evil.invalid)"
        self.compare_put(root, idea)
        feature = example("feature")
        feature["idea_ids"] = [idea["id"]]
        feature["title"] = "<script>feature</script> [external](https://evil.invalid) | pipe"
        feature["acceptance_criteria"] = [
            "First criterion: do not execute <script>.",
            "Second criterion: do not follow [this](https://evil.invalid).",
        ]
        evidence = {
            "kind": "other", "claim": "Keep [evidence](https://evil.invalid) inert.",
            "source_sha": "a" * 40, "source_path": "notes/evidence.md", "receipt": "receipt"
        }
        feature["evidence"] = [evidence, dict(evidence)]
        self.compare_put(root, feature)
        report = self.traceability_cli(root, "--details")
        row = report["features"][0]
        self.assertEqual(row["acceptance_criteria"]["items"], feature["acceptance_criteria"])
        self.assertEqual(row["evidence_summary"]["items"], feature["evidence"])
        self.assertEqual(row["evidence_summary"]["total"], 2)
        self.assertEqual(row["evidence_summary"]["by_kind"]["other"], 2)
        self.assertEqual(row["originating_ideas"][0]["id"], idea["id"])
        self.assertEqual(row["release_membership"], "NOT_ASSERTED")
        self.assertNotIn("criterion_fulfillment", row)
        markdown = self.traceability_cli(root, "--details", fmt="markdown")
        visible = markdown.split("Complete structured report (inert data):", 1)[0]
        self.assertNotIn("<script>", visible)
        self.assertNotIn("](https://evil.invalid)", visible)
        block = markdown.split("Complete structured report (inert data):\n\n", 1)[1]
        parsed = json.loads("\n".join(line[4:] for line in block.splitlines()))
        self.assertEqual(parsed, report)

    def test_traceability_pagination_and_both_digest_bindings(self):
        _, root = self.compare_fixture()
        for number in range(1, 4):
            row = example("feature")
            row["id"] = f"FEAT-{number:06d}"
            self.compare_put(root, row)
        first = self.traceability_cli(root, "--limit", "1")
        query_body = json.dumps(first["query"], sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        expected_query = hashlib.sha256(
            (library.TRACEABILITY_REQUEST_ALGORITHM + "\0" + query_body).encode("utf-8")).hexdigest()
        self.assertEqual(first["query_digest"]["digest"], expected_query)
        self.assertEqual(first["pagination"]["total_matches"], 3)
        self.assertTrue(first["pagination"]["has_more"])
        binding = ["--limit", "1", "--offset", "1",
                   "--expect-basis", first["basis"]["digest"],
                   "--expect-query", first["query_digest"]["digest"]]
        second = self.traceability_cli(root, *binding)
        self.assertEqual([row["id"] for row in second["features"]], ["FEAT-000002"])
        self.assertEqual(second["summary"], first["summary"])
        beyond = self.traceability_cli(root, "--limit", "1", "--offset", "9",
                                       "--expect-basis", first["basis"]["digest"],
                                       "--expect-query", first["query_digest"]["digest"])
        self.assertEqual(beyond["features"], [])
        beyond_markdown = self.traceability_cli(
            root, "--limit", "1", "--offset", "9",
            "--expect-basis", first["basis"]["digest"],
            "--expect-query", first["query_digest"]["digest"], fmt="markdown")
        self.assertIn("No features on this page.", beyond_markdown)
        self.traceability_cli(root, "--limit", "1", "--expect-query",
                              "0" * 64, expected=1)
        self.traceability_cli(root, "--limit", "1", "--expect-basis",
                              "0" * 64, expected=1)
        self.traceability_cli(root, "--limit", "2", "--expect-basis",
                              first["basis"]["digest"], "--expect-query",
                              first["query_digest"]["digest"], expected=1)
        changed = example("feature")
        changed["id"] = "FEAT-000004"
        self.compare_put(root, changed)
        self.traceability_cli(root, "--limit", "1", "--offset", "1",
                              "--expect-basis", first["basis"]["digest"],
                              "--expect-query", first["query_digest"]["digest"], expected=1)

    def test_traceability_validates_complete_catalog_and_accepts_top_level_extensions(self):
        _, root = self.compare_fixture()
        feature_schema_path = root / "features/schema/v1/feature.schema.json"
        schema = json.loads(feature_schema_path.read_text(encoding="utf-8"))
        schema["properties"]["host_note"] = {"type": "string"}
        feature_schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = example("feature")
        row["host_note"] = "Host-owned extension"
        self.compare_put(root, row)
        report = self.traceability_cli(root)
        self.assertEqual([item["id"] for item in report["features"]], [row["id"]])
        schema["properties"]["schema_version"]["const"] = 2
        feature_schema_path.write_text(json.dumps(schema), encoding="utf-8")
        self.traceability_cli(root, expected=1)


    def test_traceability_default_includes_every_feature_lifecycle_state(self):
        _, root = self.compare_fixture()
        states = [
            ("proposed", "not_planned"),
            ("planned", "planned"),
            ("in_progress", "in_progress"),
            ("implemented", "implemented"),
            ("verified", "implemented"),
            ("deprecated", "removed"),
            ("retired", "removed"),
        ]
        for number, (lifecycle, implementation) in enumerate(states, 1):
            row = example("feature")
            row["id"] = f"FEAT-{number:06d}"
            row["lifecycle_status"] = lifecycle
            row["implementation_status"] = implementation
            if implementation == "implemented":
                row["evidence"] = [{
                    "kind": "implementation", "claim": "Recorded implementation.",
                    "source_sha": "a" * 40, "source_path": "src/feature.py", "receipt": "implementation"
                }]
            if lifecycle == "verified":
                row["testing"] = {"status": "tested", "outcome": "pass", "refs": ["CI run"]}
                row["evidence"].append({
                    "kind": "test", "claim": "Source-bound passing test.",
                    "source_sha": "b" * 40, "source_path": "tests/test_feature.py", "receipt": "test"
                })
            self.compare_put(root, row)
        report = self.traceability_cli(root)
        self.assertEqual([row["id"] for row in report["features"]],
                         [f"FEAT-{number:06d}" for number in range(1, 8)])
        self.assertEqual({row["recorded_status"]["lifecycle"] for row in report["features"]},
                         {state for state, _ in states})


    def record_page_cli(self, ident, *flags, root=None, expected=0):
        cmd = [sys.executable, "-B", str(ROOT / "tools/library.py"), "record-page",
               "--root", str(root or self.root), "--id", ident, *flags]
        result = subprocess.run(cmd, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", errors="replace"))
        if expected:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
        return result.stdout.decode("utf-8")

    def test_record_page_idea_complete_fields_decision_and_evidence(self):
        import html
        row = example("idea")
        row.update(lifecycle_status="adopted", implementation_status="not_applicable",
                   title="Readable idea title", summary="Complete recorded summary.",
                   importance="unknown", complexity="high",
                   categories=["First category", "Second category"],
                   benefits=["First benefit", "Second benefit"], risks=["Recorded risk"],
                   decision={"decided_by":"owner", "decided_at":"2026-01-01T12:34:56Z",
                             "reason":"Recorded decision reason"},
                   testing={"status":"tested", "outcome":"mixed", "refs":["First reference", "Second reference"]})
        row["origin"] = {"created_by":"joint", "source":"Recorded source attribution"}
        item = {"relation":"contradicts", "claim":"Recorded contrary evidence",
                "repository":"example/repo", "commit":"a"*40, "path":"notes/evidence.md"}
        row["evidence"] = [item, dict(item)]
        self.write("ideas", row)
        page = html.unescape(self.record_page_cli(row["id"]))
        for expected in ("Schema version:** 1", "Kind:** process", "Complete recorded summary.",
                         "Lifecycle:** adopted", "Implementation:** not_applicable",
                         "recorded as inapplicable", "Created by:** joint", "Recorded source attribution",
                         "Importance:** unknown", "Complexity:** high", "Recorded risk",
                         "Decided by:** owner", "2026-01-01T12:34:56Z", "Recorded decision reason",
                         "Status:** tested", "Outcome:** mixed", "Relation:** contradicts",
                         "example/repo", "a"*40, "notes/evidence.md", "not independent verification or authorization"):
            self.assertIn(expected, page)
        for first, second in (("First category","Second category"),("First benefit","Second benefit"),
                              ("First reference","Second reference"),("Occurrence 1","Occurrence 2")):
            self.assertLess(page.index(first), page.index(second))
        self.assertEqual(page.count("Recorded contrary evidence"), 2)
        self.assertNotIn("## Release membership", page)

    def test_record_page_feature_complete_fields_and_multiplicity(self):
        import html
        row = example("feature")
        row.update(lifecycle_status="verified", implementation_status="implemented",
                   acceptance_criteria=["First criterion", "Second criterion", "First criterion"],
                   testing={"status":"tested", "outcome":"pass", "refs":["CI ref", "CI ref"]})
        item = {"kind":"test", "claim":"Recorded test result", "source_sha":"b"*40,
                "source_path":"tests/example.py", "receipt":"https://example.invalid/receipt"}
        row["evidence"] = [item, dict(item)]
        self.write("features", row)
        page = html.unescape(self.record_page_cli(row["id"]))
        for expected in ("Kind:** capability", "Lifecycle:** verified", "Implementation:** implemented",
                         "Outcome:** pass", "Recorded value:** NOT_ASSERTED", "not fulfillment",
                         "Source SHA:** " + "b"*40, "tests/example.py", item["receipt"]):
            self.assertIn(expected, page)
        self.assertIn("1. First criterion\n2. Second criterion\n3. First criterion", page)
        self.assertIn("1. CI ref\n2. CI ref", page)
        self.assertEqual(page.count("Recorded test result"), 2)
        self.assertNotIn("- [x]", page)
        self.assertNotIn("## Recorded decision", page)

    def test_record_page_direct_reverse_dossier_and_relative_paths(self):
        import posixpath
        import re
        a = example("idea")
        a["related_ideas"] = ["IDEA-000003", "IDEA-000002"]
        b = example("idea")
        b["id"] = "IDEA-000002"
        b["related_ideas"] = [a["id"]]
        c = example("idea")
        c["id"] = "IDEA-000003"
        self.write("ideas", a)
        self.write("ideas", b)
        self.write("ideas", c)
        feature = example("feature")
        feature["idea_ids"] = [a["id"], c["id"]]
        self.write("features", feature)
        dossier = self.root / "context/ideas/IDEA-000001.md"
        dossier.parent.mkdir(parents=True)
        dossier.write_text("# IDEA-000001 — Context\n\n[Canonical record](../../ideas/records/IDEA-000001.json)\n\nPRIVATE BODY NOT PROJECTED.\n", encoding="utf-8")
        page = self.record_page_cli(a["id"])
        declared = page.split("## Directly referenced ideas", 1)[1].split("##", 1)[0]
        self.assertLess(declared.index("IDEA-000003"), declared.index("IDEA-000002"))
        reverse = page.split("## Directly referencing ideas", 1)[1].split("##", 1)[0]
        self.assertIn("IDEA-000002", reverse)
        self.assertNotIn("IDEA-000003", reverse)
        self.assertIn("[FEAT-000001](../../features/records/FEAT-000001.json)", page)
        self.assertIn("[Contextual dossier](../../context/ideas/IDEA-000001.md)", page)
        self.assertNotIn("PRIVATE BODY", page)
        fp = self.record_page_cli(feature["id"])
        self.assertIn("[IDEA-000001](../../ideas/records/IDEA-000001.json)", fp)
        self.assertIn("No contextual dossier recorded.", fp)
        for rendered, directory in ((page,"ideas/pages"), (fp,"features/pages")):
            for dest in re.findall(r"\]\(([^)]+)\)", rendered):
                self.assertTrue((self.root / posixpath.normpath(posixpath.join(directory,dest))).is_file(), dest)

    def test_record_page_fingerprints_determinism_and_freshness(self):
        import shutil
        row = example("idea")
        self.write("ideas", row)
        source = self.root / "ideas/records/IDEA-000001.json"
        raw = source.read_bytes().replace(b"\r\n", b"\n")
        basis = library.compare_load(self.root, "test", None)["basis"]["digest"]
        page = self.record_page_cli(row["id"], "--expect-basis", basis)
        self.assertIn("Catalog fingerprint: " + basis, page)
        self.assertIn("Normalized record SHA-256: " + hashlib.sha256(raw).hexdigest(), page)
        self.assertEqual(page, self.record_page_cli(row["id"]))
        source.write_bytes(raw.replace(b"\n", b"\r\n"))
        self.assertEqual(page, self.record_page_cli(row["id"], "--expect-basis", basis))
        with tempfile.TemporaryDirectory() as other:
            copied = Path(other) / "copy"
            shutil.copytree(self.root, copied)
            self.assertEqual(page, self.record_page_cli(row["id"], root=copied))
        self.assertIn("Not recorded", page)
        self.assertIn("None recorded.", page)
        self.assertIn("No host-specific extension fields omitted.", page)
        feature = example("feature")
        self.write("features", feature)
        self.record_page_cli(row["id"], "--expect-basis", basis, expected=1)

    def test_record_page_compatible_extensions_omitted_and_schema_drift_rejected(self):
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["host_note"] = {"type":"string"}
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = example("idea")
        row["host_note"] = "HOST EXTENSION VALUE NOT SHOWN"
        self.write("ideas", row)
        page = self.record_page_cli(row["id"])
        self.assertIn("1 host-specific extension field(s) omitted", page)
        self.assertNotIn(row["host_note"], page)
        schema["properties"]["schema_version"]["const"] = 2
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        self.record_page_cli(row["id"], expected=1)



    def test_category_navigation_memberships_exact_order_counts_and_direct_features(self):
        a = example("idea")
        a["categories"] = ["navigation", "Navigation", " navigation ", "caf\u00e9", "cafe\u0301", "a|b", " "]
        b = example("idea")
        b.update(id="IDEA-000002", categories=["navigation"], related_ideas=[a["id"]])
        self.write("ideas", b)
        self.write("ideas", a)
        feature = example("feature")
        feature["idea_ids"] = [a["id"], b["id"]]
        self.write("features", feature)
        other = example("feature")
        other.update(id="FEAT-000002", idea_ids=[a["id"]])
        self.write("features", other)
        orphan = example("feature")
        orphan["id"] = "FEAT-000003"
        self.write("features", orphan)
        report = self.search_cli("--categories", "--navigation")
        self.assertEqual(report["mode"], "category_navigation")
        expected = sorted([(x, a["id"]) for x in a["categories"]] + [("navigation", b["id"])])
        self.assertEqual([(x["category"],x["idea_id"]) for x in report["results"]], expected)
        self.assertEqual(report["category_summary"], {
            "unique_categorized_ideas":2,"total_categories":7,"total_memberships":8,
            "absent":0,"inapplicable":3})
        self.assertEqual(report["catalog_counts"], {"ideas":2,"features":3})
        for x in report["results"]:
            self.assertEqual(x["associated_feature_count"], 2 if x["idea_id"] == a["id"] else 1)
            self.assertEqual(x["category_idea_count"], 2 if x["category"] == "navigation" else 1)
            self.assertTrue((self.root / x["path"]).is_file())
        a["categories"].reverse()
        self.write("ideas", a)
        self.assertEqual(self.search_cli("--categories","--navigation")["results"], report["results"])

    def test_category_navigation_empty_and_feature_extension_inapplicable(self):
        empty = self.search_cli("--categories","--navigation")
        self.assertEqual(empty["results"], [])
        self.assertEqual(empty["pagination"]["total_matches"], 0)
        self.assertIn("No matching memberships.", self.search_cli("--categories","--navigation",fmt="markdown"))
        schema_path = self.root / "features/schema/v1/feature.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["categories"] = {"type":"array","items":{"type":"string"}}
        schema_path.write_text(json.dumps(schema),encoding="utf-8")
        row = example("feature")
        row["categories"] = ["never-a-feature-category"]
        self.write("features",row)
        report = self.search_cli("--categories","--navigation")
        self.assertEqual(report["results"],[])
        self.assertEqual(report["category_summary"]["inapplicable"],1)
        self.assertEqual(report["category_summary"]["absent"],0)
        self.assertNotIn("never-a-feature-category",json.dumps(report))

    def test_category_navigation_pagination_fingerprints_and_no_transitive_counts(self):
        for i in range(1,6):
            row = example("idea")
            row.update(id=f"IDEA-{i:06d}", categories=["same","other"] if i == 1 else ["same"])
            if i > 1:
                row["related_ideas"] = ["IDEA-000001"]
            self.write("ideas",row)
        feature = example("feature")
        feature["idea_ids"] = ["IDEA-000001"]
        self.write("features",feature)
        whole = self.search_cli("--categories","--navigation")
        flags = ("--categories","--navigation","--limit","2")
        first = self.search_cli(*flags)
        binding = ("--expect-basis",first["basis"]["digest"],"--expect-query",first["query_digest"]["digest"])
        gathered = list(first["results"])
        page = first
        while page["pagination"]["has_more"]:
            page = self.search_cli(*flags,*binding,"--offset",str(page["pagination"]["next_offset"]))
            self.assertEqual(page["category_summary"], first["category_summary"])
            self.assertEqual(page["query_digest"],first["query_digest"])
            gathered.extend(page["results"])
        self.assertEqual(gathered,whole["results"])
        self.assertEqual(len(gathered),6)
        self.assertEqual([x["associated_feature_count"] for x in gathered],[1,1,0,0,0,0])
        end = self.search_cli(*flags,*binding,"--offset","999")
        self.assertEqual(end["results"],[])
        self.assertFalse(end["pagination"]["has_more"])
        self.search_cli("--categories","--navigation","--limit","3",*binding,expected=1)
        self.search_cli("--categories","--limit","2",*binding,expected=1)
        row = example("idea")
        row.update(id="IDEA-000006",categories=["same"])
        self.write("ideas",row)
        self.search_cli(*flags,*binding,expected=1)

    def test_category_navigation_markdown_json_parity_and_canonical_paths(self):
        import re
        a = example("idea")
        a["categories"] = ["a b", "a  b", "a|b", "x\nheading"]
        a["title"] = "Full title " + "X"*250
        self.write("ideas",a)
        report = self.search_cli("--categories","--navigation")
        page = self.search_cli("--categories","--navigation",fmt="markdown")
        embedded = page.split("Complete structured report (inert data):\n\n",1)[1]
        self.assertEqual(json.loads("\n".join(x[4:] for x in embedded.splitlines())),report)
        self.assertEqual(len(re.findall(r"^## Category:",page,re.M)),4)
        for dest in re.findall(r"\]\(([^)]+)\)",page):
            self.assertTrue((self.root / dest).is_file(),dest)
        self.assertTrue(all(x["title"]==a["title"] for x in report["results"]))

    def test_category_navigation_legacy_search_v018_report_and_digest_contract(self):
        # Frozen representative .18 report shape, derived from the exact baseline
        # search_request/search_report/search_markdown source, not the new mode.
        a = example("idea")
        a.update(title="Browse records",summary="A simple canonical example.",categories=["Navigation","navigation"])
        self.write("ideas",a)
        basis = library.compare_load(self.root,"test",None)["basis"]
        authority = ("Read-only recorded facts; no evidence authentication, source SHA verification, "
                     "fulfillment, approval, implementation or release authority.")
        for flags,mode,sort,filters,results,summary in (
            (("--categories",),"categories","category",{},
             [{"category":"Navigation","idea_count":1},{"category":"navigation","idea_count":1}],
             {"total_categories":2,"matching_records":1,"absent":0,"inapplicable":0}),
            (("--filter","category=navigation"),"records","id",{"category":["navigation"]},
             [{"id":a["id"],"record_type":"idea","kind":a["kind"],
               "path":"ideas/records/IDEA-000001.json","title":a["title"],"title_truncated":False,
               "summary":a["summary"],"summary_truncated":False,"lifecycle_status":a["lifecycle_status"],
               "implementation_status":a["implementation_status"],"testing_status":"untested",
               "testing_outcome":{"state":"missing","value":None},
               "importance":{"state":"unknown","value":"unknown"},
               "complexity":{"state":"unknown","value":"unknown"},
               "origin_created_by":{"state":"known","value":"human"},
               "category_presence":"present","decision_presence":"absent","evidence_presence":"absent",
               "context_presence":"absent","associated_feature_presence":"absent","context_path":None,
               "exact_id_match":False,"text_matches":[],"filter_matches":{"category":["navigation"]},
               "relationship_counts":{"originating_ideas":0,"associated_features":0,
                                      "referenced_ideas":0,"referencing_ideas":0},
               "associated_feature_facts":{"count":0,"lifecycle_status":{},"implementation_status":{},
                                           "testing_status":{},"testing_outcome":{}},"excerpt":None}],None)):
            query = {"id":None,"expressions":[],"match":"all","fields":["summary","title"],
                     "include_context":False,"filters":filters,"sort":sort,"direction":"asc",
                     "mode":mode,"excerpt":False,"limit":100,"source_sha":None}
            algorithm = "provenistem-search-query-sha256-v1"
            digest = hashlib.sha256((algorithm+"\0"+json.dumps(query,sort_keys=True,
                                      separators=(",",":"),ensure_ascii=True)).encode("utf-8")).hexdigest()
            expected = {"schema_version":1,"basis":basis,"query":query,
                        "query_digest":{"algorithm":algorithm,"digest":digest},"mode":mode,"source_sha":None,
                        "catalog_counts":{"ideas":1,"features":0},
                        "pagination":{"total_matches":len(results),"returned":len(results),"offset":0,
                                      "limit":100,"has_more":False,"next_offset":None},
                        "results":results,"category_summary":summary,"diagnostics":[],"authority":authority}
            with self.subTest(mode=mode):
                self.assertEqual(self.search_cli(*flags),expected)
                page = self.search_cli(*flags,fmt="markdown")
                # Independently construct the baseline Markdown framing and visible rows.
                lines = ["# Catalog search (derived)","","> "+authority,
                         "> Links resolve from the catalog root; retain only with authorization.","",
                         f"Matches: {len(results)}; returned: {len(results)}; offset: 0; limit: 100.",
                         "Catalog basis: "+basis["digest"],"Query digest: "+digest,""]
                if mode == "categories":
                    lines += ["| Category | Matching ideas |","| --- | ---: |",
                              "| Navigation | 1 |","| navigation | 1 |"]
                else:
                    lines += ["| ID | Title preview | Lifecycle | Implementation | Testing |",
                              "| --- | --- | --- | --- | --- |",
                              "| [IDEA-000001](ideas/records/IDEA-000001.json) | Browse records | captured | not\\_planned | untested |",
                              "","### IDEA-000001","","Summary: A simple canonical example&#46;",
                              "- category: navigation"]
                lines += ["","Complete structured report (inert data):",""]
                lines += ["    "+x for x in json.dumps(expected,ensure_ascii=True,indent=2,sort_keys=True).splitlines()]
                self.assertEqual(page,"\n".join(lines)+"\n")



    def project_map_cli(self, *flags, root=None, expected=0):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "tools/library.py"),
                                 "project-map", "--root", str(root or self.root), *flags],
                                capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", errors="replace"))
        if expected:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
        return result.stdout

    def project_map_fixture(self):
        a = example("idea")
        a.update(title="Idea <one>", categories=["navigation", "Navigation", "caf\u00e9", "cafe\u0301", " a "],
                 related_ideas=["IDEA-000002"])
        b = example("idea")
        b.update(id="IDEA-000002", categories=["navigation"], related_ideas=[a["id"]])
        c = example("idea")
        c.update(id="IDEA-000003", categories=["isolated"])
        f = example("feature")
        f.update(idea_ids=[b["id"], a["id"]], lifecycle_status="verified",
                 implementation_status="implemented",
                 testing={"status":"tested","outcome":"pass","refs":["Hidden test receipt"]})
        f["evidence"] = [
            {"kind":"implementation","claim":"Synthetic implementation evidence, not verified externally",
             "source_sha":"a"*40,"source_path":"src/example.py","receipt":"Synthetic implementation receipt"},
            {"kind":"test","claim":"Synthetic test evidence, not verified externally",
             "source_sha":"b"*40,"source_path":"tests/example.py","receipt":"Hidden test receipt"}]
        g = example("feature")
        g["id"] = "FEAT-000002"
        for row in (c,b,a):
            self.write("ideas",row)
        for row in (g,f):
            self.write("features",row)
        path = self.root / "context/ideas/IDEA-000001.md"
        path.parent.mkdir(parents=True)
        path.write_text("# IDEA-000001 — Context\n\n[Canonical record](../../ideas/records/IDEA-000001.json)\n\nSECRET DOSSIER BODY\n",
                        encoding="utf-8")
        return a,b,c,f,g

    def test_project_map_complete_inventory_directed_edges_and_isolates(self):
        a,b,c,f,g = self.project_map_fixture()
        report = json.loads(self.project_map_cli("--format","json"))
        self.assertEqual(report["counts"],{"ideas":3,"features":2,"records":5,
            "related_idea_edges":2,"originating_idea_edges":2,"edges":4,
            "connected_records":3,"disconnected_records":2,"categories":6,
            "idea_category_memberships":7})
        self.assertEqual([r["id"] for r in report["records"]],sorted([x["id"] for x in (a,b,c,f,g)]))
        self.assertEqual(report["disconnected_records"],[g["id"],c["id"]])
        self.assertEqual(report["edges"],[
            {"source":f["id"],"type":"originating_idea","target":a["id"]},
            {"source":f["id"],"type":"originating_idea","target":b["id"]},
            {"source":a["id"],"type":"related_idea","target":b["id"]},
            {"source":b["id"],"type":"related_idea","target":a["id"]}])
        records = {r["id"]:r for r in report["records"]}
        self.assertEqual(records[a["id"]]["referenced_ideas"],[b["id"]])
        self.assertEqual(records[a["id"]]["referencing_ideas"],[b["id"]])
        self.assertEqual(records[a["id"]]["associated_features"],[f["id"]])
        self.assertEqual(records[f["id"]]["originating_ideas"],f["idea_ids"])
        self.assertEqual(records[f["id"]]["testing_outcome"],{"state":"known","value":"pass"})
        self.assertEqual(records[f["id"]]["lifecycle_status"],"verified")
        self.assertEqual(records[f["id"]]["implementation_status"],"implemented")
        self.assertEqual(records[g["id"]]["testing_outcome"],{"state":"missing","value":None})
        self.assertEqual(records[f["id"]]["release_membership"],"NOT_ASSERTED")
        self.assertEqual(records[a["id"]]["dossier"],{"available":True,"path":"context/ideas/IDEA-000001.md"})
        self.assertNotIn("SECRET DOSSIER BODY",json.dumps(report))
        self.assertNotIn("Hidden test receipt",json.dumps(report))

    def test_project_map_exact_categories_feature_context_and_extension(self):
        a,b,c,f,g = self.project_map_fixture()
        path = self.root / "features/schema/v1/feature.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema["properties"]["categories"] = {"type":"array","items":{"type":"string"}}
        path.write_text(json.dumps(schema),encoding="utf-8")
        f["categories"] = ["HOST FEATURE CATEGORY"]
        self.write("features",f)
        report = json.loads(self.project_map_cli("--format","json"))
        memberships = {x["label"]:x["idea_ids"] for x in report["categories"]}
        self.assertEqual(list(memberships),sorted(set(a["categories"]+b["categories"]+c["categories"])))
        self.assertEqual(memberships["navigation"],[a["id"],b["id"]])
        self.assertEqual(memberships["Navigation"],[a["id"]])
        self.assertEqual(memberships[" a "],[a["id"]])
        context = {x["label"]:x["features"] for x in report["feature_origin_context"]["groups"]}
        self.assertEqual(context["navigation"],[{"feature_id":f["id"],"idea_ids":[a["id"],b["id"]]}])
        self.assertNotIn("isolated",context)
        self.assertEqual(report["feature_origin_context"]["without_origins"],[g["id"]])
        record = next(x for x in report["records"] if x["id"]==f["id"])
        self.assertEqual(record["category_presence"],"inapplicable")
        self.assertNotIn("categories",record)
        self.assertNotIn("HOST FEATURE CATEGORY",json.dumps(report))

    def test_project_map_empty_idea_only_and_feature_only(self):
        for kind in (None,"idea","feature"):
            if kind:
                row = example(kind)
                self.write(kind+"s",row)
            report = json.loads(self.project_map_cli("--format","json"))
            page = self.project_map_cli().decode("utf-8")
            self.assertEqual(report["counts"]["records"],int(kind is not None))
            self.assertEqual(report["counts"]["connected_records"],0)
            self.assertEqual(report["counts"]["disconnected_records"],int(kind is not None))
            self.assertIn("Offline Project Map",page)
            if kind:
                self.assertIn('id="'+row["id"]+'"',page)
                (self.root / (kind+"s/records") / (row["id"]+".json")).unlink()
            else:
                self.assertIn("No canonical records.",page)

    def test_project_map_html_parity_anchors_semantics_and_responsive_style(self):
        from html.parser import HTMLParser
        self.project_map_fixture()
        report = json.loads(self.project_map_cli("--format","json"))
        page = self.project_map_cli().decode("utf-8")

        class Inspect(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.ids,self.hrefs,self.tags,self.data,self.articles = [],[],[],[],{}
                self.current = None

            def handle_starttag(self,tag,attrs):
                self.tags.append(tag)
                attrs = dict(attrs)
                if "id" in attrs:
                    self.ids.append(attrs["id"])
                if "href" in attrs:
                    self.hrefs.append(attrs["href"])
                if tag == "article":
                    self.current = attrs["id"]
                    self.articles[self.current] = []

            def handle_endtag(self,tag):
                if tag == "article":
                    self.current = None

            def handle_data(self,data):
                self.data.append(data)
                if self.current:
                    self.articles[self.current].append(data)

        parser = Inspect()
        parser.feed(page)
        self.assertEqual(len(parser.ids),len(set(parser.ids)))
        self.assertTrue(all(h.startswith("#") and h[1:] in parser.ids for h in parser.hrefs))
        self.assertEqual(set(parser.articles),{r["id"] for r in report["records"]})
        for tag in ("main","header","nav","section","article","footer","h1","h2","dl"):
            self.assertIn(tag,parser.tags)
        for record in report["records"]:
            data = "\n".join(parser.articles[record["id"]])
            for key in ("id","title","summary","record_type","kind","lifecycle_status",
                        "implementation_status","testing_status","path","record_digest"):
                self.assertIn(record[key],data)
            self.assertIn(record["testing_outcome"]["state"],data)
            if record["dossier"]["available"]:
                self.assertIn(record["dossier"]["path"],data)
            if record["record_type"]=="feature":
                self.assertIn(record["release_membership"],data)
                self.assertIn("Not applicable",data)
            for key in ("referenced_ideas","referencing_ideas","associated_features","originating_ideas"):
                for target in record.get(key,[]):
                    self.assertIn(target,data)
        data = "\n".join(parser.data)
        for value in (report["basis"]["algorithm"],report["basis"]["digest"],report["authority"]):
            self.assertIn(value,data)
        for group in report["categories"]:
            self.assertIn(json.dumps(group["label"],ensure_ascii=True),data)
        for edge in report["edges"]:
            self.assertIn(edge["type"],data)
        for value in ("@media","minmax(0,1fr)","overflow-wrap:anywhere",":focus-visible",
                      'name="viewport"', 'lang="en"', 'href="#overview"'):
            self.assertIn(value,page)
        self.assertNotIn("SECRET DOSSIER BODY",page)
        self.assertNotIn("Hidden test receipt",page)

    def test_project_map_determinism_normalized_source_and_relocation(self):
        import shutil
        a,*_ = self.project_map_fixture()
        path = self.root / "ideas/records/IDEA-000001.json"
        raw = path.read_bytes().replace(b"\r\n",b"\n")
        html = self.project_map_cli()
        encoded = self.project_map_cli("--format","json")
        report = json.loads(encoded)
        digest = report["basis"]["digest"]
        record = next(r for r in report["records"] if r["id"]==a["id"])
        self.assertEqual(record["record_digest"],hashlib.sha256(raw).hexdigest())
        self.assertEqual(digest,library.compare_load(self.root,"test",None)["basis"]["digest"])
        self.assertEqual(html,self.project_map_cli("--expect-basis",digest))
        self.assertEqual(encoded,self.project_map_cli("--format","json","--expect-basis",digest))
        path.write_bytes(raw.replace(b"\n",b"\r\n"))
        self.assertEqual(html,self.project_map_cli())
        self.assertEqual(encoded,self.project_map_cli("--format","json"))
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)/"copy"
            shutil.copytree(self.root,target)
            self.assertEqual(html,self.project_map_cli(root=target))
            self.assertEqual(encoded,self.project_map_cli("--format","json",root=target))
        a["summary"] = "Changed input"
        self.write("ideas",a)
        self.project_map_cli("--expect-basis",digest,expected=1)


    def test_rt012_capture_casefold_creation_collision(self):
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_bytes())
        schema["properties"]["id"]["pattern"] = "^(?:IDEA|idea)-[0-9]{6}$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = example("idea")
        row["id"] = "idea-000001"
        self.write("ideas", row)
        doc = self.capture_document()
        candidate = example("idea")
        doc["items"] = [self.capture_item(1, "create_idea", candidate["id"], {"record": candidate})]
        report = self.capture_result(doc, expected=1)
        self.assertIn("collision", str(report["diagnostics"]).lower())

    def test_rt026_capture_refines_decimal_extension_losslessly(self):
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_bytes())
        schema["properties"]["ext_metrics"] = {}
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = example("idea")
        row["ext_metrics"] = ["DECIMAL_PLACEHOLDER"]
        path = self.root / "ideas/records/IDEA-000001.json"
        raw = json.dumps(row).replace('"DECIMAL_PLACEHOLDER"', "1.234567890123456789012345678901")
        path.write_text(raw, encoding="utf-8")
        doc = self.capture_document()
        doc["items"] = [self.capture_item(
            1, "refine_record", row["id"], {"fields": {"summary": "An exact synthetic refinement."}},
            disposition="refinement", candidates=[row["id"]], classification="idea_refinement")]
        report = self.capture_result(doc)
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual(report["items"][0]["proposed_change"]["after"]["summary"],
                         "An exact synthetic refinement.")
        self.assertEqual(path.read_text(encoding="utf-8"), raw)

    def test_rt029_requested_search_excerpt_visible(self):
        self.search_fixture()
        flags = ("--phrase", "alternative approach", "--field", "context",
                 "--include-context", "--excerpt")
        report = self.search_cli(*flags)
        self.assertIn("alternative approach", report["results"][0]["excerpt"]["text"])
        md = self.search_cli(*flags, fmt="markdown")
        visible = md.split("Complete structured report (inert data):", 1)[0]
        self.assertIn("local", visible.lower())
        self.assertIn("exploration", visible.lower())

    def test_rt029_requested_compare_excerpts_visible(self):
        a, b = self.compare_fixture()
        row = example("idea")
        for root, body in ((a, "Original witnesswordalpha."), (b, "Updated witnesswordbeta.")):
            self.compare_put(root, row)
            path = root / "context/ideas/IDEA-000001.md"
            path.parent.mkdir(parents=True)
            path.write_text("# IDEA-000001 \u2014 Context\n\n"
                            "[Canonical record](../../ideas/records/IDEA-000001.json)\n\n"
                            + body + "\n", encoding="utf-8")
        report = self.compare_cli(a, b, "--details", "--context-excerpts")
        self.assertIn("witnesswordbeta", report["results"][0]["dossier"]["excerpts"]["after"]["text"])
        md = self.compare_cli(a, b, "--details", "--context-excerpts", fmt="markdown")
        visible = md.split("Complete structured report (inert data):", 1)[0]
        self.assertIn("witnesswordalpha", visible)
        self.assertIn("witnesswordbeta", visible)

    def test_rt029_requested_history_excerpts_visible(self):
        a, b = self.compare_fixture()
        row = example("idea")
        for root, body in ((a, "Original witnesswordalpha."), (b, "Updated witnesswordbeta.")):
            self.compare_put(root, row)
            path = root / "context/ideas/IDEA-000001.md"
            path.parent.mkdir(parents=True)
            path.write_text("# IDEA-000001 \u2014 Context\n\n"
                            "[Canonical record](../../ideas/records/IDEA-000001.json)\n\n"
                            + body + "\n", encoding="utf-8")
        run = self.history_cli([a, b], "--details", "--context-excerpts")
        self.assertEqual(run.returncode, 0, run.stderr)
        visible = run.stdout.decode("utf-8").split("Complete structured report (inert data):", 1)[0]
        self.assertIn("witnesswordalpha", visible)
        self.assertIn("witnesswordbeta", visible)

    def test_rt008_relationship_bare_autolinks_and_bidi_inert(self):
        row = example("idea")
        row["title"] = "https://example.invalid www.example.invalid user@example.invalid \u202e\u2066\u0085"
        self.write("ideas", row)
        result = self.relationship_query()
        self.assertEqual(result.returncode, 0, result.stderr)
        visible = result.stdout.decode("utf-8")
        for token in ("https://example.invalid", "www.example.invalid", "user@example.invalid",
                      "\u202e", "\u2066", "\u0085"):
            self.assertNotIn(token, visible)
        self.assertIn("[IDEA-000001](ideas/records/IDEA-000001.json)", visible)



    def test_rt014_contradictory_evidence_does_not_fulfill(self):
        row = example("idea")
        row.update(implementation_status="implemented", evidence=[{
            "relation": "contradicts", "claim": "Synthetic negative observation",
            "repository": "synthetic/repo", "commit": "a" * 40, "path": "src/example.py"}])
        self.assertFalse(library.priority_fulfillment(row["id"], {"source_references": []}, row, {}))
        row["evidence"][0]["relation"] = "supports"
        self.assertTrue(library.priority_fulfillment(row["id"], {"source_references": []}, row, {}))

    def test_rt014_pass_requires_support_but_negative_evidence_preserved(self):
        row = example("idea")
        row.update(testing={"status": "tested", "outcome": "pass", "refs": ["fixture"]},
                   evidence=[{"relation": "contradicts", "claim": "Synthetic negative observation",
                              "repository": "synthetic/repo", "commit": "a" * 40,
                              "path": "src/example.py"}])
        self.write("ideas", row)
        self.assertTrue(library.validate(self.root)[0])
        row["testing"]["outcome"] = "fail"
        self.write("ideas", row)
        self.assertEqual(library.validate(self.root)[0], [])
        row["testing"]["outcome"] = "pass"
        row["evidence"][0]["relation"] = "supports"
        self.write("ideas", row)
        self.assertEqual(library.validate(self.root)[0], [])

    def test_rt031_empty_context_placeholders_excluded_from_basis(self):
        self.navigation_fixture()
        self.assertEqual(library.run(self.root, "build"), 0)
        basis = library.priority_catalog(self.root)[0]
        for section in ("ideas", "features"):
            path = self.root / "context" / section / ".gitkeep"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"")
        before = self.navigation_snapshot()
        self.assertEqual(self.context_query().returncode, 0)
        self.assertEqual(library.priority_catalog(self.root)[0], basis)
        self.assertEqual(self.navigation_snapshot(), before)
        path.write_bytes(b"not an empty placeholder")
        self.assertNotEqual(self.context_query().returncode, 0)
        with self.assertRaises(ValueError):
            library.priority_catalog(self.root)

    def test_rt024_traceability_empty_criteria_not_undisclosed(self):
        _, root = self.compare_fixture()
        row = example("feature")
        self.compare_put(root, row)
        report = self.traceability_cli(root, "--details")
        # Canonical v1 requires nonempty criteria. Test the renderer fallback
        # on a synthetic derived report, and separately retain schema rejection.
        report["features"][0]["acceptance_criteria"]["items"] = []
        visible = library.traceability_markdown(report).split(
            "Complete structured report (inert data):", 1)[0]
        self.assertNotIn("use --details", visible)
        self.assertIn("None recorded", visible)
        row["acceptance_criteria"] = []
        self.compare_put(root, row)
        self.assertIn("too few entries", self.traceability_cli(root, "--details", expected=1))

    def test_rt024_capture_global_diagnostics_visible(self):
        report = {"freshness": "current", "items": [], "sources": [],
                  "diagnostics": [{"section": "ideas", "message": "projected record count exceeds limit"}]}
        visible = "\n".join(line for line in library.capture_markdown(report).splitlines()
                            if not line.startswith("    "))
        self.assertIn("Global findings", visible)
        self.assertIn("projected record count exceeds limit", visible)

    def test_rt024_priority_dependency_summary_includes_external_blocker(self):
        doc = self.priority_fixture()
        doc["assessments"][0]["external_blockers"] = ["synthetic dependency blocker"]
        md = self.priority_result(doc, fmt="markdown")
        self.assertTrue(any("synthetic dependency blocker" in line
                            for line in md.splitlines() if line.startswith("| dependencies |")))

    def test_rt013_ambiguous_catalog_identity_rejected_before_combined_views(self):
        schema_path = self.root / "features/schema/v1/feature.schema.json"
        schema = json.loads(schema_path.read_bytes())
        schema["properties"]["id"]["pattern"] = "^IDEA-[0-9]{6}$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = example("idea")
        self.write("ideas", row)
        self.write("features", {**example("feature"), "id": row["id"]})
        before = self.navigation_snapshot()
        with self.assertRaisesRegex(ValueError, "ambiguous record ID"):
            library.priority_catalog(self.root)
        self.assertEqual(self.navigation_snapshot(), before)


    def test_rt027_canonical_whitespace_is_not_meaningful_text(self):
        for section, kind, field, value in (
            ("ideas", "idea", "title", "   "),
            ("ideas", "idea", "summary", "          "),
            ("features", "feature", "acceptance_criteria", [" "]),
        ):
            with self.subTest(field=field):
                record = example(kind)
                record[field] = value
                self.write(section, record)
                before = self.navigation_snapshot()
                self.assertTrue(library.validate(self.root)[0])
                self.assertEqual(library.run(self.root, "build"), 1)
                self.assertEqual(self.navigation_snapshot(), before)
                (self.root / section / "records" / (record["id"] + ".json")).unlink()

    def test_rt027_exact_category_whitespace_remains_valid(self):
        record = example("idea")
        record["categories"] = [" ", " navigation ", "\t"]
        self.write("ideas", record)
        self.assertEqual(library.validate(self.root)[0], [])
        schema = json.loads((self.root / "ideas/schema/v1/idea.schema.json").read_bytes())
        self.assertEqual(library.capture_record_check(record, schema, "ideas"), [])

    def test_rt027_capture_rejects_blank_canonical_projection(self):
        record = example("idea")
        schema = json.loads((self.root / "ideas/schema/v1/idea.schema.json").read_bytes())
        record["title"] = "   "
        with self.assertRaises(ValueError):
            library.capture_record_check(record, schema, "ideas")

    def test_rt011_case_colliding_core_inventory_rejected(self):
        schema_path = self.root / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_bytes())
        schema["properties"]["id"]["pattern"] = "^[Ii][Dd][Ee][Aa]-[0-9]{6}$"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        record = example("idea")
        self.write("ideas", record)
        lower = self.root / "ideas/records/idea-000001.json"
        if lower.exists():
            self.skipTest("filesystem is case-insensitive")
        self.write("ideas", {**record, "id": "idea-000001"})
        before = self.navigation_snapshot()
        self.assertTrue(library.validate(self.root)[0])
        self.assertEqual(library.run(self.root, "build"), 1)
        self.assertEqual(self.navigation_snapshot(), before)


if __name__ == "__main__":
    unittest.main()
