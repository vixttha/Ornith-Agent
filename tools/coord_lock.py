"""External single-flight coordination lock contract (v0.0.8).

Coordinates external client launches so Codex (16K) and Hermes (65K) do not
thrash Ollama when `OLLAMA_MAX_LOADED_MODELS=1`. Pure stdlib state transitions;
no background daemon or inside-the-loop agent orchestration.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_LOCK_TTL_SECONDS = 300.0


@dataclass(frozen=True)
class LockState:
    holder_client: str | None = None
    model_alias: str | None = None
    acquired_at: float | None = None


@dataclass(frozen=True)
class LockDecision:
    granted: bool
    reason: str
    state: LockState


def is_stale_lock(state: LockState, now: float, ttl_seconds: float = DEFAULT_LOCK_TTL_SECONDS) -> bool:
    if state.holder_client is None or state.acquired_at is None:
        return False
    return (now - state.acquired_at) > ttl_seconds


def acquire_slot(
    state: LockState,
    client: str,
    model_alias: str,
    now: float,
    ttl_seconds: float = DEFAULT_LOCK_TTL_SECONDS,
) -> LockDecision:
    """Grant a single-flight slot if free, same holder, or stale."""
    if state.holder_client is None:
        return LockDecision(
            granted=True,
            reason="ACQUIRED",
            state=LockState(holder_client=client, model_alias=model_alias, acquired_at=now),
        )
    if state.holder_client == client and state.model_alias == model_alias:
        return LockDecision(granted=True, reason="RENEWED", state=state)
    if is_stale_lock(state, now=now, ttl_seconds=ttl_seconds):
        return LockDecision(
            granted=True,
            reason="RECLAIMED_STALE",
            state=LockState(holder_client=client, model_alias=model_alias, acquired_at=now),
        )
    return LockDecision(
        granted=False,
        reason=f"BUSY_HELD_BY_{state.holder_client.upper()}_{state.model_alias}",
        state=state,
    )


def release_slot(state: LockState, client: str) -> LockDecision:
    """Release the slot only if held by `client`."""
    if state.holder_client is None:
        return LockDecision(granted=True, reason="ALREADY_FREE", state=LockState())
    if state.holder_client != client:
        return LockDecision(granted=False, reason="NOT_HOLDER", state=state)
    return LockDecision(granted=True, reason="RELEASED", state=LockState())
