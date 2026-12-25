import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import folder
import stack


class FolderReview(unittest.TestCase):
    def test_git_parity_and_freshness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "Cargo.toml").write_text('[package]\nname="demo"\nversion="1.0.0"\n')
            (root / "main.rs").write_text("fn main() {}")
            (root / "tool.py").write_text("import bpy\nraise RuntimeError()")
            (root / "package.json").write_text('{"dependencies":{"react":"18.0.0"}}')
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/test.yml").write_text("on: push")
            with patch.object(subprocess, "check_output", side_effect=AssertionError):
                outputs = folder.review(root)
            self.assertFalse((root / ".git").exists())
            receipt = json.loads(outputs["receipt.json"])
            local = json.loads(outputs["code-stack.json"])
            self.assertIsNone(receipt["source_commit"])
            self.assertEqual(receipt["folder_sha256"], folder.snapshot(root)[0])
            for name, digest in receipt["outputs_sha256"].items():
                self.assertEqual(digest, hashlib.sha256(outputs[name].encode()).hexdigest())
            for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "Fixture"]):
                subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=Test",
                                "-c", "user.email=test@example.org", *args], cwd=root, check=True)
            git = stack.build_registry(root, "HEAD", root.name, None, {}, [])
            for key in ("inventory", "components", "ci_definitions", "tooling", "catalog"):
                self.assertEqual(local[key], git[key])
            for key in ("recommendations", "technology_discovery", "component_intelligence"):
                self.assertTrue(local[key])
                self.assertEqual(len(local[key]), len(git[key]))
            self.assertEqual(folder.review(root), outputs)
            (root / "Cargo.toml").write_text("[workspace]")
            self.assertNotEqual(receipt["folder_sha256"], folder.snapshot(root)[0])

    def test_private_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ("blackboard", ".bnai", "private", "sources", "target"):
                (root / name).mkdir()
                (root / name / "secret.py").touch()
            with self.assertRaises(ValueError):
                folder.snapshot(root)


if __name__ == "__main__":
    unittest.main()
