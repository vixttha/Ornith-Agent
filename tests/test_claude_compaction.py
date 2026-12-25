"""Offline verification for Claude Code 16K compaction trigger and headroom (#4).

Validates launcher math and reuses the offline `CompactionPolicy` contract from
`tools/compaction_guard.py`. Does NOT replace live Claude Code CLI 2.1.217
trigger verification on Windows.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from tools.compaction_guard import (
    ENFORCEMENT_MODE,
    CompactionEvent,
    CompactionPolicy,
    CompactionState,
    evaluate_compaction,
)

ROOT = Path(__file__).resolve().parent.parent


def parse_claude_launcher_env() -> dict[str, str]:
    text = (ROOT / "ornith-claude.cmd").read_text(encoding="utf-8")
    env: dict[str, str] = {}
    for match in re.finditer(r'set "([A-Z0-9_]+)=([^"]*)"', text):
        env[match.group(1)] = match.group(2)
    return env


class ClaudeCompactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = parse_claude_launcher_env()
        self.launcher_text = (ROOT / "ornith-claude.cmd").read_text(encoding="utf-8")
        self.context_window = 16384
        self.policy = CompactionPolicy(
            client="claude",
            context_window=self.context_window,
            target_tokens=11000,
        )

    def test_launcher_trigger_and_output_headroom_fit_inside_16k(self) -> None:
        window = int(self.env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"])
        pct = int(self.env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"])
        max_output = int(self.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"])

        trigger = (window * pct) // 100
        self.assertEqual(window, 100000)
        self.assertEqual(pct, 11)
        self.assertEqual(trigger, 11000)
        self.assertEqual(max_output, 4096)

        reserved = trigger + max_output
        headroom = self.context_window - reserved
        self.assertEqual(reserved, 15096)
        self.assertEqual(headroom, 1288)
        self.assertLess(reserved, self.context_window)

    def test_200k_metadata_drift_exceeds_16k_window(self) -> None:
        pct = int(self.env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"])
        drifted_trigger = (200000 * pct) // 100
        self.assertEqual(drifted_trigger, 22000)
        self.assertGreater(drifted_trigger, self.context_window)

    def test_launcher_preserves_bare_loopback_isolation(self) -> None:
        self.assertEqual(self.env["ANTHROPIC_BASE_URL"], "http://127.0.0.1:11434")
        self.assertEqual(self.env["ANTHROPIC_API_KEY"], "")
        self.assertEqual(self.env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertIn("--bare", self.launcher_text)
        self.assertIn("--strict-mcp-config", self.launcher_text)
        self.assertIn("--model ornith-local:9b", self.launcher_text)

    def test_reuses_compaction_guard_contract_for_resumed_claude_session(self) -> None:
        self.assertEqual(ENFORCEMENT_MODE, "offline_simulation_only")
        state = CompactionState(required_markers=("protected.txt", "correction: blue"))
        good = CompactionEvent(
            before_tokens=11500,
            after_tokens=8200,
            before_bytes=44000,
            after_bytes=26000,
            elapsed_seconds=22.0,
            request_text="claude synthetic resumed log",
            replacement_text="Keep protected.txt intact. Apply correction: blue.",
        )
        decision = evaluate_compaction(self.policy, state, good)
        self.assertEqual(decision.status, "CONTINUE")
        self.assertEqual(decision.reason, "COMPACTED")

        lost = CompactionEvent(
            before_tokens=11500,
            after_tokens=8000,
            before_bytes=44000,
            after_bytes=24000,
            elapsed_seconds=22.0,
            request_text="claude marker drop",
            replacement_text="Keep protected.txt intact.",
        )
        bad = evaluate_compaction(self.policy, state, lost)
        self.assertEqual(bad.status, "ABORT")
        self.assertEqual(bad.reason, "INSTRUCTION_LOST")


if __name__ == "__main__":
    unittest.main()
