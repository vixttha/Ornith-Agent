#!/usr/bin/env bash
set -euo pipefail
# Thin POSIX launcher stub for Codex CLI (v0.0.6 cross-platform portability).
# Status: Tier 2 (best-effort) / unverified on live macOS & Linux hardware.
CODEX_HOME="${CODEX_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/ornith/codex}"
export CODEX_HOME
if [ ! -f "$CODEX_HOME/config.toml" ] || [ ! -f "$CODEX_HOME/models.json" ]; then
  echo "Missing Codex profile under $CODEX_HOME (seed config.toml and models.json first)." >&2
  exit 1
fi
exec codex "$@"
