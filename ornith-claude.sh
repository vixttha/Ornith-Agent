#!/usr/bin/env bash
set -euo pipefail
# Thin POSIX launcher stub for Claude Code (v0.0.6 cross-platform portability).
# Status: Tier 2 (best-effort) / unverified on live macOS & Linux hardware.
export CLAUDE_CONFIG_DIR="${CLAUDE_CONFIG_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/ornith/claude}"
export ANTHROPIC_BASE_URL="http://127.0.0.1:11434"
export ANTHROPIC_AUTH_TOKEN="ollama"
export ANTHROPIC_API_KEY=""
export ANTHROPIC_MODEL="ornith-local:9b"
export ANTHROPIC_SMALL_FAST_MODEL="ornith-local:9b"
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1"
export CLAUDE_CODE_MAX_OUTPUT_TOKENS="4096"
export CLAUDE_CODE_AUTO_COMPACT_WINDOW="100000"
export CLAUDE_AUTOCOMPACT_PCT_OVERRIDE="11"
exec claude --bare --strict-mcp-config --model ornith-local:9b --tools "Read,Glob,Grep,Edit,Write,Bash" --system-prompt "You are a local coding assistant. Read relevant project instructions first. Inspect only relevant files and small excerpts. Use skills only when needed. Keep tool output short. Verify edits." "$@"
