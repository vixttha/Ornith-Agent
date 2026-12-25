"""Standardized offline agent compatibility adapter contracts (v0.0.5).

Declares adapter invariants for Codex CLI, Claude Code, Hermes Desktop, and
experimental OpenCode support without altering existing launchers or profiles.
"""

from __future__ import annotations

from dataclasses import dataclass

LOOPBACK_ORIGIN = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class AgentAdapter:
    name: str
    default_alias: str
    context_window: int
    compact_target: int
    max_output_tokens: int
    isolation_env_var: str
    loopback_url: str
    lean_flags: tuple[str, ...]
    support_tier: str


AGENT_ADAPTERS: dict[str, AgentAdapter] = {
    "codex": AgentAdapter(
        name="codex",
        default_alias="ornith-local:9b",
        context_window=16384,
        compact_target=11000,
        max_output_tokens=4096,
        isolation_env_var="CODEX_HOME",
        loopback_url=f"{LOOPBACK_ORIGIN}/v1",
        lean_flags=("apps=false", "plugins=false", "hooks=false", "memories=false", "web_search=disabled"),
        support_tier="Tier 1 (verified)",
    ),
    "claude": AgentAdapter(
        name="claude",
        default_alias="ornith-local:9b",
        context_window=16384,
        compact_target=11000,
        max_output_tokens=4096,
        isolation_env_var="CLAUDE_CONFIG_DIR",
        loopback_url=LOOPBACK_ORIGIN,
        lean_flags=("--bare", "--strict-mcp-config", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1"),
        support_tier="Tier 1 (verified)",
    ),
    "hermes": AgentAdapter(
        name="hermes",
        default_alias="ornith-hermes:9b",
        context_window=65536,
        compact_target=24000,
        max_output_tokens=4096,
        isolation_env_var="HERMES_HOME",
        loopback_url=f"{LOOPBACK_ORIGIN}/v1",
        lean_flags=("plugins.enabled=[]", "skills.auto_load=[]", "auxiliary.compression.provider=main"),
        support_tier="Tier 2 (best-effort)",
    ),
    "opencode": AgentAdapter(
        name="opencode",
        default_alias="ornith-local:9b",
        context_window=16384,
        compact_target=10000,
        max_output_tokens=4096,
        isolation_env_var="XDG_CONFIG_HOME",
        loopback_url=f"{LOOPBACK_ORIGIN}/v1",
        lean_flags=("plugins=disabled",),
        support_tier="Tier 3 (experimental)",
    ),
}


def validate_adapter(adapter: AgentAdapter) -> list[str]:
    """Return a list of invariant violations (empty list means valid)."""
    errors: list[str] = []
    if not adapter.loopback_url.startswith(LOOPBACK_ORIGIN):
        errors.append(f"{adapter.name}: non-loopback endpoint {adapter.loopback_url!r}")
    if not adapter.isolation_env_var:
        errors.append(f"{adapter.name}: missing isolation_env_var")
    if adapter.compact_target + adapter.max_output_tokens >= adapter.context_window:
        errors.append(f"{adapter.name}: compact_target + max_output_tokens must be < context_window")
    if not adapter.lean_flags:
        errors.append(f"{adapter.name}: must declare lean_flags")
    return errors
