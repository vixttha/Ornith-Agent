"""Offline unit tests for the automated Windows live verification pipeline."""

from __future__ import annotations

import unittest
from pathlib import Path

from scripts.reconcile_live_results import reconcile

ROOT = Path(__file__).resolve().parent.parent


def _make_sample_results(*, mode: str = "live_local", dispositions: dict[int, str] | None = None) -> dict:
    disps = dispositions or {n: "verified_workaround" for n in range(1, 11)}
    return {
        "schema_version": 1,
        "mode": mode,
        "source_commit": "c3a7987404e690dd314ec65b2da4dd889088dc4b",
        "issues": [
            {
                "issue": n,
                "title": f"Issue #{n}",
                "status": "pass",
                "disposition": disps[n],
                "detail": "Redacted path C:\\Users\\<REDACTED>\\project",
                "elapsed_ms": 10,
            }
            for n in range(1, 11)
        ],
    }


class LivePipelineTests(unittest.TestCase):
    def test_verify_script_exists_and_pins_loopback(self) -> None:
        ps1 = (ROOT / "scripts" / "verify_windows_live.ps1").read_text(encoding="utf-8")
        self.assertIn("http://127.0.0.1:11434", ps1)
        self.assertIn("Protect-RedactedText", ps1)
        self.assertIn("evidence-receipt.json", ps1)
        self.assertIn("Lydite-Test-Vault", ps1)
        self.assertIn("Veraphify", ps1)

    def test_dry_run_is_never_accepted_for_v002_release(self) -> None:
        res = reconcile(_make_sample_results(mode="dry_run"))
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertEqual(res["status"], "NOT_READY_FOR_V0_0_2")
        self.assertTrue(any("dry_run" in err for err in res["errors"]))

    def test_unredacted_windows_path_rejected(self) -> None:
        data = _make_sample_results()
        data["issues"][0]["detail"] = "Read failed at " + "C:\\" + "Users\\alice\\secret.txt"
        res = reconcile(data)
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertTrue(any("windows_user_path" in err for err in res["errors"]))

    def test_pending_and_unresolved_issues_block_v002(self) -> None:
        disps = {n: "fixed" for n in range(1, 11)}
        disps[2] = "documented_upstream_blocker"
        disps[5] = "pending_live_run"
        disps[3] = "unresolved_failure"
        res = reconcile(_make_sample_results(dispositions=disps))
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertEqual(res["pending_issues"], [5])
        self.assertEqual(res["unresolved_issues"], [3])

    def test_complete_redacted_live_results_pass(self) -> None:
        disps = {n: "verified_workaround" for n in range(1, 11)}
        disps[1] = "fixed"
        disps[2] = "documented_upstream_blocker"
        disps[9] = "documented_upstream_blocker"
        res = reconcile(_make_sample_results(dispositions=disps))
        self.assertTrue(res["ready_for_v0_0_2"])
        self.assertEqual(res["status"], "READY_FOR_V0_0_2")
        self.assertEqual(res["errors"], [])


if __name__ == "__main__":
    unittest.main()
