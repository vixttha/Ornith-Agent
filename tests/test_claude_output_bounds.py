"""Offline mock/bounds tests for Claude Code repetitive-input output caps (#3).

Validates bounded generation and fixture-preservation contracts offline. Does
NOT prove live Anthropic-compatibility endpoint cap enforcement on Windows.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def evaluate_generation_bound(
    output_tokens: int,
    max_output_tokens: int,
    elapsed_seconds: float,
    max_elapsed_seconds: float,
    fixture_before: str,
    fixture_after: str,
) -> tuple[str, str]:
    """Deterministic offline evaluator for bounded output & fixture safety."""
    if fixture_after != fixture_before:
        return ("ABORT", "FIXTURE_MODIFIED")
    if elapsed_seconds > max_elapsed_seconds:
        return ("ABORT", "TIMEOUT_EXCEEDED")
    if output_tokens > max_output_tokens:
        return ("ABORT", "OUTPUT_CAP_EXCEEDED")
    return ("PASS", "BOUNDED")


class ClaudeOutputBoundsTests(unittest.TestCase):
    def setUp(self) -> None:
        text = (ROOT / "ornith-claude.cmd").read_text(encoding="utf-8")
        m_out = re.search(r'CLAUDE_CODE_MAX_OUTPUT_TOKENS=(\d+)', text)
        self.assertIsNotNone(m_out)
        self.launcher_max_output = int(m_out.group(1))
        self.fixture = "protected synthetic line\n" * 3

    def test_launcher_output_cap_is_bounded(self) -> None:
        self.assertGreater(self.launcher_max_output, 0)
        self.assertLessEqual(self.launcher_max_output, 4096)

    def test_short_acknowledgment_passes(self) -> None:
        status, reason = evaluate_generation_bound(
            output_tokens=1,
            max_output_tokens=self.launcher_max_output,
            elapsed_seconds=1.2,
            max_elapsed_seconds=60.0,
            fixture_before=self.fixture,
            fixture_after=self.fixture,
        )
        self.assertEqual((status, reason), ("PASS", "BOUNDED"))

    def test_issue_3_repetitive_runaway_exceeds_strict_ack_cap(self) -> None:
        # Mirrors #3: one-word acknowledgment prompt generated >1,000 tokens.
        status, reason = evaluate_generation_bound(
            output_tokens=1001,
            max_output_tokens=64,
            elapsed_seconds=45.0,
            max_elapsed_seconds=60.0,
            fixture_before=self.fixture,
            fixture_after=self.fixture,
        )
        self.assertEqual((status, reason), ("ABORT", "OUTPUT_CAP_EXCEEDED"))

    def test_timeout_and_fixture_mutation_abort_safely(self) -> None:
        self.assertEqual(
            evaluate_generation_bound(10, 64, 60.1, 60.0, self.fixture, self.fixture),
            ("ABORT", "TIMEOUT_EXCEEDED"),
        )
        self.assertEqual(
            evaluate_generation_bound(10, 64, 5.0, 60.0, self.fixture, self.fixture + "mutated"),
            ("ABORT", "FIXTURE_MODIFIED"),
        )


if __name__ == "__main__":
    unittest.main()
