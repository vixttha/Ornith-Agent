# Codex Compaction Loop Enforcement Blocker (Issue #2)

## Status

**Offline contract complete. Production runtime enforcement is BLOCKED pending a supported Codex CLI interception mechanism.**

Issue `#2` remains **open** until live enforcement or recovery behavior is verified on Windows.

## What Codex CLI 0.180.0 Exposes (Verified Evidence)

- `model_context_window` and `model_auto_compact_token_limit` in `config.toml` (already pinned to `16384` and `11000` in `profiles/config.toml`).
- Post-hoc JSONL session event logs containing `compacted` events with `payload.replacement_history` (used to observe the `46 KB -> 75 KB` growth and `12,109 -> 12,099` token loop in `#2`).
- `[features] hooks` feature flag (`stable` / `true` in `codex features list`, currently disabled with `hooks = false` in `profiles/config.toml`).

## What Is Missing / Unverified

- No verified built-in Codex configuration key caps compaction retries per recovery episode (unlike Hermes's `max_attempts` / `auxiliary.compression.timeout`).
- No verified native shrink-delta gate, repeated-oversized-request detector, or protected-instruction survival check inside Codex CLI.
- Whether `[features] hooks` in Codex CLI `0.180.0` exposes a supported hook that can intercept and abort compaction mid-episode is **unverified**.

## Explicit Contract Limits (`offline_simulation_only`)

- **Elapsed-time check vs. runtime cancellation:** `elapsed_seconds > max_elapsed_seconds` only evaluates a caller-supplied duration after an event is reported. It is **not** a live wall-clock watchdog and cannot cancel an in-flight model call or hung Codex turn.
- **Protected-marker survival vs. complete instruction preservation:** Checking substring presence of `required_markers` is a necessary smoke check, **not** proof that full semantic instructions, constraints, or negations survived compaction intact.
- **Below-target progress override:** When compaction strictly reduces tokens below `target_tokens` with non-growing bytes and intact markers, it succeeds (`CONTINUE / COMPACTED`) even if the reduction is smaller than `MIN_REDUCTION_TOKENS` (100). When still at or above `target_tokens`, `reduction >= MIN_REDUCTION_TOKENS` is required to earn a bounded second attempt (`RETRY / ABOVE_TARGET_RETRY`).

## Constraints Respected

- Upstream Codex source is **not** modified.
- No alternate agent harness, network proxy, or extra dependency is introduced.
- Windows sandbox settings (`sandbox_mode = "workspace-write"`, `[windows].sandbox = "unelevated"`) and all existing profiles/aliases/launchers remain untouched.
- `tools/compaction_guard.py` is explicitly marked `ENFORCEMENT_MODE = "offline_simulation_only"`.

## Concrete Paths Forward (User Decision Required)

1. **Option A — Verify Codex CLI hooks on Windows:** Inspect Codex CLI `0.180.0` hook events and confirm whether a supported pre/post-compaction hook can abort a stalled recovery episode without weakening sandbox or lean defaults.
2. **Option B — Upstream Codex support:** Request native `max_compaction_attempts`, minimum shrink check, and bounded failure reporting in upstream Codex CLI.
3. **Option C — Approved external supervisor:** Only with explicit user approval, introduce a bounded external supervisor or watchdog outside upstream Codex.
