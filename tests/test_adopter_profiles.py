"""Synthetic cross-adopter compatibility fixtures; no private records copied."""
import contextlib
import hashlib
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import library
import adopter


# Independent documented Basic inventory; no candidate discovery used for manual copy.
BASIC_PATHS = (
    "DISTRIBUTION-MANIFEST.json",
    "LIBRARY-AGENT-GUIDE.md",
    "LICENSE",
    "MIT-LICENSE.md",
    "PROVENISTEM-LICENSE.md",
    "PROVENISTEM-NOTICE.md",
    "README.md",
    "docs/ADOPTION.md",
    "docs/ISOLATION.md",
    "docs/LIFECYCLE.md",
    "docs/ONE-WAY-BOUNDARY.md",
    "docs/PORTABILITY-AND-MODULE-CONTRACT.json",
    "docs/PORTABILITY-AND-MODULE-CONTRACT.md",
    "docs/PRODUCT-SCOPE-LOCK.md",
    "docs/PROVENANCE.md",
    "features/INDEX.md",
    "features/README.md",
    "features/records/.gitkeep",
    "features/schema/v1/feature.schema.json",
    "ideas/INDEX.md",
    "ideas/README.md",
    "ideas/records/.gitkeep",
    "ideas/schema/v1/idea.schema.json",
    "templates/feature.example.json",
    "templates/idea.example.json",
)

class AdopterProfiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.host = self.root / "host"
        for section, singular in (("ideas", "idea"), ("features", "feature")):
            (self.host / section / "records").mkdir(parents=True)
            dst = self.host / section / "schema/v1"
            dst.mkdir(parents=True)
            original = ROOT / section / "schema/v1" / (singular + ".schema.json")
            (dst / original.name).write_bytes(original.read_bytes())
            (self.host / section / "INDEX.md").write_text(
                library.index(section, {}), encoding="utf-8")

    def example(self, kind):
        return json.loads((ROOT / "templates" / (kind + ".example.json")).read_text(encoding="utf-8"))

    def put(self, section, row):
        path = self.host / section / "records" / (row["id"] + ".json")
        path.write_text(json.dumps(row, indent=2), encoding="utf-8")

    def test_synthetic_host_schema_extension_and_maxlength(self):
        schema_path = self.host / "features/schema/v1/feature.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["limitations"] = {
            "type": "array", "items": {"type": "string", "minLength": 1}
        }
        schema["properties"]["project_milestone"] = {
            "type": "string", "minLength": 1, "maxLength": 80
        }
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        feature = self.example("feature")
        feature["limitations"] = ["No automatically synchronized external service"]
        feature["project_milestone"] = "Synthetic host milestone"
        self.put("features", feature)
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(library.run(self.host, "check"), 0)
        feature["project_milestone"] = "x" * 81
        self.put("features", feature)
        self.assertIn("text too long", " ".join(library.validate(self.host)[0]))

    def test_synthetic_populated_host_not_bound_to_default_counts(self):
        # Representative synthetic records: no actual adopter data or source repository.
        for i in range(1, 21):
            row = self.example("idea")
            row["id"] = f"IDEA-{i:06d}"
            row["title"] = f"Synthetic idea {i}"
            self.put("ideas", row)
        for i in range(1, 28):
            row = self.example("feature")
            row["id"] = f"FEAT-{i:06d}"
            row["title"] = f"Synthetic feature {i}"
            if i <= 12:
                row["implementation_status"] = "implemented"
                row["lifecycle_status"] = "implemented"
                row["evidence"] = [{
                    "kind": "implementation", "claim": "Synthetic code reference only",
                    "source_sha": "a" * 40, "source_path": "src/example.py",
                    "receipt": "Synthetic fixture, not evidence of implementation",
                }]
            elif i <= 14:
                row["implementation_status"] = "in_progress"
                row["lifecycle_status"] = "in_progress"
            if i % 2:
                row["idea_ids"] = [f"IDEA-{((i-1) % 20)+1:06d}"]
            self.put("features", row)
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(library.run(self.host, "check"), 0)
        problems, ideas, features = library.validate(self.host)
        self.assertEqual(problems, [])
        self.assertEqual((len(ideas), len(features)), (20, 27))

    def test_no_clobber_plan_on_existing_host(self):
        self.put("ideas", self.example("idea"))
        self.put("features", self.example("feature"))
        (self.host / "docs").mkdir()
        local = self.host / "docs/ADOPTION.md"
        local.write_text("HOST-OWNED", encoding="utf-8")
        before = local.read_bytes()
        record_before = (self.host / "ideas/records/IDEA-000001.json").read_bytes()
        result = adopter.plan(ROOT, self.host)
        actions = {r["path"]: r["action"] for r in result["entries"]}
        self.assertEqual(actions["docs/ADOPTION.md"], "REVIEW_LOCAL_DIFFERENCE")
        self.assertEqual(actions["ideas/records/.gitkeep"], "ADD")
        self.assertEqual(result["writes"], False)
        self.assertEqual(local.read_bytes(), before)
        self.assertEqual((self.host / "ideas/records/IDEA-000001.json").read_bytes(), record_before)

    def test_planner_includes_all_portable_regression_suites(self):
        expected = {
            "test_library.py",
            "test_one_way_boundary.py",
            "test_hardening.py",
            "test_adopter_profiles.py",
            "test_v002_six_team_repairs.py",
            "test_modularity_contract.py", "test_unicode_index_integrity.py",
        }
        listed = {
            p.name for p in adopter.candidates(ROOT)
            if p.parts[0] == "tests"
        }
        self.assertEqual(listed, expected)
        clean = self.root / "fresh-adopter"
        plan = adopter.plan(ROOT, clean)
        self.assertEqual(plan["status"], "NEW_DESTINATION")
        self.assertFalse(plan["writes"])
        self.assertIn(
            {"path": "tests/test_v002_six_team_repairs.py", "action": "ADD"},
            plan["entries"],
        )
        self.assertFalse(clean.exists())

    def test_documented_basic_copy_has_all_relative_links(self):
        for document in ("README.md", "docs/ADOPTION.md"):
            with self.subTest(document=document):
                text = (ROOT / document).read_text(encoding="utf-8")
                line = next(line for line in text.splitlines()
                            if "Copy " in line and "\x60ideas/\x60" in line)
                # Review documentation must not authorize an actual installation.
                gate = "**Authorization boundary: do not install or upgrade from a review-only source.**"
                self.assertIn(gate, text)
                self.assertLess(text.index(gate), text.index(line))
                authority = text[text.index(gate):text.index(line)]
                self.assertIn("only to a separately owner-authorized exact source revision", authority)
                self.assertIn("matching complete four-file legal bundle (including MIT-LICENSE.md)", authority)
                self.assertIn("follow that revision's own inventory and instructions", authority)
                self.assertIn("do not mix revisions or synthesize missing notices", authority)
                self.assertIn("matching authorized portable package directory", line)
                # Verify the preservation instruction targets the historical MIT
                # bytes, not merely an existing relative link to the primary license.
                label = r"\[(?:MIT license|preserved MIT notice)\]\(([^)]+)\)"
                matches = re.findall(label, line)
                self.assertEqual(len(matches), 1)
                self.assertEqual((ROOT / document).parent.joinpath(matches[0]).resolve(),
                                 (ROOT / "MIT-LICENSE.md").resolve())
                # The first sentence defines the basic copy inventory.
                inventory = re.findall(r"\x60([A-Za-z0-9_./-]+)\x60",
                                       line.split("Copy ", 1)[1].split(". ", 1)[0])
                dest = self.root / ("manual-" + Path(document).stem)
                dest.mkdir()
                expected = {name for name in BASIC_PATHS
                            if any(name == item or (item.endswith("/") and name.startswith(item))
                                   for item in inventory)}
                self.assertEqual(expected, set(BASIC_PATHS))
                self.assertIn("only the manifest-listed paths", line)
                self.assertIn("python -B -m unittest discover -s tests -v", text)
                self.assertNotIn("python -m unittest discover -s tests -v", text)
                self.assertIn("recreate the disposable clean copy", text)
                self.assertIn("`-B` does not remove existing caches", text)
                for name in BASIC_PATHS:
                    target = dest / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ROOT / name, target)
                self.assertEqual({p.relative_to(dest).as_posix() for p in dest.rglob("*")
                                  if p.is_file()}, expected)
                for required in ("README.md", "LICENSE", "MIT-LICENSE.md", "PROVENISTEM-LICENSE.md",
                                 "PROVENISTEM-NOTICE.md", "docs/LIFECYCLE.md",
                                 "docs/ISOLATION.md", "templates/idea.example.json",
                                 "templates/feature.example.json"):
                    self.assertTrue((dest / required).is_file(), required)
                self.assertEqual((dest / "LICENSE").read_bytes(),
                                 (ROOT / "LICENSE").read_bytes())
                for md in dest.rglob("*.md"):
                    for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)",
                                           md.read_text(encoding="utf-8")):
                        if "://" in link or link.startswith("#"):
                            continue
                        target = (md.parent / link.split("#", 1)[0]).resolve()
                        self.assertTrue(target.is_relative_to(dest.resolve()))
                        self.assertTrue(target.is_file(), f"{md.name}: {link}")
                self.assertFalse((dest / "tools").exists())
                self.assertFalse((dest / "tests").exists())

    def test_planned_copy_contains_complete_portable_package(self):
        dest = self.root / "planned-copy"
        plan = adopter.plan(ROOT, dest)
        self.assertEqual(plan["status"], "NEW_DESTINATION")
        self.assertFalse(plan["writes"])
        self.assertFalse(dest.exists())
        expected = {"DISTRIBUTION-MANIFEST.json", "README.md", "LICENSE", "MIT-LICENSE.md", "LIBRARY-AGENT-GUIDE.md",
                    "PROVENISTEM-LICENSE.md", "PROVENISTEM-NOTICE.md"}
        for folder in ("ideas", "features", "templates", "docs", "tools", "tests"):
            expected.update(p.relative_to(ROOT).as_posix() for p in (ROOT / folder).rglob("*")
                            if p.is_file() and "__pycache__" not in p.parts
                            and p.suffix != ".pyc")
        actual = {entry["path"] for entry in plan["entries"]}
        self.assertEqual(actual, expected)
        for entry in plan["entries"]:
            self.assertEqual(entry["action"], "ADD")
            target = dest / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / entry["path"], target)
        self.assertEqual((dest / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
        self.assertEqual(library.run(dest, "check"), 0)
        for md in dest.rglob("*.md"):
            for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)",
                                   md.read_text(encoding="utf-8")):
                if "://" not in link and not link.startswith("#"):
                    self.assertTrue((md.parent / link.split("#", 1)[0]).is_file(),
                                    f"{md.name}: {link}")

    def test_incomplete_source_basic_inventory_is_blocked(self):
        required = ("LICENSE", "MIT-LICENSE.md", "PROVENISTEM-LICENSE.md", "PROVENISTEM-NOTICE.md",
                    "README.md", "LIBRARY-AGENT-GUIDE.md",
                    "ideas/INDEX.md", "ideas/README.md",
                    "ideas/schema/v1/idea.schema.json", "ideas/records/.gitkeep",
                    "features/INDEX.md", "features/README.md",
                    "features/schema/v1/feature.schema.json", "features/records/.gitkeep",
                    "templates/idea.example.json", "templates/feature.example.json",
                    "docs/ADOPTION.md", "docs/ISOLATION.md", "docs/LIFECYCLE.md",
                    "docs/ONE-WAY-BOUNDARY.md", "docs/PROVENANCE.md",
                    "docs/PORTABILITY-AND-MODULE-CONTRACT.md",
                    "docs/PORTABILITY-AND-MODULE-CONTRACT.json", "docs/PRODUCT-SCOPE-LOCK.md")
        source = self.root / "source-basic"
        shutil.copytree(ROOT, source)
        dest = self.root / "destination-basic"
        dest.mkdir()
        sentinel = dest / "owner.txt"
        sentinel.write_bytes(b"HOST")
        for relative in required:
            path = source / relative
            original = path.read_bytes()
            path.unlink()
            for wrong_type in (False, True):
                with self.subTest(relative=relative, wrong_type=wrong_type):
                    if wrong_type:
                        path.mkdir()
                    before = {p.relative_to(source): p.read_bytes()
                              for p in source.rglob("*") if p.is_file()}
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        code = adopter.main([str(dest), "--source", str(source)])
                    result = json.loads(output.getvalue())
                    try:
                        self.assertEqual(code, 2)
                        self.assertEqual(result["status"], "BLOCKED")
                        self.assertFalse(result["writes"])
                        self.assertIn(relative, result["error"])
                        self.assertNotIn("entries", result)
                        self.assertEqual(sentinel.read_bytes(), b"HOST")
                        self.assertEqual(list(dest.iterdir()), [sentinel])
                        self.assertEqual(before, {p.relative_to(source): p.read_bytes()
                                                  for p in source.rglob("*") if p.is_file()})
                    finally:
                        if wrong_type:
                            path.rmdir()
            path.write_bytes(original)

    def test_incomplete_source_optional_inventory_is_blocked(self):
        source = self.root / "source-optional"
        shutil.copytree(ROOT, source)
        dest = self.root / "destination-optional"
        paths = [p for group in ("tools", "tests") for p in (source / group).iterdir()
                 if p.is_file() and p.suffix == ".py"]
        self.assertEqual(len(paths), 10)
        for path in paths:
            relative = path.relative_to(source).as_posix()
            original = path.read_bytes()
            path.unlink()
            for wrong_type in (False, True):
                with self.subTest(relative=relative, wrong_type=wrong_type):
                    if wrong_type:
                        path.mkdir()
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        code = adopter.main([str(dest), "--source", str(source)])
                    result = json.loads(output.getvalue())
                    try:
                        self.assertEqual(code, 2)
                        self.assertEqual(result["status"], "BLOCKED")
                        self.assertFalse(result["writes"])
                        self.assertIn(relative, result["error"])
                        self.assertNotIn("entries", result)
                        self.assertFalse(dest.exists())
                    finally:
                        if wrong_type:
                            path.rmdir()
            path.write_bytes(original)

    def test_source_profiles_preserve_complete_copy_sets(self):
        source = self.root / "source-profiles"
        shutil.copytree(ROOT, source)
        dest = self.root / "destination-profiles"
        def planned(profile=None):
            output = io.StringIO()
            args = [str(dest), "--source", str(source)]
            if profile is not None:
                args.extend(["--profile", profile])
            with contextlib.redirect_stdout(output):
                code = adopter.main(args)
            self.assertFalse(dest.exists())
            result = json.loads(output.getvalue())
            self.assertFalse(result["writes"])
            return code, result

        for profile, count in ((None, 35), ("full", 35),
                               ("tools", 28), ("basic", 25)):
            with self.subTest(profile=profile):
                code, result = planned(profile)
                self.assertEqual(code, 0)
                self.assertEqual(result["status"], "NEW_DESTINATION")
                entries = result["entries"]
                self.assertEqual(len(entries), count)
                self.assertTrue(all(e["action"] == "ADD" for e in entries))
                paths = {e["path"] for e in entries}
                self.assertIn("LICENSE", paths)
                self.assertEqual(any(p.startswith("tools/") for p in paths), count >= 28)
                self.assertEqual(any(p.startswith("tests/") for p in paths), count == 35)
        shutil.rmtree(source / "tests")
        self.assertEqual(len(planned()[1]["entries"]), 28)
        code, result = planned("full")
        self.assertEqual((code, result["status"]), (2, "BLOCKED"))
        self.assertIn("tests/", result["error"])
        self.assertNotIn("entries", result)
        shutil.rmtree(source / "tools")
        self.assertEqual(len(planned()[1]["entries"]), 25)
        for profile in ("tools", "full"):
            code, result = planned(profile)
            self.assertEqual((code, result["status"]), (2, "BLOCKED"))
            self.assertNotIn("entries", result)

    def test_auto_profile_rejects_present_incomplete_groups(self):
        source = self.root / "source-groups"
        shutil.copytree(ROOT, source)
        dest = self.root / "destination-groups"
        shutil.rmtree(source / "tools")
        # A test-bearing source must also contain the helper profile.
        with self.assertRaisesRegex(ValueError, "tools/"):
            adopter.plan(source, dest)
        shutil.rmtree(source / "tests")
        for group in ("tools", "tests"):
            with self.subTest(group=group):
                path = source / group
                path.write_bytes(b"NOT A DIRECTORY")
                with self.assertRaisesRegex(ValueError, "required source file"):
                    adopter.plan(source, dest)
                self.assertEqual(path.read_bytes(), b"NOT A DIRECTORY")
                path.unlink()
        self.assertFalse(dest.exists())

    def test_new_destination_below_file_is_blocked(self):
        parent = self.root / "host-file"
        parent.write_bytes(b"HOST")
        for dest in (parent / "provenistem", parent / "missing" / "provenistem"):
            with self.subTest(dest=dest):
                with self.assertRaisesRegex(ValueError, "ancestor is not a directory"):
                    adopter.plan(ROOT, dest)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(adopter.main([str(dest), "--source", str(ROOT)]), 2)
                result = json.loads(output.getvalue())
                self.assertEqual(result["status"], "BLOCKED")
                self.assertFalse(result["writes"])
                self.assertIn(str(parent), result["error"])
                self.assertNotIn("entries", result)
                self.assertEqual(parent.read_bytes(), b"HOST")
                self.assertFalse(dest.exists())

    def test_new_destination_below_missing_directories_is_available(self):
        dest = self.root / "absent" / "nested" / "provenistem"
        result = adopter.plan(ROOT, dest)
        self.assertEqual(result["status"], "NEW_DESTINATION")
        self.assertFalse(result["writes"])
        self.assertTrue(result["entries"])
        self.assertTrue(all(entry["action"] == "ADD" for entry in result["entries"]))
        self.assertFalse((self.root / "absent").exists())

    def test_existing_destination_blocked_intermediates(self):
        for relative in ("ideas", "features", "templates", "ideas/schema",
                         "features/records", "docs", "tools", "tests"):
            with self.subTest(relative=relative):
                dest = self.root / ("blocked-" + relative.replace("/", "-"))
                blocker = dest / relative
                blocker.parent.mkdir(parents=True)
                blocker.write_bytes(b"HOST")
                before = {p.relative_to(dest): p.read_bytes()
                          for p in dest.rglob("*") if p.is_file()}
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = adopter.main([str(dest), "--source", str(ROOT)])
                result = json.loads(output.getvalue())
                self.assertEqual(code, 2)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertFalse(result["writes"])
                self.assertIn(str(blocker), result["error"])
                self.assertNotIn("entries", result)
                self.assertEqual(before, {p.relative_to(dest): p.read_bytes()
                                         for p in dest.rglob("*") if p.is_file()})

    def test_existing_destination_missing_intermediates_allowed(self):
        dest = self.root / "empty-existing"
        dest.mkdir()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(adopter.main([str(dest), "--source", str(ROOT)]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "EXISTING_DESTINATION")
        self.assertFalse(result["writes"])
        self.assertTrue(result["entries"])
        self.assertTrue(all(e["action"] == "ADD" for e in result["entries"]))
        self.assertEqual(list(dest.iterdir()), [])

    def test_existing_destination_leaf_directory_conflict_unchanged(self):
        dest = self.root / "leaf-conflict"
        (dest / "LICENSE").mkdir(parents=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(adopter.main([str(dest), "--source", str(ROOT)]), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "EXISTING_DESTINATION")
        self.assertFalse(result["writes"])
        self.assertIn({"path": "LICENSE", "action": "CONFLICT_DIRECTORY"},
                      result["entries"])
        self.assertEqual(list(dest.iterdir()), [dest / "LICENSE"])

    def test_clean_host_plan_never_writes(self):
        dest = self.root / "brand-new-root"
        result = adopter.plan(ROOT, dest)
        self.assertEqual(result["status"], "NEW_DESTINATION")
        self.assertFalse(result["writes"])
        self.assertFalse(dest.exists())
        self.assertTrue(any(x["path"] == "tools/library.py" for x in result["entries"]))

    def test_existing_symlink_cannot_be_planned_over(self):
        replacement = self.root / "external"
        replacement.mkdir()
        target = self.host / "templates"
        try:
            target.symlink_to(replacement, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            adopter.plan(ROOT, self.host)

    def test_indexes_have_exact_lf_bytes_after_build(self):
        row = self.example("idea")
        row["title"] = "Synthetic \u00e9vidence example"
        self.put("ideas", row)
        self.assertEqual(library.run(self.host, "build"), 0)
        for section in ("ideas", "features"):
            raw = (self.host / section / "INDEX.md").read_bytes()
            self.assertTrue(raw.endswith(b"\n"))
            self.assertNotIn(b"\r", raw, "Index must use LF, not platform CRLF")

    def test_schema_unsupported_keyword_is_still_rejected(self):
        schema_path = self.host / "features/schema/v1/feature.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["title"]["if"] = {"minLength": 10}
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        self.assertIn("unsupported schema keyword if", " ".join(library.validate(self.host)[0]))

    def test_empty_host_fixture_is_supported(self):
        problems, ideas, features = library.validate(self.host)
        self.assertEqual(problems, [])
        self.assertEqual(len(ideas) + len(features), 0)
        self.assertEqual(library.run(self.host, "check"), 0)


    def test_legal_notice_tampering_blocks_all_profiles(self):
        source = self.root / "source-legal"
        shutil.copytree(ROOT, source)
        host = self.root / "legal-host"
        host.mkdir()
        sentinel = host / "LICENSE"
        sentinel.write_bytes(b"HOST OWNED")
        for name in adopter.LICENSE_DIGESTS:
            path = source / name
            original = path.read_bytes()
            try:
                path.write_bytes(original + b"tampered")
                for profile in adopter.PROFILES:
                    with self.subTest(name=name, profile=profile):
                        with self.assertRaisesRegex(ValueError, name):
                            adopter.plan(source, host, profile)
                        self.assertEqual(sentinel.read_bytes(), b"HOST OWNED")
                        self.assertEqual(list(host.iterdir()), [sentinel])
            finally:
                path.write_bytes(original)

    def test_legal_upgrade_plan_preserves_host_notices_and_records(self):
        host = self.host
        self.put("ideas", self.example("idea"))
        (host / "LICENSE").write_bytes((ROOT / "LICENSE").read_bytes())
        (host / "PROVENISTEM-NOTICE.md").write_bytes(b"HOST OWNED NOTICE")
        before = {p.relative_to(host): p.read_bytes()
                  for p in host.rglob("*") if p.is_file()}
        for profile in adopter.PROFILES:
            with self.subTest(profile=profile):
                result = adopter.plan(ROOT, host, profile)
                actions = {e["path"]: e["action"] for e in result["entries"]}
                self.assertFalse(result["writes"])
                self.assertEqual(actions["LICENSE"], "SAME")
                self.assertEqual(actions["PROVENISTEM-LICENSE.md"], "ADD")
                self.assertEqual(actions["PROVENISTEM-NOTICE.md"], "REVIEW_LOCAL_DIFFERENCE")
                self.assertEqual(before, {p.relative_to(host): p.read_bytes()
                                          for p in host.rglob("*") if p.is_file()})

    def test_context_is_excluded_from_all_copy_profiles_and_host_preserved(self):
        source = self.root / "context-source"
        shutil.copytree(ROOT, source)
        self.put("ideas", self.example("idea"))
        for root, marker in ((source, b"SYNTHETIC SOURCE CONTEXT"),
                             (self.host, b"SYNTHETIC HOST CONTEXT")):
            path = root / "context/ideas/IDEA-000001.md"
            path.parent.mkdir(parents=True)
            path.write_bytes(marker)
            (root / "context/README.md").write_bytes(marker)
        def snapshot(root):
            return {p.relative_to(root): p.read_bytes()
                    for p in root.rglob("*") if p.is_file()}
        before_source, before_host = snapshot(source), snapshot(self.host)
        for profile, count in (("basic", 25), ("tools", 28), ("full", 35), ("auto", 35)):
            with self.subTest(profile=profile):
                files = adopter.candidates(source, profile)
                self.assertEqual(len(files), count)
                self.assertFalse(any(p.parts[0] == "context" for p in files))
                for dest in (self.host, self.root / "not-created"):
                    result = adopter.plan(source, dest, profile)
                    self.assertFalse(result["writes"])
                    self.assertFalse(any(e["path"].startswith("context/")
                                         for e in result["entries"]))
                self.assertEqual(snapshot(source), before_source)
                self.assertEqual(snapshot(self.host), before_host)
                self.assertFalse((self.root / "not-created").exists())

    def test_context_host_collision_does_not_change_adoption_plan(self):
        before = adopter.plan(ROOT, self.host)
        path = self.host / "context"
        path.write_bytes(b"SYNTHETIC UNRELATED HOST FILE")
        for profile in adopter.PROFILES:
            result = adopter.plan(ROOT, self.host, profile)
            self.assertFalse(result["writes"])
            self.assertFalse(any(e["path"].startswith("context")
                                 for e in result["entries"]))
        self.assertEqual(adopter.plan(ROOT, self.host), before)
        self.assertEqual(path.read_bytes(), b"SYNTHETIC UNRELATED HOST FILE")


    def test_priority_host_input_isolation_all_profiles(self):
        source = self.root / "source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns("__pycache__"))
        for base in (source, self.host):
            folder = base / "prioritization"
            folder.mkdir()
            (folder / "assessments.json").write_bytes(b"SYNTHETIC HOST-OWNED DATA")
        for profile in adopter.PROFILES:
            result = adopter.plan(source, self.host, profile)
            self.assertFalse(result["writes"])
            self.assertFalse(any(e["path"].startswith("prioritization")
                                 for e in result["entries"]))
        for base in (source, self.host):
            self.assertEqual((base / "prioritization/assessments.json").read_bytes(),
                             b"SYNTHETIC HOST-OWNED DATA")



    def test_capture_namespace_is_host_owned_for_all_profiles(self):
        source = self.root / "capture-source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns("__pycache__"))
        for base, marker in ((source, b"synthetic source"), (self.host, b"synthetic host")):
            folder = base / "capture"
            folder.mkdir()
            (folder / "proposal.json").write_bytes(marker)
        for profile, count in (("basic", 25), ("tools", 28), ("full", 35), ("auto", 35)):
            self.assertEqual(len(adopter.candidates(source, profile)), count)
            result = adopter.plan(source, self.host, profile)
            self.assertFalse(result["writes"])
            self.assertFalse(any(e["path"].startswith("capture") for e in result["entries"]))
        self.assertEqual((source / "capture/proposal.json").read_bytes(), b"synthetic source")
        self.assertEqual((self.host / "capture/proposal.json").read_bytes(), b"synthetic host")



    def test_search_uses_existing_profiles_and_ignores_host_packets(self):
        self.put("ideas", self.example("idea"))
        for namespace, filename in (("capture", "proposal.json"), ("prioritization", "assessments.json")):
            folder = self.host / namespace
            folder.mkdir()
            (folder / filename).write_text("SYNTHETIC HOST-OWNED NOT A SEARCH SOURCE", encoding="utf-8")
        before = {p.relative_to(self.host): p.read_bytes()
                  for p in self.host.rglob("*") if p.is_file()}
        args = library.argparse.Namespace(term=["synthetic"], phrase=None, field=None, filter=None, id=None,
                                         sort=None, direction=None, categories=False, excerpt=False,
                                         include_context=False, limit=None, offset=None, expect_basis=None,
                                         expect_query=None, source_sha=None, match=None, format="json")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.search(self.host, args, library.argparse.ArgumentParser()), 0)
        self.assertEqual(json.loads(output.getvalue())["results"], [])
        for profile, count in (("basic", 25), ("tools", 28), ("full", 35), ("auto", 35)):
            files = adopter.candidates(ROOT, profile)
            self.assertEqual(len(files), count)
            self.assertFalse(any("search" in p.parts for p in files))
            self.assertEqual("tools/library.py" in {p.as_posix() for p in files}, profile != "basic")
            self.assertFalse(adopter.plan(ROOT, self.host, profile)["writes"])
        self.assertEqual({p.relative_to(self.host): p.read_bytes()
                          for p in self.host.rglob("*") if p.is_file()}, before)



    def test_compare_explicit_host_extensions_and_existing_profiles(self):
        import subprocess
        before = self.root / "before"
        shutil.copytree(self.host, before)
        schema_path = self.host / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema["properties"]["host_data"] = {}
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        row = self.example("idea")
        self.put("ideas", row)
        row["host_data"] = {"a/b~c": [True, None, 1]}
        self.put("ideas", row)
        (before / "ideas/records" / (row["id"] + ".json")).write_text(json.dumps(self.example("idea")), encoding="utf-8")
        cmd = [sys.executable, str(ROOT / "tools/library.py"), "compare", "--before-root", str(before),
               "--after-root", str(self.host), "--format", "json"]
        failure = subprocess.run(cmd, capture_output=True)
        self.assertEqual(failure.returncode, 1)
        self.assertEqual(failure.stdout, b"")
        ok = subprocess.run(cmd + ["--allow-schema-drift", "--details"], capture_output=True)
        self.assertEqual(ok.returncode, 0, ok.stderr.decode("utf-8", errors="replace"))
        report = json.loads(ok.stdout)
        self.assertEqual(report["schema_comparison"]["idea"]["classification"], "compatible_drift")
        self.assertEqual(report["results"][0]["domains"], ["extensions"])
        self.assertEqual(report["results"][0]["field_changes"][0]["path"], "/host_data")
        for profile, count in (("basic", 25), ("tools", 28), ("full", 35), ("auto", 35)):
            self.assertEqual(len(adopter.candidates(ROOT, profile)), count)
            self.assertFalse(adopter.plan(ROOT, self.host, profile)["writes"])


    def test_compare_extension_exact_numbers_null_empty_and_pointer(self):
        import subprocess
        before = self.root / "before"
        path = self.host / "ideas/schema/v1/idea.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema["properties"]["a/b~c"] = {}
        schema["properties"]["other"] = {}
        path.write_text(json.dumps(schema), encoding="utf-8")
        shutil.copytree(self.host, before)
        row = self.example("idea")
        row["a/b~c"] = None
        row["other"] = []
        (before / "ideas/records" / (row["id"] + ".json")).write_text(json.dumps(row), encoding="utf-8")
        row["a/b~c"] = True
        row["other"] = 1
        self.put("ideas", row)
        cmd = [sys.executable, str(ROOT / "tools/library.py"), "compare", "--before-root", str(before),
               "--after-root", str(self.host), "--details", "--format", "json"]
        result = subprocess.run(cmd, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        changes = {f["path"]: f for f in json.loads(result.stdout)["results"][0]["field_changes"]}
        self.assertEqual(changes["/a~1b~0c"]["before"]["state"], "null")
        self.assertEqual(changes["/a~1b~0c"]["after"]["type"], "boolean")
        self.assertEqual(changes["/other"]["before"]["state"], "empty")
        self.assertEqual(changes["/other"]["after"]["type"], "number")


    def test_history_existing_profiles_and_host_preservation(self):
        self.put("ideas", self.example("idea"))
        folder = self.host / "capture"
        folder.mkdir()
        (folder / "proposal.json").write_text("Synthetic host-owned data", encoding="utf-8")
        before = {p.relative_to(self.host): p.read_bytes() for p in self.host.rglob("*") if p.is_file()}
        descriptor = json.dumps({"root": str(self.host)})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.history(["--snapshot", descriptor, "--snapshot", descriptor,
                                              "--include-unchanged", "--format", "json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["results"][0]["classification"], "unchanged")
        for profile, count in (("basic", 25), ("tools", 28), ("full", 35), ("auto", 35)):
            self.assertEqual(len(adopter.candidates(ROOT, profile)), count)
            self.assertFalse(adopter.plan(ROOT, self.host, profile)["writes"])
        self.assertEqual({p.relative_to(self.host): p.read_bytes() for p in self.host.rglob("*") if p.is_file()}, before)


    def test_traceability_existing_profiles_and_host_preservation(self):
        idea = self.example("idea")
        feature = self.example("feature")
        feature["idea_ids"] = [idea["id"]]
        self.put("ideas", idea)
        self.put("features", feature)
        packet = self.host / "capture/proposal.json"
        packet.parent.mkdir(parents=True)
        packet.write_text("Synthetic host-owned proposal.", encoding="utf-8")

        def snapshot(root):
            return {p.relative_to(root): p.read_bytes()
                    for p in root.rglob("*") if p.is_file()}

        before = snapshot(self.host)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.traceability(
                ["--root", str(self.host), "--format", "json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual([row["id"] for row in report["features"]], [feature["id"]])
        self.assertEqual(snapshot(self.host), before)

        self.assertNotIn(Path("tools/library.py"), adopter.candidates(ROOT, "basic"))
        for profile, count in (("tools", 28), ("full", 35), ("auto", 35)):
            with self.subTest(profile=profile):
                files = adopter.candidates(ROOT, profile)
                self.assertEqual(len(files), count)
                self.assertIn(Path("tools/library.py"), files)
                self.assertFalse(adopter.plan(ROOT, self.host, profile)["writes"])
        self.assertEqual(snapshot(self.host), before)


    def test_record_page_standalone_profiles_and_host_preservation(self):
        row = self.example("idea")
        self.put("ideas",row)
        retained = self.host / "ideas/pages/IDEA-000001.md"
        retained.parent.mkdir(parents=True)
        retained.write_text("Host-retained stale page. Do not overwrite.",encoding="utf-8")
        unrelated = self.host / "capture/proposal.json"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text("Host-owned packet.",encoding="utf-8")
        before = {p.relative_to(self.host):p.read_bytes() for p in self.host.rglob("*") if p.is_file()}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.record_page(["--root",str(self.host),"--id",row["id"]]),0)
        self.assertIn("[Canonical JSON](../records/IDEA-000001.json)",output.getvalue())
        self.assertNotIn("Host-retained stale page",output.getvalue())
        for profile,count in (("basic", 25),("tools", 28),("full", 35),("auto", 35)):
            with self.subTest(profile=profile):
                files = adopter.candidates(ROOT,profile)
                self.assertEqual(len(files),count)
                self.assertEqual(Path("tools/library.py") in files,profile != "basic")
                self.assertFalse(adopter.plan(ROOT,self.host,profile)["writes"])
        self.assertEqual({p.relative_to(self.host):p.read_bytes() for p in self.host.rglob("*") if p.is_file()},before)



    def test_category_navigation_preserves_host_files_and_profiles(self):
        import argparse
        self.put("ideas",self.example("idea"))
        packet = self.host/"capture/proposal.json"
        packet.parent.mkdir(parents=True)
        packet.write_text("Host-owned packet.",encoding="utf-8")
        retained = self.host/"navigation.md"
        retained.write_text("Host-owned stale view.",encoding="utf-8")
        before = {p.relative_to(self.host):p.read_bytes() for p in self.host.rglob("*") if p.is_file()}
        args = argparse.Namespace(categories=True,id=None,term=None,phrase=None,match=None,field=None,
                                  filter=None,sort=None,direction=None,source_sha=None,include_context=False,
                                  excerpt=False,limit=None,offset=None,expect_basis=None,expect_query=None,format="json")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(library.category_navigation(self.host,args,argparse.ArgumentParser()),0)
        self.assertEqual(json.loads(output.getvalue())["pagination"]["total_matches"],1)
        for profile,count in (("basic", 25),("tools", 28),("full", 35),("auto", 35)):
            self.assertEqual(len(adopter.candidates(ROOT,profile)),count)
            self.assertFalse(adopter.plan(ROOT,self.host,profile)["writes"])
        self.assertEqual({p.relative_to(self.host):p.read_bytes() for p in self.host.rglob("*") if p.is_file()},before)



    def test_project_map_preserves_host_and_existing_profiles(self):
        self.put("ideas",self.example("idea"))
        self.put("features",self.example("feature"))
        retained = self.host/"index.html"
        retained.write_text("Host-owned map.",encoding="utf-8")
        packet = self.host/"capture/proposal.json"
        packet.parent.mkdir(parents=True)
        packet.write_text("Host-owned packet.",encoding="utf-8")
        before = {p.relative_to(self.host):p.read_bytes() for p in self.host.rglob("*") if p.is_file()}
        for fmt in ("html","json"):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(library.project_map(["--root",str(self.host),"--format",fmt]),0)
            self.assertNotIn("Host-owned map",output.getvalue())
            self.assertNotIn("Host-owned packet",output.getvalue())
        for profile,count in (("basic", 25),("tools", 28),("full", 35),("auto", 35)):
            self.assertEqual(len(adopter.candidates(ROOT,profile)),count)
            self.assertEqual(Path("tools/library.py") in adopter.candidates(ROOT,profile),profile!="basic")
            self.assertFalse(adopter.plan(ROOT,self.host,profile)["writes"])
        self.assertEqual({p.relative_to(self.host):p.read_bytes() for p in self.host.rglob("*") if p.is_file()},before)


    def test_polyform_reference_bytes(self):
        import hashlib
        for name in ("LICENSE", "PROVENISTEM-LICENSE.md"):
            self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(),
                             "9eb48619fbc193ab7bb327b090cfcc703000265b83e670f81f231d0b1c43c56e")

    def test_preserved_mit_notice_bytes(self):
        import hashlib
        self.assertEqual(hashlib.sha256((ROOT / "MIT-LICENSE.md").read_bytes()).hexdigest(),
                         "c12fd1b8185dd55dc131bce9529719650d928b3b2d92016d721ff8258e083c93")

    def test_legal_bundle_required_all_profiles(self):
        names = {"LICENSE", "MIT-LICENSE.md", "PROVENISTEM-LICENSE.md", "PROVENISTEM-NOTICE.md"}
        self.assertEqual(set(adopter.LICENSE_DIGESTS), names)
        for profile in ("basic", "tools", "full", "auto"):
            self.assertTrue(names <= {p.as_posix() for p in adopter.candidates(ROOT, profile)})

    def test_missing_mit_preservation_notice_blocks_plan(self):
        source = self.root / "missing-mit"
        shutil.copytree(ROOT, source)
        (source / "MIT-LICENSE.md").unlink()
        for profile in ("basic", "tools", "full", "auto"):
            dest = self.root / ("blocked-" + profile)
            with self.assertRaisesRegex(ValueError, "MIT-LICENSE"):
                adopter.plan(source, dest, profile)
            self.assertFalse(dest.exists())

    def test_legacy_mit_license_requires_review(self):
        (self.host / "LICENSE").write_bytes((ROOT / "MIT-LICENSE.md").read_bytes())
        before = {p.relative_to(self.host): p.read_bytes() for p in self.host.rglob("*") if p.is_file()}
        for profile in ("basic", "tools", "full", "auto"):
            plan = adopter.plan(ROOT, self.host, profile)
            actions = {e["path"]: e["action"] for e in plan["entries"]}
            self.assertEqual(actions["LICENSE"], "REVIEW_LOCAL_DIFFERENCE")
            self.assertEqual(actions["MIT-LICENSE.md"], "ADD")
            self.assertFalse(plan["writes"])
        self.assertEqual(before, {p.relative_to(self.host): p.read_bytes() for p in self.host.rglob("*") if p.is_file()})

    def test_host_mit_notice_collision_preserved(self):
        target = self.host / "MIT-LICENSE.md"
        target.write_bytes(b"HOST OWNED MIT NOTICE")
        for profile in ("basic", "tools", "full", "auto"):
            plan = adopter.plan(ROOT, self.host, profile)
            self.assertEqual({e["path"]: e["action"] for e in plan["entries"]}["MIT-LICENSE.md"],
                             "REVIEW_LOCAL_DIFFERENCE")
            self.assertFalse(plan["writes"])
            self.assertEqual(target.read_bytes(), b"HOST OWNED MIT NOTICE")

    def test_already_migrated_legal_bundle_is_stable(self):
        for name in ("LICENSE", "MIT-LICENSE.md", "PROVENISTEM-LICENSE.md", "PROVENISTEM-NOTICE.md"):
            shutil.copyfile(ROOT / name, self.host / name)
        plan = adopter.plan(ROOT, self.host, "full")
        self.assertEqual(plan, adopter.plan(ROOT, self.host, "full"))
        actions = {e["path"]: e["action"] for e in plan["entries"]}
        for name in adopter.LICENSE_DIGESTS:
            self.assertEqual(actions[name], "SAME")
        self.assertFalse(plan["writes"])

    def test_manifest_extra_managed_file_rejected(self):
        source = self.root / "extra-source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns("__pycache__"))
        (source / "templates/unexpected.txt").write_bytes(b"SYNTHETIC PRIVATE")
        dest = self.root / "extra-dest"
        with self.assertRaises(ValueError):
            adopter.plan(source, dest, "full")
        self.assertFalse(dest.exists())

    def manifest_fixture(self):
        source = self.root / "manifest-source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns("__pycache__"))
        return source

    def manifest_value(self, source):
        return json.loads((source / adopter.MANIFEST).read_bytes())

    def write_manifest_fixture(self, source, value):
        (source / adopter.MANIFEST).write_bytes(
            (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("utf-8"))

    def assert_manifest_blocked(self, source, profile="full", pin=None):
        dest = self.root / "manifest-dest"
        args = [str(dest), "--source", str(source), "--profile", profile]
        if pin is not None:
            args += ["--expect-manifest-sha256", pin]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(adopter.main(args), 2)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(result["writes"])
        self.assertNotIn("entries", result)
        self.assertFalse(dest.exists())

    def test_manifest_exact_inventory(self):
        value = self.manifest_value(ROOT)
        actual = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(set(row["path"] for row in value["files"]) | {adopter.MANIFEST}, actual)
        self.assertEqual(len(value["files"]), 34)
        for profile, count, groups in (("basic", 25, {"basic"}),
                                        ("tools", 28, {"basic", "tools"}),
                                        ("full", 35, {"basic", "tools", "full"})):
            selected = {row["path"] for row in value["files"] if row["group"] in groups}
            self.assertEqual(len(selected) + 1, count)
            self.assertEqual(set(p.as_posix() for p in adopter.candidates(ROOT, profile)),
                             selected | {adopter.MANIFEST})
            if profile == "basic":
                self.assertEqual(selected | {adopter.MANIFEST}, set(BASIC_PATHS))
        for row in value["files"]:
            raw = (ROOT / row["path"]).read_bytes()
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()),
                             (row["size_bytes"], row["sha256"]))

    def test_manifest_deterministic_bytes(self):
        path = ROOT / adopter.MANIFEST
        raw = path.read_bytes()
        value = self.manifest_value(ROOT)
        self.assertEqual(raw, adopter.canonical_manifest(value))
        self.assertEqual([r["path"] for r in value["files"]],
                         sorted(r["path"] for r in value["files"]))
        self.assertEqual(adopter.candidates(ROOT), adopter.candidates(ROOT))
        self.assertEqual(raw, path.read_bytes())

    def test_manifest_duplicate_keys_rejected(self):
        source = self.manifest_fixture()
        path = source / adopter.MANIFEST
        raw = path.read_bytes()
        for modified in (b'{"schema":"duplicate",' + raw[1:],
                         raw.replace(b'"group":', b'"group":"basic","group":', 1)):
            path.write_bytes(modified)
            self.assert_manifest_blocked(source)

    def test_manifest_unknown_fields_rejected(self):
        source = self.manifest_fixture()
        raw = (ROOT / adopter.MANIFEST).read_bytes()
        changes = (("schema", "unknown"), ("version", "old"), ("extra", True),
                   ("profiles", {"basic": True, "tools": 28, "full": 35}), ("files", {}))
        for field, item in changes:
            value = json.loads(raw)
            value[field] = item
            self.write_manifest_fixture(source, value)
            self.assert_manifest_blocked(source)
        for field, item in (("size_bytes", True), ("size_bytes", -1),
                            ("size_bytes", adopter.PAYLOAD_MAX + 1), ("sha256", "Z" * 64),
                            ("group", "unexpected"), ("extra", 0)):
            value = json.loads(raw)
            value["files"][0][field] = item
            self.write_manifest_fixture(source, value)
            self.assert_manifest_blocked(source)
        value = json.loads(raw)
        for row in value["files"][:5]:
            row["size_bytes"] = adopter.PAYLOAD_MAX
        self.write_manifest_fixture(source, value)
        self.assert_manifest_blocked(source)
        for modified in (raw + b" ", b" " * (adopter.MANIFEST_MAX + 1), b"\xff",
                         b"[" * 2000 + b"]" * 2000):
            (source / adopter.MANIFEST).write_bytes(modified)
            self.assert_manifest_blocked(source)

    def test_manifest_unsafe_paths_rejected(self):
        source = self.manifest_fixture()
        for name in ("../private", "/absolute", "C:/drive", "ideas\\records\\a",
                     "ideas//INDEX.md", "ideas/./INDEX.md", "LICENSE.", "CON", "IDEAS/INDEX.md"):
            value = self.manifest_value(ROOT)
            value["files"][0]["path"] = name
            self.write_manifest_fixture(source, value)
            self.assert_manifest_blocked(source)

    def test_manifest_duplicate_paths_rejected(self):
        source = self.manifest_fixture()
        for variant in (False, True):
            value = self.manifest_value(ROOT)
            name = value["files"][0]["path"]
            value["files"][1]["path"] = name.swapcase() if variant else name
            self.write_manifest_fixture(source, value)
            self.assert_manifest_blocked(source)

    def test_manifest_payload_digest_mismatch(self):
        source = self.manifest_fixture()
        path = source / "templates/idea.example.json"
        raw = path.read_bytes()
        path.write_bytes(b"X" + raw[1:])
        for profile in adopter.PROFILES:
            self.assert_manifest_blocked(source, profile)

    def test_manifest_payload_size_mismatch(self):
        source = self.manifest_fixture()
        path = source / "README.md"
        path.write_bytes(path.read_bytes() + b"x")
        self.assert_manifest_blocked(source)

    def test_manifest_expected_digest_mismatch(self):
        source = self.manifest_fixture()
        raw = (source / adopter.MANIFEST).read_bytes()
        for pin in ("0" * 64, "invalid"):
            self.assert_manifest_blocked(source, pin=pin)
        # Changing both bytes and their manifest can be internally consistent,
        # but cannot satisfy a separately trusted old manifest pin.
        value = self.manifest_value(source)
        path = source / "templates/idea.example.json"
        data = path.read_bytes() + b" "
        path.write_bytes(data)
        row = next(r for r in value["files"] if r["path"] == "templates/idea.example.json")
        row.update(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        self.write_manifest_fixture(source, value)
        self.assert_manifest_blocked(source, pin=hashlib.sha256(raw).hexdigest())
        self.assertEqual(len(adopter.candidates(source, "basic")), 25)

    def test_manifest_extra_managed_directory_rejected(self):
        source = self.manifest_fixture()
        for folder in ("ideas/schema/extra", "features/pages", "templates/hidden", "docs/extra",
                       "tools/extra", "tests/extra", "tests/__pycache__"):
            path = source / folder
            path.mkdir()
            self.assert_manifest_blocked(source)
            if folder.startswith(("tools/", "tests/")):
                self.assertEqual(len(adopter.candidates(source, "basic")), 25)
            path.rmdir()

    def test_manifest_populated_source_rejected(self):
        source = self.manifest_fixture()
        for section, record in (("ideas", "IDEA-000001"), ("features", "FEAT-000001")):
            path = source / section / "records" / (record + ".json")
            path.write_bytes(b'{"synthetic":"private"}')
            for profile in adopter.PROFILES:
                self.assert_manifest_blocked(source, profile)
            path.unlink()

    def test_manifest_modified_starter_index_rejected(self):
        source = self.manifest_fixture()
        for name in ("ideas/INDEX.md", "features/INDEX.md", "ideas/records/.gitkeep"):
            path = source / name
            raw = path.read_bytes()
            path.write_bytes(raw + b"synthetic")
            self.assert_manifest_blocked(source)
            # Even a rewritten manifest cannot make non-neutral index/placeholder eligible.
            value = self.manifest_value(ROOT)
            row = next(r for r in value["files"] if r["path"] == name)
            data = path.read_bytes()
            row.update(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            self.write_manifest_fixture(source, value)
            self.assert_manifest_blocked(source)
            path.write_bytes(raw)
            (source / adopter.MANIFEST).write_bytes((ROOT / adopter.MANIFEST).read_bytes())

    def test_manifest_missing_or_wrong_type_rejected(self):
        source = self.manifest_fixture()
        path = source / adopter.MANIFEST
        path.unlink()
        self.assert_manifest_blocked(source)
        path.mkdir()
        self.assert_manifest_blocked(source)
        path.rmdir()
        try:
            path.symlink_to(ROOT / adopter.MANIFEST)
        except (OSError, NotImplementedError):
            return  # Missing and directory cases exercised even without link privilege.
        self.assert_manifest_blocked(source)

    def test_manifest_plan_preserves_host_and_source(self):
        source = self.manifest_fixture()
        (source / "outside-private.txt").write_bytes(b"SYNTHETIC EXCLUDED")
        self.put("ideas", self.example("idea"))
        (self.host / adopter.MANIFEST).write_bytes(b"HOST LOCAL MANIFEST")
        def state(root):
            return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
                    for p in root.rglob("*")}
        before_source, before_host = state(source), state(self.host)
        pin = hashlib.sha256((source / adopter.MANIFEST).read_bytes()).hexdigest()
        plan = adopter.verified_plan(source, self.host, "full", pin)
        actions = {r["path"]: r["action"] for r in plan["entries"]}
        self.assertEqual(actions[adopter.MANIFEST], "REVIEW_LOCAL_DIFFERENCE")
        self.assertEqual(actions["ideas/INDEX.md"], "KEEP_HOST")
        self.assertNotIn("ideas/records/IDEA-000001.json", actions)
        self.assertNotIn("outside-private.txt", actions)
        self.assertFalse(plan["writes"])
        self.assertEqual((before_source, before_host), (state(source), state(self.host)))


    def test_hardened_source_junction_blocks_before_payload_read(self):
        """CR-022-003: real Windows junction, not a simulated symlink."""
        if sys.platform != "win32":
            self.skipTest("Windows junction scenario requires Windows")
        import subprocess
        from unittest.mock import patch
        source = self.manifest_fixture()
        alias = self.root / "junction-source"
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(source)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        try:
            self.assertTrue(alias.is_junction())
            destination = self.root / "junction-destination"
            original = Path.open

            def guard(path, *args, **kwargs):
                if path == alias or alias in path.parents:
                    self.fail("junction source opened before rejection")
                return original(path, *args, **kwargs)

            with patch.object(Path, "open", guard):
                with self.assertRaises((ValueError, OSError)):
                    adopter.plan(alias, destination, "full")
            self.assertFalse(destination.exists())
        finally:
            alias.rmdir()

    def test_hardened_oversized_host_manifest_is_not_read(self):
        """CR-022-004: small disposable oversize fixture; no exhaustion."""
        from unittest.mock import patch
        target = self.host / adopter.MANIFEST
        original_bytes = b"x" * (adopter.MANIFEST_MAX + 1)
        target.write_bytes(original_bytes)
        original = Path.open

        def guard(path, *args, **kwargs):
            if path == target:
                self.fail("size-mismatched host manifest was opened")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", guard):
            plan = adopter.plan(ROOT, self.host, "full")
        actions = {row["path"]: row["action"] for row in plan["entries"]}
        self.assertEqual(actions[adopter.MANIFEST], "REVIEW_LOCAL_DIFFERENCE")
        self.assertFalse(plan["writes"])
        self.assertEqual(target.read_bytes(), original_bytes)

    def test_hardened_linked_source_payload_rejected(self):
        source = self.manifest_fixture()
        path = source / "README.md"
        original = path.read_bytes()
        outside = self.root / "outside-source.md"
        outside.write_bytes(original)
        path.unlink()
        try:
            path.hardlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("hard links unavailable: " + str(exc))
        self.assert_manifest_blocked(source)
        self.assertEqual(outside.read_bytes(), original)

    def test_026_supported_notice_boundary_blocks_before_guard(self):
        from unittest.mock import patch
        outer = self.root / "notice-source"
        outer.mkdir()
        source = outer / "source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns("__pycache__"))
        alias = self.root / "notice-alias"
        try:
            alias.symlink_to(outer, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        try:
            with patch.object(adopter, "verify_notices", wraps=adopter.verify_notices) as guard:
                self.assertEqual(len(adopter.verified_candidates(source, "full")), 35)
                guard.assert_called_once()
                guard.reset_mock()
                with self.assertRaisesRegex(ValueError, "linked or reparse managed path"):
                    adopter.verified_candidates(alias / "source", "full")
                guard.assert_not_called()
        finally:
            alias.unlink()

    def test_hardened_source_ancestor_symlink_blocks_before_read(self):
        from unittest.mock import patch
        outer = self.root / "outer"
        outer.mkdir()
        source = outer / "source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns("__pycache__"))
        alias = self.root / "outer-alias"
        try:
            alias.symlink_to(outer, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        original = Path.open

        def guard(path, *args, **kwargs):
            if alias in path.parents:
                self.fail("source content read through linked ancestor")
            return original(path, *args, **kwargs)

        try:
            with patch.object(Path, "open", guard):
                with self.assertRaises(ValueError):
                    adopter.plan(alias / "source", self.root / "absent", "full")
        finally:
            alias.unlink()

    def test_hardened_destination_ancestor_link_blocks_before_schema_read(self):
        from unittest.mock import patch
        alias = self.root / "host-alias"
        try:
            alias.symlink_to(self.host, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        original = Path.open

        def guard(path, *args, **kwargs):
            if alias in path.parents:
                self.fail("host schema read through linked ancestor")
            return original(path, *args, **kwargs)

        try:
            with patch.object(Path, "open", guard):
                for dest in (alias, alias / "absent"):
                    with self.assertRaises(ValueError):
                        adopter.plan(ROOT, dest, "full")
        finally:
            alias.unlink()

    def test_hardened_destination_hard_link_is_not_a_successful_plan(self):
        outside = self.root / "outside-host.md"
        outside.write_bytes(b"HOST")
        target = self.host / "README.md"
        try:
            target.hardlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            adopter.plan(ROOT, self.host, "full")
        self.assertEqual(outside.read_bytes(), b"HOST")

    def test_hardened_equal_size_comparison_is_bounded_and_exact(self):
        from unittest.mock import patch
        left = self.root / "left"
        right = self.root / "right"
        raw = b"x" * (adopter.COMPARISON_CHUNK * 2 + 1)
        left.write_bytes(raw)
        right.write_bytes(raw)
        original = Path.open
        sizes = []

        class Reader:
            def __init__(self, stream):
                self.stream = stream
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stream.close()
            def read(self, size=-1):
                sizes.append(size)
                if not 0 < size <= adopter.COMPARISON_CHUNK:
                    raise AssertionError("unbounded comparison")
                return self.stream.read(size)

        def guard(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            return Reader(stream) if path in (left, right) else stream

        with patch.object(Path, "open", guard):
            self.assertTrue(adopter.same_managed_bytes(left, right, len(raw)))
        self.assertTrue(sizes)
        right.write_bytes(raw[:-1] + b"y")
        with patch.object(Path, "open", guard):
            self.assertFalse(adopter.same_managed_bytes(left, right, len(raw)))

    def test_hardened_linked_destination_schema_is_not_opened(self):
        from unittest.mock import patch
        path = self.host / "ideas/schema/v1/idea.schema.json"
        outside = self.root / "host-schema.json"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.hardlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        original = Path.open

        def guard(candidate, *args, **kwargs):
            if candidate == path:
                self.fail("unsafe schema opened")
            return original(candidate, *args, **kwargs)

        with patch.object(Path, "open", guard):
            with self.assertRaises(ValueError):
                adopter.plan(ROOT, self.host, "full")
        self.assertEqual(path.read_bytes(), outside.read_bytes())

    def assert_linked_namespace_stops_without_traversal(self, alias, outside, marker):
        from unittest.mock import patch
        original_lstat, original_open = Path.lstat, Path.open
        before = marker.read_bytes()
        views = [self.host / section / "INDEX.md" for section in ("ideas", "features")]
        prior_views = [p.read_bytes() for p in views]

        def guard_lstat(path, *args, **kwargs):
            if alias in path.parents or outside == path or outside in path.parents:
                self.fail("inspected descendant of a linked namespace")
            return original_lstat(path, *args, **kwargs)

        def guard_open(path, *args, **kwargs):
            if alias == path or alias in path.parents or outside == path or outside in path.parents:
                self.fail("opened a linked namespace")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "lstat", guard_lstat), patch.object(Path, "open", guard_open):
            result = adopter.plan(ROOT, self.host, "full")
        self.assertEqual(result["status"], "NAMESPACE_COLLISION")
        self.assertFalse(result["writes"])
        self.assertEqual(result["entries"], [])
        self.assertTrue(any("src/governance_branch/libraries/ideas.py" in value
                            and "uninspectable linked or reparse ancestor" in value
                            for value in result["markers"]), result)
        self.assertEqual(marker.read_bytes(), before)
        self.assertEqual([p.read_bytes() for p in views], prior_views)

    def test_linked_namespace_ancestor_preserves_owner_stop_signal(self):
        """IA-023-Q03: a namespace outside selected payloads is not absent."""
        outside = self.root / "external-namespace"
        marker = outside / "governance_branch/libraries/ideas.py"
        marker.parent.mkdir(parents=True)
        marker.write_bytes(b"synthetic marker")
        alias = self.host / "src"
        try:
            alias.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("directory symlinks unavailable: " + str(exc))
        try:
            self.assert_linked_namespace_stops_without_traversal(alias, outside, marker)
            marker.unlink()
            self.assertFalse(marker.exists())
            # An indeterminate linked ancestor remains blocked even if the
            # external marker is absent: the planner must not traverse it.
            result = adopter.plan(ROOT, self.host, "full")
            self.assertEqual(result["status"], "NAMESPACE_COLLISION")
            self.assertEqual(result["entries"], [])
            self.assertFalse(result["writes"])
        finally:
            alias.unlink()
        self.assertEqual(adopter.plan(ROOT, self.host, "full")["status"],
                         "EXISTING_DESTINATION")
        alias.write_bytes(b"ordinary non-directory")
        self.assertEqual(adopter.plan(ROOT, self.host, "full")["status"],
                         "EXISTING_DESTINATION")

    def test_junction_namespace_ancestor_preserves_owner_stop_signal(self):
        """IA-023-Q03: actual Windows junction, not simulated metadata."""
        if sys.platform != "win32":
            self.skipTest("Windows junction scenario requires Windows")
        import subprocess
        outside = self.root / "external-junction-namespace"
        marker = outside / "governance_branch/libraries/ideas.py"
        marker.parent.mkdir(parents=True)
        marker.write_bytes(b"synthetic junction marker")
        alias = self.host / "src"
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(outside)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        try:
            self.assertTrue(alias.is_junction())
            self.assert_linked_namespace_stops_without_traversal(alias, outside, marker)
        finally:
            alias.rmdir()


    def assert_q04_collision_cli(self, expected):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = adopter.main([str(self.host), "--source", str(ROOT),
                                 "--profile", "full"])
        self.assertEqual(code, 2)
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["status"], "NAMESPACE_COLLISION")
        self.assertFalse(plan["writes"])
        self.assertEqual(plan["entries"], [])
        self.assertIn(expected, plan["markers"])
        return plan

    def test_linked_schema_collision_classification_and_dangling_link(self):
        """IA-023-Q04: preserve collision status without reading the link."""
        from unittest.mock import patch
        relative = "ideas/schema/v1/idea.schema.json"
        path = self.host / relative
        outside = self.root / "external-schema.json"
        before = path.read_bytes()
        outside.write_bytes(before)
        path.unlink()
        try:
            path.symlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("file symlinks unavailable: " + str(exc))
        original = Path.open
        original_stat = Path.stat

        def guard_stat(candidate, *, follow_symlinks=True):
            if (candidate == outside or outside in candidate.parents or
                    path in candidate.parents or (candidate == path and follow_symlinks)):
                self.fail("followed metadata on linked schema")
            return original_stat(candidate, follow_symlinks=follow_symlinks)

        def guard(candidate, *args, **kwargs):
            if candidate in (path, outside):
                self.fail("linked schema opened")
            return original(candidate, *args, **kwargs)

        try:
            with patch.object(Path, "stat", guard_stat), patch.object(Path, "open", guard):
                result = adopter.plan(ROOT, self.host, "full")
                self.assertEqual(result["status"], "NAMESPACE_COLLISION")
                self.assertFalse(result["writes"])
                self.assertEqual(result["entries"], [])
                self.assertIn(relative + " (symlink)", result["markers"])
                self.assert_q04_collision_cli(relative + " (symlink)")
            self.assertEqual(outside.read_bytes(), before)
            outside.unlink()
            with patch.object(Path, "stat", guard_stat), patch.object(Path, "open", guard):
                self.assert_q04_collision_cli(relative + " (symlink)")
            self.assertTrue(path.is_symlink())
            self.assertFalse(outside.exists())
        finally:
            path.unlink()

    def assert_q04_linked_schema_ancestor(self, alias, outside, expected):
        from unittest.mock import patch
        leaf = outside / "idea.schema.json"
        before = leaf.read_bytes()
        original_lstat, original_open = Path.lstat, Path.open
        original_stat = Path.stat

        def guard_stat(candidate, *, follow_symlinks=True):
            if (alias in candidate.parents or candidate == outside or
                    outside in candidate.parents or (candidate == alias and follow_symlinks)):
                self.fail("followed metadata on linked schema ancestor")
            return original_stat(candidate, follow_symlinks=follow_symlinks)

        def guard_lstat(candidate, *args, **kwargs):
            if alias in candidate.parents or candidate == outside or outside in candidate.parents:
                self.fail("inspected descendant of linked schema ancestor")
            return original_lstat(candidate, *args, **kwargs)

        def guard_open(candidate, *args, **kwargs):
            if candidate == alias or alias in candidate.parents or candidate == outside or outside in candidate.parents:
                self.fail("opened linked schema ancestor")
            return original_open(candidate, *args, **kwargs)

        with (patch.object(Path, "lstat", guard_lstat),
              patch.object(Path, "stat", guard_stat),
              patch.object(Path, "open", guard_open)):
            result = adopter.plan(ROOT, self.host, "full")
            self.assertEqual(result["status"], "NAMESPACE_COLLISION")
            self.assertFalse(result["writes"])
            self.assertEqual(result["entries"], [])
            self.assertIn(expected, result["markers"])
            self.assert_q04_collision_cli(expected)
        self.assertEqual(leaf.read_bytes(), before)

    def test_linked_schema_ancestor_collision_without_traversal(self):
        relative = "ideas/schema/v1/idea.schema.json"
        alias = self.host / "ideas/schema/v1"
        outside = self.root / "external-schema-dir"
        alias.rename(outside)
        try:
            alias.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("directory symlinks unavailable: " + str(exc))
        try:
            self.assert_q04_linked_schema_ancestor(alias, outside, relative + " (symlink)")
        finally:
            alias.unlink()

    def test_junction_schema_ancestor_collision_without_traversal(self):
        if sys.platform != "win32":
            self.skipTest("Windows junction scenario requires Windows")
        import subprocess
        relative = "ideas/schema/v1/idea.schema.json"
        alias = self.host / "ideas/schema/v1"
        outside = self.root / "external-junction-schema-dir"
        alias.rename(outside)
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(outside)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        try:
            self.assertTrue(alias.is_junction())
            self.assert_q04_linked_schema_ancestor(
                alias, outside, relative + " (uninspectable reparse path)")
        finally:
            alias.rmdir()

    def test_positive_namespace_marker_not_masked_by_unsafe_schema(self):
        """IA-023-Q04: preserve known collision, retain standalone hard-link refusal."""
        from unittest.mock import patch
        path = self.host / "ideas/schema/v1/idea.schema.json"
        outside = self.root / "external-hardlinked-schema.json"
        before = path.read_bytes()
        outside.write_bytes(before)
        path.unlink()
        try:
            path.hardlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("hard links unavailable: " + str(exc))
        marker = self.host / "governance"
        marker.mkdir()
        original = Path.open

        def guard(candidate, *args, **kwargs):
            if candidate in (path, outside):
                self.fail("unsafe hard-linked schema opened")
            return original(candidate, *args, **kwargs)

        with patch.object(Path, "open", guard):
            self.assert_q04_collision_cli("governance")
            marker.rmdir()
            with self.assertRaises(ValueError):
                adopter.plan(ROOT, self.host, "full")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = adopter.main([str(self.host), "--source", str(ROOT),
                                     "--profile", "full"])
            result = json.loads(output.getvalue())
            self.assertEqual(code, 2)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertFalse(result["writes"])
            self.assertNotIn("entries", result)
        self.assertEqual(outside.read_bytes(), before)
        self.assertEqual(path.read_bytes(), before)

    def test_missing_destination_parent_step_never_resolves_unchecked_suffix(self):
        """IA-023-Q06: reject a missing prefix followed by parent traversal."""
        from unittest.mock import patch
        missing = self.root / "missing"
        alias = self.root / "linked-loop"
        try:
            alias.symlink_to(alias, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("directory symlinks unavailable: " + str(exc))
        original_stat, original_resolve = Path.stat, Path.resolve

        def guard_stat(candidate, *, follow_symlinks=True):
            if alias in candidate.parents or candidate == alias or (
                    missing in candidate.parents and ".." in candidate.parts):
                self.fail("inspected unchecked destination suffix")
            return original_stat(candidate, follow_symlinks=follow_symlinks)

        def guard_resolve(candidate, *args, **kwargs):
            if candidate == missing or missing in candidate.parents:
                self.fail("resolved unchecked missing destination")
            return original_resolve(candidate, *args, **kwargs)

        try:
            for destination in (missing / ".." / self.host.name,
                                missing / "nested" / ".." / ".." / alias.name):
                with self.subTest(destination=destination):
                    with (patch.object(Path, "stat", guard_stat),
                          patch.object(Path, "resolve", guard_resolve)):
                        with self.assertRaisesRegex(ValueError, "parent traversal after missing"):
                            adopter.plan(ROOT, destination, "full")
                        output = io.StringIO()
                        with contextlib.redirect_stdout(output):
                            code = adopter.main([str(destination), "--source", str(ROOT),
                                                 "--profile", "full"])
                        result = json.loads(output.getvalue())
                        self.assertEqual(code, 2)
                        self.assertEqual(result["status"], "BLOCKED")
                        self.assertFalse(result["writes"])
                        self.assertNotIn("entries", result)
            self.assertFalse(missing.exists())
            self.assertTrue(alias.is_symlink())
        finally:
            alias.unlink()

    def test_missing_destination_safe_parent_step_and_existing_alias(self):
        from unittest.mock import patch
        absent = self.host / ".." / "absent" / "nested"
        original = Path.resolve

        def guard(candidate, *args, **kwargs):
            if candidate == absent:
                self.fail("ordinary missing destination needlessly resolved")
            return original(candidate, *args, **kwargs)

        with patch.object(Path, "resolve", guard):
            result = adopter.plan(ROOT, absent, "full")
        self.assertEqual(result["status"], "NEW_DESTINATION")
        self.assertFalse(result["writes"])
        self.assertEqual(len(result["entries"]), 35)
        self.assertTrue(all(entry["action"] == "ADD" for entry in result["entries"]))
        self.assertFalse((self.root / "absent").exists())
        with self.assertRaisesRegex(ValueError, "source and host destination may not be the same"):
            adopter.plan(ROOT, ROOT / "tools" / "..", "full")



    def test_rt004_duplicate_namespace_key_blocks_adoption(self):
        schema = self.host / "ideas/schema/v1/idea.schema.json"
        raw = b'{"required":["uid"],"required":["id"]}'
        schema.write_bytes(raw)
        result = adopter.plan(ROOT, self.host, "full")
        self.assertEqual(schema.read_bytes(), raw)
        self.assertFalse(result["writes"])
        self.assertEqual(result["status"], "NAMESPACE_COLLISION")
        self.assertEqual(result["entries"], [])

    def test_rt040_auto_profile_wrong_case_optional_roots_block(self):
        source = self.manifest_fixture()
        for name in ("tools", "tests"):
            temporary = source / (name + "-temporary")
            (source / name).rename(temporary)
            temporary.rename(source / name.upper())
        self.assert_manifest_blocked(source, profile="auto")

    def test_rt041_nested_source_and_destination_block(self):
        source = self.manifest_fixture()
        nested = source / "docs" / "nested-destination"
        before = (source / adopter.MANIFEST).read_bytes()
        for destination in (nested, source.parent):
            with self.subTest(destination=destination):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = adopter.main([str(destination), "--source", str(source),
                                         "--profile", "full"])
                result = json.loads(output.getvalue())
                self.assertFalse(result["writes"])
                self.assertEqual(code, 2)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertNotIn("entries", result)
        self.assertFalse(nested.exists())
        self.assertEqual((source / adopter.MANIFEST).read_bytes(), before)
        sibling = self.root / "safe-sibling"
        self.assertEqual(adopter.plan(source, sibling, "full")["status"],
                         "NEW_DESTINATION")
        self.assertFalse(sibling.exists())

    def test_rt044_uppercase_external_digest_pin(self):
        pin = hashlib.sha256((ROOT / adopter.MANIFEST).read_bytes()).hexdigest()
        lower = adopter.verified_candidates(ROOT, "full", pin)
        upper = adopter.verified_candidates(ROOT, "full", pin.upper())
        self.assertEqual(lower, upper)
        self.assertEqual(len(upper), 35)


    def test_rt040_explicit_profiles_wrong_case_optional_roots_block(self):
        source = self.manifest_fixture()
        for name in ("tools", "tests"):
            temporary = source / (name + "-temporary")
            (source / name).rename(temporary)
            temporary.rename(source / name.upper())
        for profile in ("basic", "tools"):
            with self.subTest(profile=profile):
                self.assert_manifest_blocked(source, profile=profile)

    def test_028_planner_help_explains_profiles_without_writes(self):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, "-B", str(ROOT / "tools/adopter.py"),
                                 "--help"], capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("Read-only plan", "Basic 25", "Tools 28", "Full 35"):
            self.assertIn(text, " ".join(result.stdout.split()))
        self.assertEqual(result.stderr, "")


    def test_031_schema_less_legacy_catalog_preserves_custom_views_and_records(self):
        # Synthetic catalog-only shape observed in adopter census; no actual host
        # record text, private data, license grant or live migration.
        for section, kind in (("ideas", "idea"), ("features", "feature")):
            (self.host / section / "schema/v1" / (kind + ".schema.json")).unlink()
            (self.host / section / "INDEX.md").write_bytes(
                ("# Custom " + section + " navigation\n").encode("utf-8"))
        self.put("ideas", self.example("idea"))
        feature = self.example("feature")
        feature["idea_ids"] = ["IDEA-000001"]
        self.put("features", feature)
        (self.host / "README.md").write_bytes(b"# Host-owned catalog\n")
        (self.host / "owner.txt").write_bytes(b"preserve local material\n")
        def snapshot():
            return {p.relative_to(self.host).as_posix(): p.read_bytes()
                    for p in self.host.rglob("*") if p.is_file()}
        before = snapshot()
        plan = adopter.plan(ROOT, self.host, "basic")
        self.assertFalse(plan["writes"])
        self.assertEqual(snapshot(), before)
        actions = {row["path"]: row["action"] for row in plan["entries"]}
        for section, kind in (("ideas", "idea"), ("features", "feature")):
            self.assertEqual(actions[f"{section}/INDEX.md"], "KEEP_HOST")
            self.assertEqual(actions[f"{section}/schema/v1/{kind}.schema.json"], "ADD")
        self.assertEqual(actions["README.md"], "REVIEW_LOCAL_DIFFERENCE")
        self.assertEqual(actions[adopter.MANIFEST], "ADD")
        # Explicit fixture-only copy of absent paths; never a general upgrader.
        for path, action in actions.items():
            if action == "ADD":
                dest = self.host / path
                self.assertFalse(dest.exists())
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((ROOT / path).read_bytes())
        for path, raw in before.items():
            self.assertEqual((self.host / path).read_bytes(), raw)
        self.assertEqual(library.validate(self.host)[0], [])
        preserved = snapshot()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(library.run(self.host, "check"), 1)
        self.assertIn("stale or missing", output.getvalue())
        self.assertEqual(snapshot(), preserved)
        for section in ("ideas", "features"):
            (self.host / section / "LEGACY-INDEX.md").write_bytes(
                before[f"{section}/INDEX.md"])
        # Authorized derived-index regeneration only after preserving custom views.
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(library.run(self.host, "check"), 0)
        for path, raw in before.items():
            if path.endswith("/INDEX.md"):
                self.assertEqual((self.host / path.replace("INDEX.md", "LEGACY-INDEX.md")).read_bytes(), raw)
            else:
                self.assertEqual((self.host / path).read_bytes(), raw)
        stable = snapshot()
        repeat = adopter.plan(ROOT, self.host, "basic")
        self.assertEqual(repeat["writes"], False)
        self.assertEqual(snapshot(), stable)
        repeated = {row["path"]: row["action"] for row in repeat["entries"]}
        self.assertEqual(repeated[adopter.MANIFEST], "SAME")
        self.assertEqual(repeated["README.md"], "REVIEW_LOCAL_DIFFERENCE")
        self.assertNotIn("ADD", repeated.values())
        self.assertEqual(library.run(self.host, "build"), 0)
        self.assertEqual(snapshot(), stable)


if __name__ == "__main__":
    unittest.main()
