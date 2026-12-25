"""Offline config and reload-avoidance checks for Hermes Desktop (#6).

Validates `profiles/config.yaml` invariants and models the 16K <-> 65K alias
reload conflict when `OLLAMA_MAX_LOADED_MODELS=1`. Live Hermes Desktop timeout
measurements remain a Windows live verification obligation.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from scripts.check_policy import parse_simple_yaml

ROOT = Path(__file__).resolve().parent.parent


def will_trigger_model_reload(active_alias: str, requested_alias: str, max_loaded_models: int) -> bool:
    return max_loaded_models == 1 and active_alias != requested_alias


class HermesBoundsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = parse_simple_yaml((ROOT / "profiles" / "config.yaml").read_text(encoding="utf-8"))
        ps1 = (ROOT / "Ornith.ps1").read_text(encoding="utf-8")
        m_local = re.search(r"'ornith-local:9b'\s*=\s*(\d+)", ps1)
        m_hermes = re.search(r"'ornith-hermes:9b'\s*=\s*(\d+)", ps1)
        self.assertIsNotNone(m_local)
        self.assertIsNotNone(m_hermes)
        self.local_ctx = int(m_local.group(1))
        self.hermes_ctx = int(m_hermes.group(1))

    def test_hermes_auxiliary_uses_main_without_cloud_fallback(self) -> None:
        model = self.cfg["model"]
        self.assertEqual(model["provider"], "custom")
        self.assertEqual(model["default"], "ornith-hermes:9b")
        self.assertEqual(model["base_url"], "http://127.0.0.1:11434/v1")
        self.assertEqual(self.cfg["auxiliary"]["compression"]["provider"], "main")

    def test_hermes_enforces_64k_minimum_and_matches_ornith_ps1(self) -> None:
        model = self.cfg["model"]
        self.assertGreaterEqual(model["context_length"], 64000)
        self.assertEqual(model["context_length"], self.hermes_ctx)
        self.assertEqual(model["ollama_num_ctx"], self.hermes_ctx)
        self.assertLess(self.cfg["compression"]["threshold_tokens"], self.hermes_ctx)

    def test_hermes_keeps_lean_tools_and_bounded_output(self) -> None:
        self.assertEqual(self.cfg["plugins"]["enabled"], [])
        self.assertEqual(self.cfg["skills"]["auto_load"], [])
        self.assertEqual(self.cfg["skills"]["external_dirs"], [])
        self.assertIs(self.cfg["skills"]["project_discovery"], False)
        self.assertLessEqual(self.cfg["tool_output"]["max_bytes"], 4800)
        self.assertLessEqual(self.cfg["tool_output"]["max_lines"], 80)
        self.assertLessEqual(self.cfg["tool_output"]["max_line_length"], 500)

    def test_concurrent_codex_and_hermes_aliases_trigger_reload_on_single_slot(self) -> None:
        self.assertNotEqual(self.local_ctx, self.hermes_ctx)
        self.assertTrue(will_trigger_model_reload("ornith-local:9b", "ornith-hermes:9b", max_loaded_models=1))
        self.assertFalse(will_trigger_model_reload("ornith-hermes:9b", "ornith-hermes:9b", max_loaded_models=1))


if __name__ == "__main__":
    unittest.main()
