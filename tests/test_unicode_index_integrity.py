"""Issue #11: malformed Unicode must never damage either derived index."""
import contextlib
import io
import json
import os
import subprocess
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import library


class UnicodeIndexIntegrity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.host = Path(temp.name) / "catalog"
        shutil.copytree(ROOT, self.host, ignore=shutil.ignore_patterns("__pycache__"))
        self.records = {}
        for section, name, ident in (("ideas", "idea", "IDEA-000001"),
                                     ("features", "feature", "FEAT-000001")):
            row = json.loads((ROOT / "templates" / (name + ".example.json")).read_text(encoding="utf-8"))
            row["id"] = ident
            if section == "features":
                row["idea_ids"] = ["IDEA-000001"]
            self.records[section] = row
            self.write_record(section, row)
        self.assertEqual(library.run(self.host, "build"), 0)
        self.before = self.index_bytes()

    def write_record(self, section, row):
        path = self.host / section / "records" / (row["id"] + ".json")
        path.write_text(json.dumps(row, ensure_ascii=True), encoding="utf-8")
        return path

    def index_bytes(self):
        return [(self.host / section / "INDEX.md").read_bytes()
                for section in ("ideas", "features")]

    def assert_rejected_unchanged(self, section, row):
        path = self.write_record(section, row)
        record_before = path.read_bytes()
        for action in ("check", "build"):
            with self.subTest(action=action):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    result = library.run(self.host, action)
                self.assertEqual(result, 1)
                self.assertIn("invalid Unicode", output.getvalue())
                self.assertIn(path.name, output.getvalue())
                output.getvalue().encode("utf-8", errors="strict")
                self.assertEqual(self.index_bytes(), self.before)
                self.assertEqual(path.read_bytes(), record_before)

    def test_unpaired_title_surrogates_preserve_both_indexes(self):
        for section in ("ideas", "features"):
            for code in (0xD800, 0xDFFF):
                with self.subTest(section=section, code=code):
                    row = dict(self.records[section], title="ok" + chr(code))
                    self.assert_rejected_unchanged(section, row)
                    self.write_record(section, self.records[section])

    def test_nested_values_and_keys_are_rejected_safely(self):
        section = "ideas"
        for row in (dict(self.records[section], origin=dict(self.records[section]["origin"], source="x" + chr(0xD800))),
                    dict(self.records[section], **{"bad" + chr(0xDFFF): "value"})):
            self.assert_rejected_unchanged(section, row)
        self.write_record(section, self.records[section])

    def test_valid_unicode_and_supplementary_pairs_round_trip(self):
        title = "Caf\u00e9 \u6c34 \U0001f680"
        for section in ("ideas", "features"):
            self.write_record(section, dict(self.records[section], title=title))
        self.assertEqual(library.run(self.host, "build"), 0)
        for data in self.index_bytes():
            self.assertIn(title.encode("utf-8"), data)
            self.assertNotIn(b"\r\n", data)
        expected = self.index_bytes()
        self.assertEqual(library.run(self.host, "check"), 0)
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(self.index_bytes(), expected)

    def test_both_views_encoded_before_any_index_is_opened(self):
        original = library.index
        def invalid_second(kind, rows):
            return original(kind, rows) if kind == "ideas" else "bad" + chr(0xD800)
        output = io.StringIO()
        with patch.object(library, "index", side_effect=invalid_second):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn("invalid Unicode", output.getvalue())
        self.assertIn("features/INDEX.md", output.getvalue())
        self.assertEqual(self.index_bytes(), self.before)

    def test_combined_exact_decimal_and_unicode_record_loader(self):
        path = self.host / "ideas/records/IDEA-000001.json"
        spec = {"type": "object", "properties": {
            "id": {"type": "string"}, "title": {"type": "string"},
            "values": {"type": "array", "uniqueItems": True}}}
        for title, valid in (('"ok\\ud800"', False),
                             ('"Caf\\u00e9 \\ud83d\\ude80"', True)):
            with self.subTest(valid=valid):
                path.write_text('{"id":"IDEA-000001","title":' + title
                                + ',"values":[1.0000000000000001,1.0]}',
                                encoding="utf-8")
                issues, rows = library.read_records(self.host, "ideas", spec)
                if valid:
                    self.assertEqual(issues, [])
                    values = rows["IDEA-000001"]["values"]
                    self.assertNotEqual(library.json_identity(values[0]),
                                        library.json_identity(values[1]))
                else:
                    self.assertIn("invalid Unicode", " ".join(issues))
                    self.assertEqual(rows, {})
                self.assertEqual(self.index_bytes(), self.before)


    def assert_duplicate_record_rejected(self, section, raw, key):
        row = self.records[section]
        path = self.host / section / "records" / (row["id"] + ".json")
        try:
            for action in ("check", "build"):
                with self.subTest(section=section, action=action, key=key):
                    path.write_text(raw, encoding="utf-8")
                    record_before = path.read_bytes()
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        result = library.run(self.host, action)
                    self.assertEqual(result, 1)
                    self.assertIn("duplicate JSON key", output.getvalue())
                    self.assertIn(str(path), output.getvalue())
                    self.assertIn(key, output.getvalue())
                    output.getvalue().encode("utf-8", errors="strict")
                    self.assertEqual(path.read_bytes(), record_before)
                    self.assertEqual(self.index_bytes(), self.before)
        finally:
            self.write_record(section, row)
            self.assertEqual(library.run(self.host, "build"), 0)

    def test_duplicate_record_keys_in_both_orders(self):
        for section, row in self.records.items():
            raw = json.dumps(row)
            original = '"title": ' + json.dumps(row["title"])
            for members in (
                '"title": "different", ' + original,
                original + ', "title": "different"',
                original + ', ' + original,
                r'"tit\u006ce": "different", ' + original,
            ):
                with self.subTest(section=section, members=members):
                    self.assert_duplicate_record_rejected(
                        section, raw.replace(original, members, 1), "title")

    def test_duplicate_nested_record_keys_in_both_orders(self):
        for section, row in self.records.items():
            raw = json.dumps(row)
            original = '"status": "untested"'
            self.assertIn(original, raw)
            for members in ('"status": "planned", ' + original,
                            original + ', "status": "planned"'):
                with self.subTest(section=section, members=members):
                    self.assert_duplicate_record_rejected(
                        section, raw.replace(original, members, 1), "status")

    def test_duplicate_parser_scope_and_safe_diagnostic(self):
        for raw in ('{"a":1,"a":1}', '{"x":[{"a":1,"a":2}]}',
                    r'{"a":1,"\u0061":2}', r'{"\ud800":1,"\ud800":2}'):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "duplicate JSON key") as caught:
                    library.parse_json(raw)
                str(caught.exception).encode("utf-8", errors="strict")
        self.assertEqual(library.parse_json('{"a":1,"A":2,"x":[{"a":3},{"a":4}]}'),
                         {"a": 1, "A": 2, "x": [{"a": 3}, {"a": 4}]})
        self.assertEqual(library.run(self.host, "check"), 0)
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(self.index_bytes(), self.before)

    def test_duplicate_schema_keys_are_rejected(self):
        path = self.host / "ideas/schema/v1/idea.schema.json"
        raw = path.read_text(encoding="utf-8")
        self.assertIn('"type": "object"', raw)
        path.write_text(raw.replace('"type": "object"',
                                    '"type": "object", "type": "object"', 1),
                        encoding="utf-8")
        issues, ideas, features = library.validate(self.host)
        self.assertIn("duplicate JSON key", " ".join(issues))
        self.assertIn("type", " ".join(issues))
        self.assertEqual((ideas, features), ({}, {}))
        self.assertEqual(self.index_bytes(), self.before)

    def snapshot(self):
        return {p.relative_to(self.host).as_posix(): p.read_bytes()
                for p in self.host.rglob("*") if p.is_file()}

    def test_malformed_index_cli_check_is_read_only(self):
        for section in ("ideas", "features"):
            for raw in (b"\xff", b"\xe2\x82", b"\xed\xa0\x80"):
                with self.subTest(section=section, raw=raw):
                    path = self.host / section / "INDEX.md"
                    path.write_bytes(raw)
                    before = self.snapshot()
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "tools/library.py"), "check",
                         "--root", str(self.host)], capture_output=True, text=True,
                        encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8",
                                                   PYTHONDONTWRITEBYTECODE="1"),
                        timeout=30)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(f"{section}/INDEX.md", result.stdout)
                    self.assertIn("invalid UTF-8", result.stdout)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertEqual(self.snapshot(), before)
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(library.reconcile(self.host, self.records["ideas"]["title"]), 0)
                    self.assertEqual(json.loads(output.getvalue())["stale_indexes"], [section])
                    self.assertEqual(self.snapshot(), before)
                    self.assertEqual(library.run(self.host, "build"), 0)
                    self.assertEqual(self.index_bytes(), self.before)
                    self.assertEqual(library.run(self.host, "check"), 0)
                    repaired = self.snapshot()
                    self.assertEqual(library.run(self.host, "build"), 0)
                    self.assertEqual(self.snapshot(), repaired)
                    self.assertEqual({k:v for k,v in before.items() if not k.endswith("/INDEX.md")},
                                     {k:v for k,v in repaired.items() if not k.endswith("/INDEX.md")})

    def test_index_read_errors_report_both_paths(self):
        original = Path.open
        before = self.snapshot()
        for sections in (("ideas",), ("features",), ("ideas", "features")):
            for error in (PermissionError("injected permission error"),
                          OSError("injected read failure")):
                with self.subTest(sections=sections, error=error):
                    targets = {self.host / s / "INDEX.md" for s in sections}
                    def fail_read(path, *args, **kwargs):
                        if path in targets:
                            raise error
                        return original(path, *args, **kwargs)
                    output = io.StringIO()
                    with patch.object(Path, "open", fail_read):
                        with contextlib.redirect_stdout(output):
                            self.assertEqual(library.run(self.host, "check"), 1)
                    for section in sections:
                        self.assertIn(f"{section}/INDEX.md", output.getvalue())
                    self.assertIn(str(error), output.getvalue())
                    self.assertEqual(self.snapshot(), before)

    def test_missing_stale_and_valid_index_checks(self):
        for section in ("ideas", "features"):
            path = self.host / section / "INDEX.md"
            for state in ("missing", "stale"):
                with self.subTest(section=section, state=state):
                    if state == "missing":
                        path.unlink()
                    else:
                        path.write_bytes(b"stale\n")
                    before = self.snapshot()
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(library.run(self.host, "check"), 1)
                    self.assertIn(f"{section}/INDEX.md", output.getvalue())
                    self.assertIn("stale or missing", output.getvalue())
                    self.assertEqual(self.snapshot(), before)
                    self.assertEqual(library.run(self.host, "build"), 0)
                    self.assertEqual(self.index_bytes(), self.before)
                    self.assertEqual(library.run(self.host, "check"), 0)

    def prepare_changed_indexes(self):
        for section in ("ideas", "features"):
            self.write_record(section, dict(self.records[section],
                                           title="Updated " + section))

    def test_directory_at_either_index_preserves_other(self):
        self.prepare_changed_indexes()
        for section, other in (("ideas", "features"), ("features", "ideas")):
            with self.subTest(section=section):
                path = self.host / section / "INDEX.md"
                original = path.read_bytes()
                other_path = self.host / other / "INDEX.md"
                other_before = other_path.read_bytes()
                path.unlink()
                path.mkdir()
                sentinel = path / "keep.txt"
                sentinel.write_bytes(b"KEEP")
                try:
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(library.run(self.host, "build"), 1)
                    self.assertIn(str(path), output.getvalue())
                    self.assertEqual(other_path.read_bytes(), other_before)
                    self.assertEqual(sentinel.read_bytes(), b"KEEP")
                finally:
                    sentinel.unlink()
                    path.rmdir()
                    path.write_bytes(original)
                    other_path.write_bytes(other_before)

    def test_second_index_replace_failure_rolls_back_first(self):
        self.prepare_changed_indexes()
        target = self.host / "features/INDEX.md"
        original = Path.replace
        def fail_second(source, destination):
            if Path(destination) == target:
                raise PermissionError("injected second replacement failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail_second):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn(str(target), output.getvalue())
        self.assertEqual(self.index_bytes(), self.before)
        for section in ("ideas", "features"):
            self.assertEqual({p.name for p in (self.host / section).iterdir()},
                             {p.name for p in (ROOT / section).iterdir()})
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertNotEqual(self.index_bytes(), self.before)
        self.assertEqual(library.run(self.host, "check"), 0)
        expected = self.index_bytes()
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(self.index_bytes(), expected)

    def test_missing_first_index_is_not_created_on_second_failure(self):
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        first.unlink()
        original = Path.replace
        def fail_second(source, destination):
            if Path(destination) == second:
                raise PermissionError("injected second replacement failure")
            return original(source, destination)
        with patch.object(Path, "replace", fail_second):
            self.assertEqual(library.run(self.host, "build"), 1)
        self.assertFalse(first.exists())
        self.assertEqual(second.read_bytes(), self.before[1])
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(library.run(self.host, "check"), 0)

    def test_second_stage_failure_preserves_both_indexes(self):
        self.prepare_changed_indexes()
        original = Path.write_bytes
        def fail_stage(path, data):
            if path.name == "new" and path.parent.parent == self.host / "features":
                raise OSError("injected staging failure")
            return original(path, data)
        output = io.StringIO()
        with patch.object(Path, "write_bytes", fail_stage):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn(str(self.host / "features/INDEX.md"), output.getvalue())
        self.assertEqual(self.index_bytes(), self.before)
        self.assertFalse(list(self.host.glob("*/.provenistem-index-*")))

    def test_rollback_failure_retains_previous_bytes(self):
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        original = Path.replace
        def fail_replace(source, destination):
            if Path(destination) == second or source.name == "previous":
                raise PermissionError("injected replacement failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail_replace):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn("rollback failed", output.getvalue())
        backups = list(first.parent.glob(".provenistem-index-*/previous"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), self.before[0])
        self.assertIn(str(backups[0]), output.getvalue())
        self.assertEqual(second.read_bytes(), self.before[1])
        backups[0].replace(first)
        shutil.rmtree(backups[0].parent)
        self.assertEqual(self.index_bytes(), self.before)

    def test_q07_observe_windows_alternate_stream_rollback(self):
        """Observational feasibility only; no guarantee or production ADS handling."""
        if sys.platform != "win32":
            self.skipTest("Q07 alternate-stream observation requires Windows")
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        payload = b"synthetic Q07 alternate stream"
        def stream(path):
            return Path(str(path) + ":provenistem_q07")
        try:
            stream(first).write_bytes(payload)
            self.assertEqual(stream(first).read_bytes(), payload)
        except OSError as exc:
            print("Q07_ADS_OBSERVATION unavailable:", type(exc).__name__, flush=True)
            self.skipTest("runner filesystem alternate streams unavailable")
        # The historical backup primitive from exact .22 used copy2.
        # Observe its actual behavior on the same runner and Python version.
        historical = self.host.parent / "historical-index-backup"
        shutil.copy2(first, historical)
        self.assertEqual(historical.read_bytes(), self.before[0])
        def observe(path):
            try:
                return "preserved" if stream(path).read_bytes() == payload else "different"
            except FileNotFoundError:
                return "absent"
            except OSError as exc:
                return "indeterminate-" + type(exc).__name__
        historical_result = observe(historical)
        original = Path.replace
        def fail_second(source, destination):
            if Path(destination) == second:
                raise PermissionError("Q07 synthetic second replacement failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail_second):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn("Q07 synthetic second replacement failure", output.getvalue())
        self.assertEqual(self.index_bytes(), self.before)
        self.assertFalse(list(self.host.glob("*/.provenistem-index-*")))
        current_result = observe(first)
        print("Q07_ADS_OBSERVATION historical_copy2=" + historical_result +
              " current_rollback=" + current_result +
              " primary_bytes=preserved", flush=True)

    def test_q07_original_file_move_restore_fidelity(self):
        """Q07-R01/W02: prove original-file move/restore on disposable indexes."""
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        streams = {"provenistem_q07_a": b"synthetic stream A",
                   "provenistem_q07_b": b"synthetic stream B"}
        def stream(path, name):
            return Path(str(path) + ":" + name)
        if sys.platform == "win32":
            for name, payload in streams.items():
                stream(first, name).write_bytes(payload)
                self.assertEqual(stream(first, name).read_bytes(), payload)
        info = first.stat()
        identity = (info.st_dev, info.st_ino)
        with tempfile.TemporaryDirectory(prefix=".provenistem-index-",
                                         dir=first.parent) as scratch:
            directory = Path(scratch)
            previous, new = directory / "previous", directory / "new"
            new.write_bytes(b"synthetic replacement\n")
            first.replace(previous)
            self.assertFalse(first.exists())
            self.assertEqual(previous.read_bytes(), self.before[0])
            moved = previous.stat()
            self.assertEqual((moved.st_dev, moved.st_ino), identity)
            if sys.platform == "win32":
                for name, payload in streams.items():
                    self.assertEqual(stream(previous, name).read_bytes(), payload)
            new.replace(first)
            self.assertEqual(first.read_bytes(), b"synthetic replacement\n")
            previous.replace(first)
            self.assertFalse(previous.exists())
            self.assertEqual(self.index_bytes(), self.before)
            restored = first.stat()
            self.assertEqual((restored.st_dev, restored.st_ino), identity)
            if sys.platform == "win32":
                for name, payload in streams.items():
                    self.assertEqual(stream(first, name).read_bytes(), payload)
        self.assertEqual(second.read_bytes(), self.before[1])
        print("Q07_MOVE_RESTORE_FEASIBILITY identity=preserved primary=preserved "
              + ("ads=preserved" if sys.platform == "win32" else "ads=not-applicable"),
              flush=True)

        # W03/R01: exercise the production protocol after the feasibility proof.
        self.prepare_changed_indexes()
        second_identity = (second.stat().st_dev, second.stat().st_ino)
        original = Path.replace
        def fail_second(source, destination):
            if Path(destination) == second:
                raise PermissionError("Q07 second replacement failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail_second):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn("Q07 second replacement failure", output.getvalue())
        self.assertEqual(self.index_bytes(), self.before)
        self.assertEqual((first.stat().st_dev, first.stat().st_ino), identity)
        self.assertEqual((second.stat().st_dev, second.stat().st_ino), second_identity)
        if sys.platform == "win32":
            for name, payload in streams.items():
                self.assertEqual(stream(first, name).read_bytes(), payload)
        self.assertFalse(list(self.host.glob("*/.provenistem-index-*")))
        print("Q07_ACTUAL_ROLLBACK identity=preserved primary=preserved "
              + ("ads=preserved" if sys.platform == "win32" else "ads=not-applicable"),
              flush=True)

    def test_q07_original_move_failure_preserves_both_indexes(self):
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        identities = [(p.stat().st_dev, p.stat().st_ino) for p in (first, second)]
        original = Path.replace
        def fail_move(source, destination):
            if source == first and Path(destination).name == "previous":
                raise PermissionError("Q07 original move failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail_move):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn("Q07 original move failure", output.getvalue())
        self.assertEqual(self.index_bytes(), self.before)
        self.assertEqual([(p.stat().st_dev, p.stat().st_ino)
                          for p in (first, second)], identities)
        self.assertFalse(list(self.host.glob("*/.provenistem-index-*")))

    def test_q07_first_publication_failure_restores_moved_original(self):
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        identities = [(p.stat().st_dev, p.stat().st_ino) for p in (first, second)]
        original = Path.replace
        def fail_publish(source, destination):
            if source.name == "new" and Path(destination) == first:
                self.assertFalse(first.exists())
                self.assertTrue((source.parent / "previous").is_file())
                raise PermissionError("Q07 first publication failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail_publish):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn("Q07 first publication failure", output.getvalue())
        self.assertEqual(self.index_bytes(), self.before)
        self.assertEqual([(p.stat().st_dev, p.stat().st_ino)
                          for p in (first, second)], identities)
        self.assertFalse(list(self.host.glob("*/.provenistem-index-*")))

    def test_q07_failed_restore_retains_original_file_before_publication(self):
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        identity = (first.stat().st_dev, first.stat().st_ino)
        payload = b"Q07 recovery stream"
        def stream(path):
            return Path(str(path) + ":provenistem_recovery")
        if sys.platform == "win32":
            stream(first).write_bytes(payload)
        original = Path.replace
        def fail_publish_restore(source, destination):
            if Path(destination) == first and source.name in ("new", "previous"):
                raise PermissionError("Q07 publication or restoration failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail_publish_restore):
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.run(self.host, "build"), 1)
        self.assertFalse(first.exists())
        self.assertIn("rollback failed", output.getvalue())
        backups = list(first.parent.glob(".provenistem-index-*/previous"))
        self.assertEqual(len(backups), 1)
        saved = backups[0]
        self.assertIn(str(saved), output.getvalue())
        self.assertEqual(saved.read_bytes(), self.before[0])
        self.assertEqual((saved.stat().st_dev, saved.stat().st_ino), identity)
        self.assertEqual(second.read_bytes(), self.before[1])
        if sys.platform == "win32":
            self.assertEqual(stream(saved).read_bytes(), payload)
        saved.replace(first)
        shutil.rmtree(saved.parent)
        self.assertEqual(self.index_bytes(), self.before)
        if sys.platform == "win32":
            self.assertEqual(stream(first).read_bytes(), payload)

    def test_q07_missing_index_combinations_preserved_on_failure(self):
        self.prepare_changed_indexes()
        paths = [self.host / section / "INDEX.md" for section in ("ideas", "features")]
        first, second = paths
        original = Path.replace
        def fail_second(source, destination):
            if Path(destination) == second:
                raise PermissionError("Q07 second replacement failure")
            return original(source, destination)
        for absent in ((0,), (1,), (0, 1)):
            with self.subTest(absent=absent):
                for i, path in enumerate(paths):
                    if i in absent:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(self.before[i])
                with patch.object(Path, "replace", fail_second):
                    self.assertEqual(library.run(self.host, "build"), 1)
                for i, path in enumerate(paths):
                    if i in absent:
                        self.assertFalse(path.exists())
                    else:
                        self.assertEqual(path.read_bytes(), self.before[i])
                self.assertFalse(list(self.host.glob("*/.provenistem-index-*")))
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(library.run(self.host, "check"), 0)

    def test_q07_both_preflight_checks_finish_before_staging_or_move(self):
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        encoded = {"ideas": b"new ideas", "features": b"new features"}
        limit = max(len(data) for data in self.before)
        second.write_bytes(b"x" * (limit + 1))
        prior = self.index_bytes()
        with (patch.object(library, "MAX_INDEX_BYTES", limit),
              patch.object(library.tempfile, "mkdtemp",
                           side_effect=AssertionError("staging reached")),
              patch.object(Path, "replace",
                           side_effect=AssertionError("movement reached"))):
            problems = library.replace_indexes(self.host, encoded)
        self.assertIn("oversize index", " ".join(problems))
        self.assertEqual(self.index_bytes(), prior)
        second.write_bytes(self.before[1])
        original = Path.open
        def fail_read(path, *args, **kwargs):
            if path == second:
                raise PermissionError("Q07 second prior read failure")
            return original(path, *args, **kwargs)
        with (patch.object(Path, "open", fail_read),
              patch.object(library.tempfile, "mkdtemp",
                           side_effect=AssertionError("staging reached")),
              patch.object(Path, "replace",
                           side_effect=AssertionError("movement reached"))):
            problems = library.replace_indexes(self.host, encoded)
        self.assertIn("Q07 second prior read failure", " ".join(problems))
        self.assertEqual(self.index_bytes(), self.before)
        self.assertFalse(list(self.host.glob("*/.provenistem-index-*")))


    def q08_interrupt_witness(self, boundary):
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        identity = (first.stat().st_dev, first.stat().st_ino)
        second_identity = (second.stat().st_dev, second.stat().st_ino)
        payload = b"Q08 original alternate stream"
        def stream(path):
            return Path(str(path) + ":provenistem_q08")
        if sys.platform == "win32":
            stream(first).write_bytes(payload)
            self.assertEqual(stream(first).read_bytes(), payload)
        original = Path.replace
        reached = []
        def interrupt(source, destination):
            destination = Path(destination)
            if source == first and destination.name == "previous" and boundary == "after_move":
                original(source, destination)
                reached.append(boundary)
                raise KeyboardInterrupt("Q08 after original move")
            if source.name == "new" and destination == first and boundary == "before_publish":
                self.assertTrue((source.parent / "previous").is_file())
                reached.append(boundary)
                raise KeyboardInterrupt("Q08 before first publication")
            if source.name == "new" and destination == second:
                if boundary == "second_publish":
                    reached.append(boundary)
                    raise KeyboardInterrupt("Q08 before second publication")
                if boundary == "rollback":
                    raise PermissionError("Q08 second publication error")
            if source.name == "previous" and destination == first and boundary == "rollback":
                reached.append(boundary)
                raise KeyboardInterrupt("Q08 during restoration")
            return original(source, destination)
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(Path, "replace", interrupt),
              contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr)):
            with self.assertRaises(KeyboardInterrupt):
                library.run(self.host, "build")
        self.assertEqual(reached, [boundary])
        self.assertEqual(second.read_bytes(), self.before[1])
        self.assertEqual((second.stat().st_dev, second.stat().st_ino), second_identity)
        candidates = [p for p in [first, *first.parent.glob(".provenistem-index-*/previous")]
                      if p.is_file() and (p.stat().st_dev, p.stat().st_ino) == identity]
        print("Q08_INTERRUPT_WITNESS boundary=" + boundary +
              " original=" + ("preserved" if candidates else "lost"), flush=True)
        self.assertEqual(len(candidates), 1, "Q08 original file lost at " + boundary)
        saved = candidates[0]
        self.assertEqual(saved.read_bytes(), self.before[0])
        if sys.platform == "win32":
            self.assertEqual(stream(saved).read_bytes(), payload)
        if saved != first:
            self.assertIn(str(saved), stdout.getvalue() + stderr.getvalue())
            saved.replace(first)
            shutil.rmtree(saved.parent)
        self.assertEqual(self.index_bytes(), self.before)
        self.assertEqual((first.stat().st_dev, first.stat().st_ino), identity)
        if sys.platform == "win32":
            self.assertEqual(stream(first).read_bytes(), payload)

    def test_q08_interrupt_after_move_before_registration(self):
        self.q08_interrupt_witness("after_move")

    def test_q08_interrupt_before_first_publication(self):
        self.q08_interrupt_witness("before_publish")

    def test_q08_interrupt_before_second_publication(self):
        self.q08_interrupt_witness("second_publish")

    def test_q08_interrupt_during_rollback(self):
        self.q08_interrupt_witness("rollback")

    def test_q08_retained_original_survives_later_regeneration(self):
        self.prepare_changed_indexes()
        first = self.host / "ideas/INDEX.md"
        second = self.host / "features/INDEX.md"
        identity = (first.stat().st_dev, first.stat().st_ino)
        original = Path.replace
        def fail(source, destination):
            if Path(destination) == first and source.name in ("new", "previous"):
                raise PermissionError("Q08 " + source.name + " failure")
            return original(source, destination)
        output = io.StringIO()
        with patch.object(Path, "replace", fail), contextlib.redirect_stdout(output):
            self.assertEqual(library.run(self.host, "build"), 1)
        self.assertIn("Q08 new failure", output.getvalue())
        self.assertIn("Q08 previous failure", output.getvalue())
        backups = list(first.parent.glob(".provenistem-index-*/previous"))
        self.assertEqual(len(backups), 1)
        saved = backups[0]
        self.assertIn(str(saved), output.getvalue())
        # Characterize the existing manual-recovery boundary, not an automatic
        # recovery protocol: a subsequent build must not delete retained data.
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(library.run(self.host, "check"), 0)
        self.assertEqual(saved.read_bytes(), self.before[0])
        self.assertEqual((saved.stat().st_dev, saved.stat().st_ino), identity)
        self.assertNotEqual((first.stat().st_dev, first.stat().st_ino), identity)
        saved.replace(first)
        shutil.rmtree(saved.parent)
        self.assertEqual(first.read_bytes(), self.before[0])
        self.assertEqual((first.stat().st_dev, first.stat().st_ino), identity)
        self.assertNotEqual(second.read_bytes(), self.before[1])


if __name__ == "__main__":
    unittest.main()
