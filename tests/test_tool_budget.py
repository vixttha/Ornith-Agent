"""Offline unit tests for opt-in tool discovery and prompt budgets (#8)."""

from __future__ import annotations

import dataclasses
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import registry
from tools.measure_budget import build_report
from tools.registry import (
    BUDGET_FRACTION,
    CLIENT_PROFILES,
    SYNTHETIC_TOOLS,
    TOOLS_BY_NAME,
    BudgetExceededError,
    ClientProfile,
    ToolPolicyError,
    estimate_schema_tokens,
    select_tools,
)

ROOT = Path(__file__).resolve().parent.parent


class ToolBudgetTests(unittest.TestCase):
    def test_lean_default_exposes_no_schemas_and_stays_under_budget(self) -> None:
        for name in ("codex", "claude", "hermes"):
            result = select_tools(name, ())
            self.assertEqual(result.schemas, ())
            self.assertEqual(result.schema_tokens, 0)
            self.assertEqual(result.total_tokens, result.base_tokens)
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
        self.assertEqual(result.total_tokens, result.base_tokens + result.schema_tokens)
        self.assertLess(result.total_tokens, result.budget_limit)

    def test_schema_ordering_is_deterministic_regardless_of_input_order(self) -> None:
        first = select_tools("codex", ["list_files", "read_excerpt"])
        second = select_tools("codex", ["read_excerpt", "list_files"])
        self.assertEqual(first.requested_tools, ("list_files", "read_excerpt"))
        self.assertEqual(first.requested_tools, second.requested_tools)
        self.assertEqual(first.schemas, second.schemas)

    def test_duplicate_requests_are_deduplicated_and_sorted(self) -> None:
        result = select_tools("codex", ["read_excerpt", "list_files", "read_excerpt"])
        self.assertEqual(result.requested_tools, ("list_files", "read_excerpt"))
        self.assertEqual([s["name"] for s in result.schemas], ["list_files", "read_excerpt"])

    def test_default_deny_rejects_all_tools_when_allowlist_empty(self) -> None:
        locked = ClientProfile(
            name="codex",
            context_window=16384,
            base_prompt_tokens=3200,
            allowed_integrations=(),
        )
        with patch.dict(registry.CLIENT_PROFILES, {"codex": locked}):
            empty = select_tools("codex", ())
            self.assertEqual(empty.schemas, ())
            with self.assertRaises(ToolPolicyError):
                select_tools("codex", ["read_excerpt"])

    def test_unknown_tool_rejected(self) -> None:
        with self.assertRaises(ToolPolicyError):
            select_tools("codex", ["nonexistent_tool"])

    def test_disallowed_and_mixed_requests_fail_closed(self) -> None:
        with self.assertRaises(ToolPolicyError):
            select_tools("codex", ["plugin_op_01"])
        with self.assertRaises(ToolPolicyError):
            select_tools("codex", ["symbol_search"])
        with self.assertRaises(ToolPolicyError):
            select_tools("hermes", ["plugin_op_01"])
        # Fail closed on mixed allowed + disallowed requests (never silently drop).
        with self.assertRaises(ToolPolicyError):
            select_tools("codex", ["read_excerpt", "plugin_op_01"])

    def test_strict_25_percent_boundary_below_at_and_above(self) -> None:
        schema_tokens = estimate_schema_tokens([TOOLS_BY_NAME["read_excerpt"].to_schema()])
        ceiling = int(16384 * BUDGET_FRACTION)
        self.assertEqual(ceiling, 4096)

        # Immediately below ceiling (4095 < 4096) -> PASS
        below = ClientProfile(
            name="codex",
            context_window=16384,
            base_prompt_tokens=ceiling - schema_tokens - 1,
            allowed_integrations=("core",),
        )
        with patch.dict(registry.CLIENT_PROFILES, {"codex": below}):
            res = select_tools("codex", ["read_excerpt"])
            self.assertEqual(res.total_tokens, ceiling - 1)

        # Exactly at ceiling (4096 == 4096) -> REJECT (strict <)
        exact = ClientProfile(
            name="codex",
            context_window=16384,
            base_prompt_tokens=ceiling - schema_tokens,
            allowed_integrations=("core",),
        )
        with patch.dict(registry.CLIENT_PROFILES, {"codex": exact}):
            with self.assertRaises(BudgetExceededError):
                select_tools("codex", ["read_excerpt"])

        # Immediately above ceiling (4097 > 4096) -> REJECT
        above = ClientProfile(
            name="codex",
            context_window=16384,
            base_prompt_tokens=ceiling - schema_tokens + 1,
            allowed_integrations=("core",),
        )
        with patch.dict(registry.CLIENT_PROFILES, {"codex": above}):
            with self.assertRaises(BudgetExceededError):
                select_tools("codex", ["read_excerpt"])

    def test_synthetic_tools_are_non_executable_data_only(self) -> None:
        allowed_fields = {"name", "integration", "description", "input_schema"}
        for tool in SYNTHETIC_TOOLS:
            field_names = {f.name for f in dataclasses.fields(tool)}
            self.assertEqual(field_names, allowed_fields)
            self.assertIsInstance(tool.name, str)
            self.assertIsInstance(tool.integration, str)
            self.assertIsInstance(tool.description, str)
            self.assertIsInstance(tool.input_schema, dict)
            for field_name in field_names:
                self.assertFalse(callable(getattr(tool, field_name)))

    def test_integration_growth_report_distinguishes_base_and_schema_deltas(self) -> None:
        report = build_report("codex")
        self.assertEqual(report["estimator"], "heuristic_ceil_utf8_bytes_div_4_not_upper_bound")
        self.assertEqual(report["scope"], "assumed_base_plus_synthetic_schemas_only")
        self.assertEqual(report["baseline_status"], "PASS")
        previous = report["base_prompt_tokens"]
        for row in report["integrations"]:
            self.assertGreater(row["delta_tokens"], 0)
            self.assertEqual(row["cumulative_tokens"], previous + row["delta_tokens"])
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
