"""Deterministic offline unit tests covering v0.0.3 through v0.1.0 modules."""

from __future__ import annotations

import unittest
from pathlib import Path

from tools.agent_adapters import AGENT_ADAPTERS, validate_adapter
from tools.bnai_manifest import BNAI_COMPONENTS, validate_bnai_activation
from tools.coord_lock import LockState, acquire_slot, release_slot
from tools.hardware_optimizer import (
    HardwareInsufficientError,
    HardwareSpec,
    ThermalLimitError,
    benchmark_summary,
    check_thermal_safety,
    optimize_profile,
)
from tools.model_catalog import MODEL_CATALOG, compatibility_matrix
from tools.platform_support import detect_platform_tier, launcher_filename
from tools.registry import BudgetExceededError
from tools.release_readiness import evaluate_release_readiness

ROOT = Path(__file__).resolve().parent.parent


class RoadmapModulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ref_hw = HardwareSpec(
            cpu_cores=8,
            ram_gb=32.0,
            vram_gb=6.0,
            gpu_vendor="nvidia",
            gpu_name="NVIDIA GeForce GTX 1660 SUPER",
            os_name="windows",
        )
        self.model_9b = MODEL_CATALOG[0]
        self.model_35b = MODEL_CATALOG[1]
        self.model_397b = MODEL_CATALOG[3]

    # v0.0.3 — Hardware optimizer & thermal gate
    def test_optimizer_reference_9b_profile(self) -> None:
        profile = optimize_profile(self.ref_hw, self.model_9b)
        self.assertEqual(profile.placement_mode, "hybrid")
        self.assertEqual(profile.num_ctx, 16384)
        self.assertEqual(profile.num_thread, 8)
        self.assertEqual(profile.kv_cache_type, "q8_0")
        self.assertEqual(profile.support_tier, "Tier 1 (verified)")
        self.assertTrue(profile.flash_attention)

    def test_optimizer_moe_35b_limits_context_and_warns(self) -> None:
        profile = optimize_profile(self.ref_hw, self.model_35b)
        self.assertEqual(profile.num_ctx, 8192)
        self.assertEqual(profile.num_batch, 128)
        self.assertTrue(profile.warnings)

    def test_optimizer_rejects_oversized_model_and_overtemp(self) -> None:
        with self.assertRaises(HardwareInsufficientError):
            optimize_profile(self.ref_hw, self.model_397b)
        hot = HardwareSpec(**{**self.ref_hw.__dict__, "thermal_c": 86.0})
        self.assertEqual(check_thermal_safety(hot)[0], False)
        with self.assertRaises(ThermalLimitError):
            optimize_profile(hot, self.model_9b)
        self.assertEqual(check_thermal_safety(self.ref_hw), (True, "SKIPPED_NO_SENSOR"))

    def test_benchmark_summary_separates_cold_start_and_steady_state(self) -> None:
        summary = benchmark_summary([48, 48, 48], [11_940_000_000, 4_567_000_000, 4_563_000_000])
        self.assertAlmostEqual(summary["first_run_tps"], 4.02, places=2)
        self.assertEqual(len(summary["steady_state_tps"]), 2)
        self.assertGreater(summary["median_tps"], 10.0)

    # v0.0.4 — Model catalog compatibility
    def test_model_compatibility_matrix(self) -> None:
        matrix = {row["model"]: row["status"] for row in compatibility_matrix(self.ref_hw)}
        self.assertEqual(matrix["ornith-1.5:9b"], "compatible_hybrid")
        self.assertEqual(matrix["ornith-1.5:35b"], "conditional")
        self.assertEqual(matrix["ornith-1.5:122b"], "insufficient_memory")
        self.assertEqual(matrix["ornith-1.5:397b"], "insufficient_memory")

    # v0.0.5 — Agent adapters
    def test_all_agent_adapters_pass_strict_validation(self) -> None:
        self.assertEqual(set(AGENT_ADAPTERS), {"codex", "claude", "hermes", "opencode"})
        for adapter in AGENT_ADAPTERS.values():
            self.assertEqual(validate_adapter(adapter), [])
        self.assertEqual(AGENT_ADAPTERS["opencode"].support_tier, "Tier 3 (experimental)")

    # v0.0.6 — Cross-platform support tiers & launcher names
    def test_platform_tiers_and_launchers(self) -> None:
        self.assertEqual(detect_platform_tier("windows", "amd64", "nvidia"), "Tier 1 (verified)")
        self.assertEqual(detect_platform_tier("darwin", "arm64", "apple"), "Tier 2 (best-effort)")
        self.assertEqual(detect_platform_tier("linux", "x86_64", "nvidia"), "Tier 2 (best-effort)")
        self.assertEqual(launcher_filename("windows", "codex"), "ornith-codex.cmd")
        self.assertEqual(launcher_filename("macos", "codex"), "ornith-codex.sh")
        self.assertEqual(launcher_filename("linux", "claude"), "ornith-claude.sh")

    # v0.0.7 — BNAI manifest & opt-in budget gate
    def test_bnai_manifest_defaults_and_budget_gate(self) -> None:
        for comp in BNAI_COMPONENTS.values():
            self.assertFalse(comp.runtime_activation_default)
            self.assertEqual(comp.repo_branch_status, "installed")
            self.assertIsNotNone(comp.branch_name)
        ok = validate_bnai_activation("codex", ["provenistem", "arch", "code_stack", "readme_hq"], extra_schema_tokens=300)
        self.assertEqual(ok["status"], "PASS")
        with self.assertRaises(ValueError):
            validate_bnai_activation("codex", ["nonexistent_bnai"], extra_schema_tokens=100)
        with self.assertRaises(BudgetExceededError):
            validate_bnai_activation("codex", ["provenistem"], extra_schema_tokens=900)

    # v0.0.8 — External coordination lock
    def test_coord_lock_prevents_concurrent_reload_and_reclaims_stale(self) -> None:
        d1 = acquire_slot(LockState(), "codex", "ornith-local:9b", now=100.0)
        self.assertTrue(d1.granted)
        self.assertEqual(d1.reason, "ACQUIRED")

        blocked = acquire_slot(d1.state, "hermes", "ornith-hermes:9b", now=150.0)
        self.assertFalse(blocked.granted)
        self.assertIn("BUSY_HELD_BY_CODEX", blocked.reason)

        wrong_release = release_slot(d1.state, "hermes")
        self.assertFalse(wrong_release.granted)

        reclaimed = acquire_slot(d1.state, "hermes", "ornith-hermes:9b", now=500.0, ttl_seconds=300.0)
        self.assertTrue(reclaimed.granted)
        self.assertEqual(reclaimed.reason, "RECLAIMED_STALE")

        released = release_slot(reclaimed.state, "hermes")
        self.assertTrue(released.granted)
        self.assertEqual(released.reason, "RELEASED")

    # v0.0.9 / v0.1.0 — Release readiness
    def test_release_readiness_refuses_public_v010_without_live_gates(self) -> None:
        rc = evaluate_release_readiness(ROOT, offline_checks_passed=True)
        self.assertEqual(rc["status"], "READY_FOR_OFFLINE_RC")
        self.assertTrue(rc["offline_ready"])
        self.assertFalse(rc["public_v0_1_0_ready"])
        self.assertEqual(rc["pending_owner_gates"], ["live_windows_gate_verified"])

        pub = evaluate_release_readiness(
            ROOT,
            offline_checks_passed=True,
            live_windows_gate_verified=True,
            license_v0_1_0_decision_recorded=True,
        )
        self.assertEqual(pub["status"], "READY_FOR_PUBLIC_V0_1_0")
        self.assertTrue(pub["public_v0_1_0_ready"])


if __name__ == "__main__":
    unittest.main()
