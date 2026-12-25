"""Portable archive checks on disposable, committed Git trees."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_archive import verify
from hq_data import GitTree, clean_git_environment


class ArchiveTests(unittest.TestCase):
    def fixture(self, index, extra=None):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        env = clean_git_environment()
        def git(*args):
            subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)
        files = {"versions/index.json": json.dumps(index).encode(), **(extra or {})}
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        git("init", "-q")
        git("config", "core.autocrlf", "false")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        return GitTree(root)

    def test_empty_archive(self):
        self.assertEqual(verify(self.fixture({"schema_version": 1, "records": []})), (0, 0))

    def record(self):
        files = {"README.md": b"# Demo\n", "CHANGELOG.md": b"# Changes\n"}
        rec = {"version": "v0.0.1", "status": "accepted", "target_commit": "a"*40,
               "files": {name: sha256(body).hexdigest() for name, body in files.items()}}
        return rec, {"versions/v0.0.1/"+name: body for name, body in files.items()}

    def test_valid_and_changed_bytes(self):
        rec, files = self.record()
        index = {"schema_version": 1, "records": [rec]}
        self.assertEqual(verify(self.fixture(index, files)), (1, 2))
        files["versions/v0.0.1/README.md"] = b"changed"
        with self.assertRaisesRegex(ValueError, "archived bytes differ"):
            verify(self.fixture(index, files))

    def test_reject_unindexed_duplicate_and_traversal(self):
        rec, files = self.record()
        with self.assertRaisesRegex(ValueError, "inventory mismatch"):
            verify(self.fixture({"schema_version": 1, "records": [rec]}, {**files, "versions/extra": b"x"}))
        with self.assertRaisesRegex(ValueError, "duplicate archive version"):
            verify(self.fixture({"schema_version": 1, "records": [rec, rec]}, files))
        rec["files"]["../escape"] = "0"*64
        with self.assertRaisesRegex(ValueError, "invalid archive file path"):
            verify(self.fixture({"schema_version": 1, "records": [rec]}, files))

    def test_publication_requires_commit(self):
        rec, files = self.record()
        rec["status"] = "published"
        with self.assertRaisesRegex(ValueError, "invalid publication_commit"):
            verify(self.fixture({"schema_version": 1, "records": [rec]}, files))


if __name__ == "__main__":
    unittest.main()
