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


def _read_lock_file(lock_path: str) -> LockState:
    import json
    from pathlib import Path

    path = Path(lock_path)
    if not path.is_file():
        return LockState()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return LockState(
        holder_client=raw.get("holder_client"),
        model_alias=raw.get("model_alias"),
        acquired_at=raw.get("acquired_at"),
    )


def _write_lock_file(lock_path: str, state: LockState) -> None:
    import json
    import os
    from pathlib import Path

    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(
            {
                "holder_client": state.holder_client,
                "model_alias": state.model_alias,
                "acquired_at": state.acquired_at,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def file_lock_acquire(
    lock_path: str,
    client: str,
    model_alias: str,
    now: float | None = None,
    ttl_seconds: float = DEFAULT_LOCK_TTL_SECONDS,
) -> LockDecision:
    """Atomically read/evaluate/write a single-flight lock JSON file."""
    import time

    ts = time.time() if now is None else now
    current = _read_lock_file(lock_path)
    decision = acquire_slot(current, client=client, model_alias=model_alias, now=ts, ttl_seconds=ttl_seconds)
    if decision.granted:
        _write_lock_file(lock_path, decision.state)
    return decision


def file_lock_release(lock_path: str, client: str) -> LockDecision:
    """Release a file-backed lock only if held by `client`."""
    from pathlib import Path

    current = _read_lock_file(lock_path)
    decision = release_slot(current, client=client)
    if decision.granted:
        path = Path(lock_path)
        if path.is_file():
            path.unlink()
    return decision
