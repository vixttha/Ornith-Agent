"""Offline tests for hardware optimizer CLI, file-backed lock, and POSIX stubs."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tools.coord_lock import file_lock_acquire, file_lock_release
from tools.hardware_optimizer import main as optimizer_main

ROOT = Path(__file__).resolve().parent.parent


def _find_bash() -> str:
    """Find a working bash binary (preferring Git Bash over the WindowsApps WSL stub)."""
    candidates: list[str] = []
    if os.name == "nt":
        for root_env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = os.environ.get(root_env)
            if base:
                candidates.append(str(Path(base) / "Git" / "bin" / "bash.exe"))
                candidates.append(str(Path(base) / "Git" / "usr" / "bin" / "bash.exe"))
    found = shutil.which("bash")
    if found and "windowsapps" not in found.lower():
        candidates.append(found)
    for cand in candidates:
        if Path(cand).is_file():
            return cand
    if found:
        return found
    raise AssertionError("No bash executable found to syntax-check POSIX launchers")


class CliAndWrappersTests(unittest.TestCase):
    def test_optimizer_cli_json_and_markdown(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = optimizer_main([
                "--cpu-cores", "8",
                "--ram-gb", "32",
                "--vram-gb", "6",
                "--gpu-vendor", "nvidia",
                "--gpu-name", "GTX 1660 SUPER",
                "--os", "windows",
                "--format", "json",
            ])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["recommended_profile"]["num_ctx"], 16384)
        self.assertEqual(data["recommended_profile"]["placement_mode"], "hybrid")
        self.assertEqual(len(data["compatibility_matrix"]), 4)

        md_buf = io.StringIO()
        with redirect_stdout(md_buf):
            rc2 = optimizer_main([
                "--cpu-cores", "8",
                "--ram-gb", "32",
                "--vram-gb", "6",
                "--gpu-vendor", "nvidia",
                "--os", "linux",
                "--model", "ornith-1.5:35b",
            ])
        self.assertEqual(rc2, 0)
        self.assertIn("Recommended Profile: `ornith-1.5:35b`", md_buf.getvalue())

    def test_file_backed_lock_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = str(Path(tmp) / "ornith.lock.json")
            d1 = file_lock_acquire(lock_path, "codex", "ornith-local:9b", now=100.0)
            self.assertTrue(d1.granted)
            self.assertTrue(Path(lock_path).is_file())

            busy = file_lock_acquire(lock_path, "hermes", "ornith-hermes:9b", now=120.0)
            self.assertFalse(busy.granted)

            wrong = file_lock_release(lock_path, "hermes")
            self.assertFalse(wrong.granted)
            self.assertTrue(Path(lock_path).is_file())

            stale = file_lock_acquire(lock_path, "hermes", "ornith-hermes:9b", now=500.0, ttl_seconds=300.0)
            self.assertTrue(stale.granted)
            self.assertEqual(stale.reason, "RECLAIMED_STALE")

            rel = file_lock_release(lock_path, "hermes")
            self.assertTrue(rel.granted)
            self.assertFalse(Path(lock_path).exists())

    def test_posix_launchers_syntax_and_guardrails(self) -> None:
        bash = _find_bash()
        for script in ("ornith-codex.sh", "ornith-claude.sh"):
            path = ROOT / script
            self.assertTrue(path.is_file())
            res = subprocess.run([bash, "-n", str(path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

        claude_sh = (ROOT / "ornith-claude.sh").read_text(encoding="utf-8")
        self.assertIn("http://127.0.0.1:11434", claude_sh)
        self.assertIn('ANTHROPIC_API_KEY=""', claude_sh)
        self.assertIn("--bare", claude_sh)
        self.assertIn("--strict-mcp-config", claude_sh)


if __name__ == "__main__":
    unittest.main()
