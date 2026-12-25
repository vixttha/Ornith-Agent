"""Offline deterministic compaction loop guard contract (#2).

IMPORTANT: ENFORCEMENT_MODE is strictly `offline_simulation_only`.
This module defines a mechanical reference state machine and deterministic
verification contract for Codex 16K compaction recovery episodes. It does NOT
intercept or enforce policies inside the live Codex CLI runtime. See
`docs/codex-compaction-blocker.md` for the runtime interception audit.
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
    status: str  # "CONTINUE" | "ABORT"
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
    2. Bounded elapsed time (hard cap <= 120s).
    3. Repeated equivalent oversized request fingerprint detection.
    4. Mandatory instruction / correction marker preservation.
    5. Non-growing serialized replacement history bytes.
    6. Measurable token reduction (>= min_reduction_tokens).
    7. Post-compaction token count strictly below policy.target_tokens.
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

    def abort(reason: str, missing: tuple[str, ...] = ()) -> CompactionDecision:
        return CompactionDecision(
            status="ABORT",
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
        return abort("RETRY_CAP_EXCEEDED")

    if event.elapsed_seconds > policy.max_elapsed_seconds:
        return abort("TIMEOUT_EXCEEDED")

    if is_repeat_oversized:
        return abort("REPEATED_OVERSIZED_REQUEST")

    missing = tuple(marker for marker in markers if marker not in event.replacement_text)
    if missing:
        return abort("INSTRUCTION_LOST", missing=missing)

    if event.after_bytes > event.before_bytes:
        return abort("HISTORY_GREW")

    if reduction < policy.min_reduction_tokens:
        return abort("STALLED_NO_SHRINK")

    if event.after_tokens >= policy.target_tokens:
        return abort("ABOVE_TARGET")

    return CompactionDecision(
        status="CONTINUE",
        reason="COMPACTED",
        attempt=attempt,
        before_tokens=event.before_tokens,
        after_tokens=event.after_tokens,
        reduction_tokens=reduction,
        before_bytes=event.before_bytes,
        after_bytes=event.after_bytes,
        request_fingerprint=fp,
        missing_markers=(),
        next_state=next_state,
    )
