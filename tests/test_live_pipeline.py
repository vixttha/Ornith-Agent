"""Offline unit and regression tests for the Windows live verification pipeline."""

from __future__ import annotations

import unittest
from pathlib import Path

from scripts.reconcile_live_results import reconcile

ROOT = Path(__file__).resolve().parent.parent


def _make_sample_results(
    *,
    mode: str = "live_local",
    source_commit: str = "c3a7987404e690dd314ec65b2da4dd889088dc4b",
    dispositions: dict[int, str] | None = None,
) -> dict:
    disps = dispositions or {n: "verified_workaround" for n in range(1, 11)}
    return {
        "schema_version": 2,
        "mode": mode,
        "source_commit": source_commit,
        "sequential_execution": True,
        "issues": [
            {
                "issue": n,
                "title": f"Issue #{n}",
                "status": "blocked" if disps[n] == "documented_upstream_blocker" else "pass",
                "disposition": disps[n],
                "evidence_kind": "runtime_verified",
                "exit_code": 0,
                "timed_out": False,
                "detail": "Redacted path C:\\Users\\<REDACTED>\\project",
                "elapsed_ms": 10,
            }
            for n in range(1, 11)
        ],
    }


class LivePipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ps1 = (ROOT / "scripts" / "verify_windows_live.ps1").read_text(encoding="utf-8")

    def test_verify_script_pins_loopback_redaction_and_receipts(self) -> None:
        self.assertIn("http://127.0.0.1:11434", self.ps1)
        self.assertIn("Protect-RedactedText", self.ps1)
        self.assertIn("evidence-receipt.json", self.ps1)
        self.assertIn("Lydite-Test-Vault", self.ps1)
        self.assertIn("Veraphify", self.ps1)

    def test_verify_script_implements_all_defect_fixes(self) -> None:
        # GPU detection with nvidia-smi path + WMI fallback
        self.assertIn("ConvertFrom-NvidiaSmiOutput", self.ps1)
        self.assertIn("Win32_VideoController", self.ps1)
        # Repo root resolution independent of working directory
        self.assertIn("Resolve-RepoRoot", self.ps1)
        # Proper Windows argument quoting and batch invocation for .cmd scripts
        self.assertIn("Format-WindowsArgument", self.ps1)
        self.assertIn("/d /s /c", self.ps1)
        # #1 uses stdin '-' so prompt is never split into unexpected args like input.txt
        self.assertIn("@('exec', '--skip-git-repo-check', '-')", self.ps1)
        # #3 uses System.Diagnostics.Process + process-tree kill on timeout
        self.assertIn("System.Diagnostics.Process", self.ps1)
        self.assertIn("Stop-ProcessTree", self.ps1)
        self.assertIn("/T /F /PID", self.ps1)
        # Progress reporting + sequential contention prevention + persistence snapshot
        self.assertIn("Write-ProgressStep", self.ps1)
        self.assertIn("Get-OllamaContentionReport", self.ps1)
        self.assertIn("Ensure-ModelSlotAvailable", self.ps1)
        self.assertIn("OrnithAgentLocalModelVerify", self.ps1)
        self.assertIn("Get-PersistenceSnapshot", self.ps1)

    def test_dry_run_is_never_accepted_for_v002_release(self) -> None:
        res = reconcile(_make_sample_results(mode="dry_run"))
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertEqual(res["status"], "NOT_READY_FOR_V0_0_2")
        self.assertTrue(any("dry_run" in err for err in res["errors"]))

    def test_unknown_source_commit_rejected_in_live_mode(self) -> None:
        res = reconcile(_make_sample_results(source_commit="unknown"))
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertTrue(any("source_commit" in err for err in res["errors"]))

    def test_unredacted_windows_path_rejected(self) -> None:
        data = _make_sample_results()
        data["issues"][0]["detail"] = "Read failed at " + "C:\\" + "Users\\alice\\secret.txt"
        res = reconcile(data)
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertTrue(any("windows_user_path" in err for err in res["errors"]))

    def test_config_only_and_env_only_cannot_pass_issues_6_and_7(self) -> None:
        data = _make_sample_results()
        data["issues"][5]["evidence_kind"] = "config_only"
        data["issues"][6]["evidence_kind"] = "env_only"
        res = reconcile(data)
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertTrue(any("#6" in err and "config_only" in err for err in res["errors"]))
        self.assertTrue(any("#7" in err and "env_only" in err for err in res["errors"]))

    def test_mlx_reproduced_without_attribution_cannot_claim_upstream_blocker(self) -> None:
        disps = {n: "verified_workaround" for n in range(1, 11)}
        disps[9] = "documented_upstream_blocker"
        data = _make_sample_results(dispositions=disps)
        data["issues"][8]["evidence_kind"] = "runtime_reproduced"
        res = reconcile(data)
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertTrue(any("#9" in err and "upstream attribution" in err for err in res["errors"]))

    def test_timed_out_or_missing_exit_code_rejected(self) -> None:
        data = _make_sample_results()
        data["issues"][2]["timed_out"] = True
        data["issues"][9]["exit_code"] = None
        res = reconcile(data)
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertTrue(any("#3" in err and "timed_out=True" in err for err in res["errors"]))
        self.assertTrue(any("#10" in err and "exit_code" in err for err in res["errors"]))

    def test_not_implemented_and_manual_required_block_v002(self) -> None:
        data = _make_sample_results()
        data["issues"][3]["evidence_kind"] = "not_implemented"
        data["issues"][4]["evidence_kind"] = "manual_required"
        res = reconcile(data)
        self.assertFalse(res["ready_for_v0_0_2"])
        self.assertTrue(any("#4" in err for err in res["errors"]))
        self.assertTrue(any("#5" in err for err in res["errors"]))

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
