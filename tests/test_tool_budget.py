"""Offline unit tests for opt-in tool discovery and prompt budgets (#8)."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from tools.measure_budget import build_report
from tools.registry import (
    BUDGET_FRACTION,
    CLIENT_PROFILES,
    BudgetExceededError,
    ToolPolicyError,
    select_tools,
)

ROOT = Path(__file__).resolve().parent.parent


class ToolBudgetTests(unittest.TestCase):
    def test_lean_default_exposes_no_schemas_and_stays_under_budget(self) -> None:
        for name in ("codex", "claude", "hermes"):
            result = select_tools(name, ())
            self.assertEqual(result.schemas, ())
            self.assertEqual(result.schema_tokens, 0)
            self.assertLess(result.total_tokens, result.budget_limit)
            self.assertEqual(
                result.budget_limit,
                int(CLIENT_PROFILES[name].context_window * BUDGET_FRACTION),
            )

    def test_opt_in_exposes_only_requested_schemas(self) -> None:
        result = select_tools("codex", ["read_excerpt"])
        names = [schema["name"] for schema in result.schemas]
        self.assertEqual(names, ["read_excerpt"])
        self.assertGreater(result.schema_tokens, 0)
        self.assertLess(result.total_tokens, result.budget_limit)

    def test_duplicate_requests_are_deduplicated(self) -> None:
        result = select_tools("codex", ["read_excerpt", "read_excerpt"])
        self.assertEqual([s["name"] for s in result.schemas], ["read_excerpt"])

    def test_unknown_tool_rejected(self) -> None:
        with self.assertRaises(ToolPolicyError):
            select_tools("codex", ["nonexistent_tool"])

    def test_disallowed_integration_rejected_fail_closed(self) -> None:
        with self.assertRaises(ToolPolicyError):
            select_tools("codex", ["plugin_op_01"])
        with self.assertRaises(ToolPolicyError):
            select_tools("codex", ["symbol_search"])
        with self.assertRaises(ToolPolicyError):
            select_tools("hermes", ["plugin_op_01"])

    def test_budget_exceeded_rejected(self) -> None:
        # Codex has 896 tokens headroom (3200 base vs 4096 ceiling);
        # loading all allowed integrations at once should exceed or stay tested cleanly.
        from unittest.mock import patch
        from tools import registry

        tight_profile = registry.ClientProfile(
            name="codex",
            context_window=16384,
            base_prompt_tokens=4050,
            allowed_integrations=("core",),
        )
        with patch.dict(registry.CLIENT_PROFILES, {"codex": tight_profile}):
            with self.assertRaises(BudgetExceededError):
                select_tools("codex", ["read_excerpt"])

    def test_integration_growth_report_is_monotonic_and_flags_bloat(self) -> None:
        report = build_report("codex")
        self.assertEqual(report["baseline_status"], "PASS")
        previous = report["base_prompt_tokens"]
        for row in report["integrations"]:
            self.assertGreater(row["delta_tokens"], 0)
            self.assertGreater(row["cumulative_tokens"], previous)
            previous = row["cumulative_tokens"]
        self.assertEqual(report["integrations"][-1]["integration"], "heavy_plugin")
        self.assertEqual(report["integrations"][-1]["status"], "OVER_BUDGET")

    def test_context_windows_match_ornith_ps1(self) -> None:
        ps1 = (ROOT / "Ornith.ps1").read_text(encoding="utf-8")
        m_local = re.search(r"'ornith-local:9b'\s*=\s*(\d+)", ps1)
        m_hermes = re.search(r"'ornith-hermes:9b'\s*=\s*(\d+)", ps1)
        self.assertIsNotNone(m_local)
        self.assertIsNotNone(m_hermes)
        local_ctx = int(m_local.group(1))
        hermes_ctx = int(m_hermes.group(1))
        self.assertEqual(CLIENT_PROFILES["codex"].context_window, local_ctx)
        self.assertEqual(CLIENT_PROFILES["claude"].context_window, local_ctx)
        self.assertEqual(CLIENT_PROFILES["hermes"].context_window, hermes_ctx)


if __name__ == "__main__":
    unittest.main()
