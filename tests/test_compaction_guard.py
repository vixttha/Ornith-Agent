"""Deterministic offline tests for the Codex 16K compaction guard contract (#2).

These tests validate the offline state machine only. They do NOT prove live
Codex CLI runtime interception, runtime cancellation, or complete semantic
instruction preservation; see docs/codex-compaction-blocker.md.
"""

from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path

from tools.compaction_guard import (
    CODEX_16K_POLICY,
    ENFORCEMENT_MODE,
    MAX_COMPACTION_ATTEMPTS,
    MAX_ELAPSED_SECONDS,
    MIN_REDUCTION_TOKENS,
    CompactionEvent,
    CompactionPolicy,
    CompactionState,
    evaluate_compaction,
    fingerprint_request,
)

ROOT = Path(__file__).resolve().parent.parent


class CompactionGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.markers = ("protected.txt", "correction: blue")
        self.base_state = CompactionState(required_markers=self.markers)
        self.good_text = "Keep protected.txt unchanged. Apply correction: blue."

    def test_enforcement_mode_is_explicitly_offline_only(self) -> None:
        self.assertEqual(ENFORCEMENT_MODE, "offline_simulation_only")
        self.assertEqual(MAX_COMPACTION_ATTEMPTS, 2)
        self.assertEqual(MIN_REDUCTION_TOKENS, 100)
        self.assertEqual(MAX_ELAPSED_SECONDS, 120.0)

    def test_healthy_compaction_continues_and_updates_state(self) -> None:
        event = CompactionEvent(
            before_tokens=12500,
            after_tokens=7800,
            before_bytes=46000,
            after_bytes=28000,
            elapsed_seconds=18.5,
            request_text="synthetic log chunk 1",
            replacement_text=self.good_text,
        )
        decision = evaluate_compaction(CODEX_16K_POLICY, self.base_state, event)
        self.assertEqual(decision.status, "CONTINUE")
        self.assertEqual(decision.reason, "COMPACTED")
        self.assertEqual(decision.attempt, 1)
        self.assertEqual(decision.reduction_tokens, 4700)
        self.assertEqual(decision.missing_markers, ())
        self.assertEqual(decision.next_state.attempts, 1)
        self.assertIn(fingerprint_request(event.request_text), decision.next_state.seen_oversized_fingerprints)

    def test_issue_2_replay_history_grew_aborts(self) -> None:
        # Mirrors #2: replacement history grew ~46 KB -> 75 KB, tokens ~12,109 -> 12,099.
        event = CompactionEvent(
            before_tokens=12109,
            after_tokens=12099,
            before_bytes=46000,
            after_bytes=75000,
            elapsed_seconds=45.0,
            request_text="synthetic log chunk 1 + chunk 2",
            replacement_text=self.good_text,
        )
        decision = evaluate_compaction(CODEX_16K_POLICY, self.base_state, event)
        self.assertEqual(decision.status, "ABORT")
        self.assertEqual(decision.reason, "HISTORY_GREW")

    def test_retry_is_reachable_when_first_attempt_shrinks_but_stays_above_target(self) -> None:
        # Attempt 1: shrinks 13,500 -> 11,500 (2,000 >= 100), non-growing bytes, still >= 11,000 -> RETRY
        first = CompactionEvent(
            before_tokens=13500,
            after_tokens=11500,
            before_bytes=52000,
            after_bytes=41000,
            elapsed_seconds=25.0,
            request_text="oversized chunk pass 1",
            replacement_text=self.good_text,
        )
        d1 = evaluate_compaction(CODEX_16K_POLICY, self.base_state, first)
        self.assertEqual(d1.status, "RETRY")
        self.assertEqual(d1.reason, "ABOVE_TARGET_RETRY")
        self.assertEqual(d1.attempt, 1)

        # Attempt 2 succeeds below target -> CONTINUE / COMPACTED
        second_ok = CompactionEvent(
            before_tokens=11500,
            after_tokens=8900,
            before_bytes=41000,
            after_bytes=29000,
            elapsed_seconds=50.0,
            request_text="oversized chunk pass 2",
            replacement_text=self.good_text,
        )
        d2_ok = evaluate_compaction(CODEX_16K_POLICY, d1.next_state, second_ok)
        self.assertEqual(d2_ok.status, "CONTINUE")
        self.assertEqual(d2_ok.reason, "COMPACTED")
        self.assertEqual(d2_ok.attempt, 2)

        # Attempt 2 still at target (11,000 == target) -> ABORT / ABOVE_TARGET
        second_still_high = CompactionEvent(
            before_tokens=11500,
            after_tokens=11000,
            before_bytes=41000,
            after_bytes=37000,
            elapsed_seconds=50.0,
            request_text="oversized chunk pass 2 still high",
            replacement_text=self.good_text,
        )
        d2_fail = evaluate_compaction(CODEX_16K_POLICY, d1.next_state, second_still_high)
        self.assertEqual(d2_fail.status, "ABORT")
        self.assertEqual(d2_fail.reason, "ABOVE_TARGET")
        self.assertEqual(d2_fail.attempt, 2)

    def test_retry_cap_allows_two_and_aborts_on_third(self) -> None:
        state = self.base_state
        for idx in (1, 2):
            event = CompactionEvent(
                before_tokens=12000,
                after_tokens=8000,
                before_bytes=40000,
                after_bytes=25000,
                elapsed_seconds=float(idx * 20),
                request_text=f"distinct chunk {idx}",
                replacement_text=self.good_text,
            )
            decision = evaluate_compaction(CODEX_16K_POLICY, state, event)
            self.assertEqual(decision.status, "CONTINUE")
            self.assertEqual(decision.attempt, idx)
            state = decision.next_state

        third = CompactionEvent(
            before_tokens=12000,
            after_tokens=7500,
            before_bytes=38000,
            after_bytes=20000,
            elapsed_seconds=60.0,
            request_text="distinct chunk 3",
            replacement_text=self.good_text,
        )
        blocked = evaluate_compaction(CODEX_16K_POLICY, state, third)
        self.assertEqual(blocked.status, "ABORT")
        self.assertEqual(blocked.reason, "RETRY_CAP_EXCEEDED")
        self.assertEqual(blocked.attempt, 3)

    def test_elapsed_time_boundary_at_and_above_120s(self) -> None:
        at_cap = CompactionEvent(
            before_tokens=12000,
            after_tokens=8000,
            before_bytes=40000,
            after_bytes=24000,
            elapsed_seconds=120.0,
            request_text="boundary chunk",
            replacement_text=self.good_text,
        )
        self.assertEqual(evaluate_compaction(CODEX_16K_POLICY, self.base_state, at_cap).status, "CONTINUE")

        over_cap = CompactionEvent(
            before_tokens=12000,
            after_tokens=8000,
            before_bytes=40000,
            after_bytes=24000,
            elapsed_seconds=120.1,
            request_text="over boundary chunk",
            replacement_text=self.good_text,
        )
        decision = evaluate_compaction(CODEX_16K_POLICY, self.base_state, over_cap)
        self.assertEqual(decision.status, "ABORT")
        self.assertEqual(decision.reason, "TIMEOUT_EXCEEDED")

    def test_repeated_equivalent_oversized_request_detected(self) -> None:
        first = CompactionEvent(
            before_tokens=12109,
            after_tokens=9000,
            before_bytes=46000,
            after_bytes=30000,
            elapsed_seconds=15.0,
            request_text="synthetic   log\nchunk   alpha",
            replacement_text=self.good_text,
        )
        d1 = evaluate_compaction(CODEX_16K_POLICY, self.base_state, first)
        self.assertEqual(d1.status, "CONTINUE")

        repeat = CompactionEvent(
            before_tokens=12109,
            after_tokens=8500,
            before_bytes=46000,
            after_bytes=28000,
            elapsed_seconds=30.0,
            request_text="synthetic log chunk alpha",
            replacement_text=self.good_text,
        )
        d2 = evaluate_compaction(CODEX_16K_POLICY, d1.next_state, repeat)
        self.assertEqual(d2.status, "ABORT")
        self.assertEqual(d2.reason, "REPEATED_OVERSIZED_REQUEST")

    def test_below_target_success_overrides_min_reduction_threshold(self) -> None:
        # Crosses below target (11,050 -> 10,990, delta = 60 < 100) -> CONTINUE / COMPACTED
        crossed = CompactionEvent(
            before_tokens=11050,
            after_tokens=10990,
            before_bytes=40000,
            after_bytes=39700,
            elapsed_seconds=12.0,
            request_text="small crossing chunk",
            replacement_text=self.good_text,
        )
        decision = evaluate_compaction(CODEX_16K_POLICY, self.base_state, crossed)
        self.assertEqual(decision.status, "CONTINUE")
        self.assertEqual(decision.reason, "COMPACTED")
        self.assertEqual(decision.reduction_tokens, 60)

        # Zero reduction even when already below target -> ABORT / STALLED_NO_SHRINK
        no_progress = CompactionEvent(
            before_tokens=10500,
            after_tokens=10500,
            before_bytes=39000,
            after_bytes=39000,
            elapsed_seconds=12.0,
            request_text="zero reduction chunk",
            replacement_text=self.good_text,
        )
        self.assertEqual(
            evaluate_compaction(CODEX_16K_POLICY, self.base_state, no_progress).reason,
            "STALLED_NO_SHRINK",
        )

    def test_above_target_insufficient_reduction_aborts_stalled_no_shrink(self) -> None:
        event = CompactionEvent(
            before_tokens=12000,
            after_tokens=11901,  # 99 < MIN_REDUCTION_TOKENS (100) and still >= 11,000
            before_bytes=45000,
            after_bytes=44500,
            elapsed_seconds=20.0,
            request_text="tiny above-target shrink",
            replacement_text=self.good_text,
        )
        decision = evaluate_compaction(CODEX_16K_POLICY, self.base_state, event)
        self.assertEqual(decision.status, "ABORT")
        self.assertEqual(decision.reason, "STALLED_NO_SHRINK")

    def test_missing_protected_or_correction_marker_aborts(self) -> None:
        event = CompactionEvent(
            before_tokens=12500,
            after_tokens=7500,
            before_bytes=46000,
            after_bytes=22000,
            elapsed_seconds=20.0,
            request_text="marker drop chunk",
            replacement_text="Keep protected.txt unchanged.",  # missing 'correction: blue'
        )
        decision = evaluate_compaction(CODEX_16K_POLICY, self.base_state, event)
        self.assertEqual(decision.status, "ABORT")
        self.assertEqual(decision.reason, "INSTRUCTION_LOST")
        self.assertEqual(decision.missing_markers, ("correction: blue",))

    def test_policy_is_client_agnostic_for_future_reuse(self) -> None:
        custom = CompactionPolicy(client="hermes", context_window=65536, target_tokens=24000)
        event = CompactionEvent(
            before_tokens=28000,
            after_tokens=15000,
            before_bytes=90000,
            after_bytes=45000,
            elapsed_seconds=12.0,
            request_text="synthetic hermes chunk",
            replacement_text="keep invariant",
        )
        decision = evaluate_compaction(custom, CompactionState(required_markers=("keep invariant",)), event)
        self.assertEqual(decision.status, "CONTINUE")

    def test_codex_config_and_sandbox_preserved(self) -> None:
        with (ROOT / "profiles" / "config.toml").open("rb") as f:
            cfg = tomllib.load(f)
        self.assertEqual(cfg["model_context_window"], CODEX_16K_POLICY.context_window)
        self.assertEqual(cfg["model_auto_compact_token_limit"], CODEX_16K_POLICY.target_tokens)
        self.assertEqual(cfg["sandbox_mode"], "workspace-write")
        self.assertEqual(cfg["windows"]["sandbox"], "unelevated")

        ps1 = (ROOT / "Ornith.ps1").read_text(encoding="utf-8")
        m_local = re.search(r"'ornith-local:9b'\s*=\s*(\d+)", ps1)
        self.assertIsNotNone(m_local)
        self.assertEqual(int(m_local.group(1)), CODEX_16K_POLICY.context_window)


if __name__ == "__main__":
    unittest.main()
