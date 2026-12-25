"""Ordinary structural checks; not behavioral or adopter qualification."""
import json
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PROTECTED = {
    "tools/audit.py": "19b16c2c4e2a0d5122c455aaebfe230e91292f00",
    "tools/scan.py": "3d4f8d69e474faf1aac1c4eb61f76ef137d58746",
    "tools/stack.py": "e9efa63ecbd97d0ccd4be8b6c3bcd7d0a950098e",
    "tools/language_profiles.py": "4e9075322effa437f980388ecd7197466e9b410e",
    "tools/test_audit.py": "3c2a679571089203951c2466da78e540a5489037",
    "tools/test_stack.py": "8e0d76207e267e2c2ce5209488bbaed31af2c69d",
    "registry.example.json": "bc2f20717097dd94e49d3650358994e2565599b8"
}
def blob(path):
    # Git's committed bytes are authoritative; Windows checkout may convert LF to CRLF.
    entry = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-tree", "HEAD", "--", path], text=True).strip()
    meta, name = entry.split("\t", 1)
    mode, kind, sha = meta.split()
    if name != path or mode != "100644" or kind != "blob":
        raise AssertionError(f"Unexpected committed entry: {entry}")
    return sha

class FoundationTests(unittest.TestCase):
    def test_historical_engine_and_notices(self):
        for path, expected in PROTECTED.items():
            with self.subTest(path=path):
                self.assertEqual(blob(path), expected)
        self.assertEqual(blob("LICENSES/MIT-v0.0.3.txt"), "3a31b6b1dcedea9bb0ca27243d3d7b0cb504a4f5")
        self.assertEqual(blob("LICENSE"), "90abd0e6c64a135f42451762337a397bf27f4862")
        self.assertIn("pending publication approval", (ROOT / "NOTICE.md").read_text(encoding="utf-8"))

    def test_example_is_not_a_live_installation(self):
        m = json.loads((ROOT / "install-manifest.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(m), {"schema_version", "example_only", "package", "package_version",
            "source_repository", "source_commit", "target_repository", "product_branch",
            "target_baseline_sha", "install_branch", "package_files"})
        self.assertEqual(m["schema_version"], 1)
        self.assertIs(m["example_only"], True)
        self.assertEqual(m["package"], "Code-Stack")
        self.assertEqual(m["install_branch"], "Code-Stack")
        self.assertEqual(m["package_version"], (ROOT / "VERSION").read_text().strip())
        for key in ("source_commit", "target_repository", "product_branch", "target_baseline_sha"):
            self.assertIsNone(m[key])
        self.assertEqual(m["package_files"], {})
        self.assertFalse((ROOT / "install-manifest.json").exists())
        self.assertEqual({p.name for p in (ROOT / "state").iterdir()}, {"README.md"})

    def test_contract_entry_and_skill_links(self):
        skill = ROOT / "skills/code-stack/SKILL.md"
        text = skill.read_text(encoding="utf-8")
        header = text.split("---", 2)[1]
        self.assertRegex(header, r"(?m)^name: code-stack$")
        self.assertRegex(header, r"(?m)^description: .{1,1024}$")
        self.assertEqual(list((ROOT / "skills").glob("*/SKILL.md")), [skill])
        for doc in ("README.md", "AGENTS.md", "STACK.md", "STACK_MEMORY.md",
                    "WORKFLOW.md", "LIFECYCLE.md", "state/README.md",
                    "skills/code-stack/SKILL.md", "AUDIT.md", "PROPOSAL.md",
                    "MIGRATION.md", "SCOPE.md", "NOTICE.md"):
            path = ROOT / doc
            content = path.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^)]+)\)", content):
                if target.startswith(("https://", "http://", "#")):
                    continue
                local = (path.parent / target.split("#", 1)[0]).resolve()
                with self.subTest(doc=doc, target=target):
                    self.assertTrue(local.is_relative_to(ROOT))
                    self.assertTrue(local.exists())
        entry = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Head → Worker → Validate → Internal Auditor → Head", entry)
        self.assertIn("Read-only by default", entry)

if __name__ == "__main__":
    unittest.main()
