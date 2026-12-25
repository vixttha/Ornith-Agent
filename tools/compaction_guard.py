"""Offline deterministic compaction loop guard contract (#2).

IMPORTANT: ENFORCEMENT_MODE is strictly `offline_simulation_only`.
This module defines a mechanical reference state machine and deterministic
verification contract for Codex 16K compaction recovery episodes. It does NOT
intercept, cancel, or enforce policies inside the live Codex CLI runtime. See
`docs/codex-compaction-blocker.md` for the runtime interception audit.

Key distinctions:
- Elapsed-time check (`elapsed_seconds > max_elapsed_seconds`) is a caller-
  supplied post-hoc evaluation check, NOT a live watchdog or runtime
  cancellation mechanism; it cannot interrupt an in-flight model call.
- `required_markers` substring presence is a necessary smoke check, NOT proof
  of complete instruction preservation (negation, dropped constraints, or
  altered semantics around an intact marker can still pass).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable

ENFORCEMENT_MODE = "offline_simulation_only"

MAX_COMPACTION_ATTEMPTS = 2
MAX_ELAPSED_SECONDS = 120.0
MIN_REDUCTION_TOKENS = 100


@dataclass(frozen=True)
class CompactionPolicy:
    """Client-agnostic compaction policy contract (Codex defined now; reusable later)."""

    client: str
    context_window: int
    target_tokens: int
    max_attempts: int = MAX_COMPACTION_ATTEMPTS
    min_reduction_tokens: int = MIN_REDUCTION_TOKENS
    max_elapsed_seconds: float = MAX_ELAPSED_SECONDS


CODEX_16K_POLICY = CompactionPolicy(
    client="codex",
    context_window=16384,
    target_tokens=11000,
    max_attempts=MAX_COMPACTION_ATTEMPTS,
    min_reduction_tokens=MIN_REDUCTION_TOKENS,
    max_elapsed_seconds=MAX_ELAPSED_SECONDS,
)


@dataclass(frozen=True)
class CompactionEvent:
    before_tokens: int
    after_tokens: int
    before_bytes: int
    after_bytes: int
    elapsed_seconds: float
    request_text: str
    replacement_text: str


@dataclass(frozen=True)
class CompactionState:
    attempts: int = 0
    seen_oversized_fingerprints: frozenset[str] = frozenset()
    required_markers: tuple[str, ...] = ()


@dataclass(frozen=True)
class CompactionDecision:
    status: str  # "CONTINUE" | "RETRY" | "ABORT"
    reason: str
    attempt: int
    before_tokens: int
    after_tokens: int
    reduction_tokens: int
    before_bytes: int
    after_bytes: int
    request_fingerprint: str
    missing_markers: tuple[str, ...]
    next_state: CompactionState


def fingerprint_request(text: str) -> str:
    """Return a deterministic SHA-256 fingerprint for normalized request text."""
    normalized = " ".join(text.split()).encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


def evaluate_compaction(
    policy: CompactionPolicy,
    state: CompactionState,
    event: CompactionEvent,
    required_markers: Iterable[str] | None = None,
) -> CompactionDecision:
    """Mechanically evaluate one compaction attempt and fail closed on stall/loop.

    Checks are ordered deterministically:
    1. Max compaction attempts per recovery episode (hard cap <= 2).
    2. Caller-supplied elapsed-time bound (evaluation only; not live cancel).
    3. Repeated equivalent oversized request fingerprint detection.
    4. Required marker substring check (not complete semantic preservation).
    5. Non-growing serialized replacement history bytes.
    6. Below-target completion check: if `after_tokens < policy.target_tokens`
       and `after_tokens < before_tokens`, accept as `CONTINUE / COMPACTED`
       (crossing below target overrides `min_reduction_tokens`).
    7. Above-target progress check: require `reduction >= min_reduction_tokens`
       (else `ABORT / STALLED_NO_SHRINK`). If attempts remain, return
       `RETRY / ABOVE_TARGET_RETRY`; otherwise `ABORT / ABOVE_TARGET`.
    """
    markers = tuple(state.required_markers if required_markers is None else required_markers)
    attempt = state.attempts + 1
    reduction = event.before_tokens - event.after_tokens
    fp = fingerprint_request(event.request_text)
    seen = state.seen_oversized_fingerprints
    is_oversized = event.before_tokens >= policy.target_tokens
    is_repeat_oversized = is_oversized and fp in seen
    next_seen = seen | ({fp} if is_oversized else set())
    next_state = CompactionState(
        attempts=attempt,
        seen_oversized_fingerprints=next_seen,
        required_markers=markers,
    )

    def make_decision(status: str, reason: str, missing: tuple[str, ...] = ()) -> CompactionDecision:
        return CompactionDecision(
            status=status,
            reason=reason,
            attempt=attempt,
            before_tokens=event.before_tokens,
            after_tokens=event.after_tokens,
            reduction_tokens=reduction,
            before_bytes=event.before_bytes,
            after_bytes=event.after_bytes,
            request_fingerprint=fp,
            missing_markers=missing,
            next_state=next_state,
        )

    if attempt > policy.max_attempts:
        return make_decision("ABORT", "RETRY_CAP_EXCEEDED")

    if event.elapsed_seconds > policy.max_elapsed_seconds:
        return make_decision("ABORT", "TIMEOUT_EXCEEDED")

    if is_repeat_oversized:
        return make_decision("ABORT", "REPEATED_OVERSIZED_REQUEST")

    missing = tuple(marker for marker in markers if marker not in event.replacement_text)
    if missing:
        return make_decision("ABORT", "INSTRUCTION_LOST", missing=missing)

    if event.after_bytes > event.before_bytes:
        return make_decision("ABORT", "HISTORY_GREW")

    if event.after_tokens < policy.target_tokens:
        if reduction <= 0:
            return make_decision("ABORT", "STALLED_NO_SHRINK")
        return make_decision("CONTINUE", "COMPACTED")

    if reduction < policy.min_reduction_tokens:
        return make_decision("ABORT", "STALLED_NO_SHRINK")

    if attempt < policy.max_attempts:
        return make_decision("RETRY", "ABOVE_TARGET_RETRY")

    return make_decision("ABORT", "ABOVE_TARGET")
