"""Opt-in read-only synthetic tool registry with strict prompt budgets.

Provides deterministic offline schema selection and a heuristic token estimate
(`ceil(utf8_bytes / 4)`) so synthetic schema growth by integration can be
measured without enabling live plugins or MCP servers.

Note: `ceil(utf8_bytes / 4)` is a heuristic estimate, not a guaranteed upper
bound. Actual model tokenizer counts can exceed this estimate. The 25% ceiling
is checked against `base_prompt_tokens (assumed offline baseline) +
schema_tokens (synthetic schemas only)`; live client requests also include user
messages, repository instructions, and client protocol overhead.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Iterable

BUDGET_FRACTION = 0.25


class ToolPolicyError(ValueError):
    """Raised when an unknown or disallowed tool is requested."""


class BudgetExceededError(ValueError):
    """Raised when the estimated initial prompt reaches or exceeds the budget ceiling."""


@dataclass(frozen=True)
class ClientProfile:
    name: str
    context_window: int
    base_prompt_tokens: int
    allowed_integrations: tuple[str, ...]

    @property
    def budget_limit(self) -> int:
        return int(self.context_window * BUDGET_FRACTION)


@dataclass(frozen=True)
class SyntheticTool:
    name: str
    integration: str
    description: str
    input_schema: dict

    def to_schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


@dataclass(frozen=True)
class SelectionResult:
    profile: str
    requested_tools: tuple[str, ...]
    schemas: tuple[dict, ...]
    base_tokens: int
    schema_tokens: int
    total_tokens: int
    budget_limit: int


CLIENT_PROFILES: dict[str, ClientProfile] = {
    "codex": ClientProfile(
        name="codex",
        context_window=16384,
        base_prompt_tokens=3200,
        allowed_integrations=("core", "git", "docs"),
    ),
    "claude": ClientProfile(
        name="claude",
        context_window=16384,
        base_prompt_tokens=2800,
        allowed_integrations=("core", "git", "docs"),
    ),
    "hermes": ClientProfile(
        name="hermes",
        context_window=65536,
        base_prompt_tokens=4000,
        allowed_integrations=("core", "git", "docs", "search"),
    ),
}


def _obj_schema(properties: dict, required: tuple[str, ...] = ()) -> dict:
    schema: dict = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


def _build_heavy_plugin_tools() -> list[SyntheticTool]:
    """Generate synthetic verbose plugin schemas to model MCP/plugin prompt bloat."""
    tools: list[SyntheticTool] = []
    for idx in range(1, 31):
        props = {
            f"param_{p}": {
                "type": "string",
                "description": (
                    f"Synthetic verbose field {p} for plugin operation {idx}, "
                    "modeling oversized external MCP parameter documentation and enum metadata."
                ),
            }
            for p in range(1, 8)
        }
        tools.append(
            SyntheticTool(
                name=f"plugin_op_{idx:02d}",
                integration="heavy_plugin",
                description=(
                    f"Synthetic read-only plugin operation {idx} representing an eagerly "
                    "loaded external integration schema."
                ),
                input_schema=_obj_schema(props, required=("param_1",)),
            )
        )
    return tools


SYNTHETIC_TOOLS: tuple[SyntheticTool, ...] = (
    # Core read-only tools (small, bounded)
    SyntheticTool(
        name="read_excerpt",
        integration="core",
        description="Read a bounded line range from a workspace file.",
        input_schema=_obj_schema(
            {
                "path": {"type": "string", "description": "Workspace-relative path."},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
            },
            required=("path",),
        ),
    ),
    SyntheticTool(
        name="list_files",
        integration="core",
        description="List workspace files matching a bounded glob pattern.",
        input_schema=_obj_schema(
            {
                "pattern": {"type": "string", "description": "Glob pattern."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            required=("pattern",),
        ),
    ),
    # Git read-only integration
    SyntheticTool(
        name="git_status_summary",
        integration="git",
        description="Return concise working tree status for the current repository.",
        input_schema=_obj_schema(
            {
                "short": {"type": "boolean", "description": "Use compact status format."},
            }
        ),
    ),
    SyntheticTool(
        name="git_diff_stat",
        integration="git",
        description="Show changed files and line counts against a base ref without full patch output.",
        input_schema=_obj_schema(
            {
                "base": {"type": "string", "description": "Base git ref or commit."},
                "pathspec": {"type": "string", "description": "Optional path filter."},
            }
        ),
    ),
    # Docs lookup integration (intentionally larger schema payload)
    SyntheticTool(
        name="docs_lookup",
        integration="docs",
        description=(
            "Search synthetic local documentation sections by topic, returning bounded "
            "snippets with source identifiers and section anchors for citation."
        ),
        input_schema=_obj_schema(
            {
                "query": {"type": "string", "description": "Short search query string."},
                "section": {"type": "string", "description": "Optional section filter such as setup, profiles, or limits."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Maximum number of snippets to return."},
                "include_headers": {"type": "boolean", "description": "Whether to include heading hierarchy in each match."},
                "format": {"type": "string", "enum": ["text", "markdown"], "description": "Snippet output format."},
            },
            required=("query",),
        ),
    ),
    SyntheticTool(
        name="docs_toc",
        integration="docs",
        description=(
            "Return a compact table of contents for a single local documentation file "
            "including heading levels, line ranges, and short topic summaries."
        ),
        input_schema=_obj_schema(
            {
                "path": {"type": "string", "description": "Documentation file path relative to repository root."},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": 4, "description": "Maximum heading depth to list."},
                "include_line_numbers": {"type": "boolean", "description": "Include starting line number for each heading."},
            },
            required=("path",),
        ),
    ),
    # Search integration (allowed on Hermes 65K, disallowed on 16K profiles by default)
    SyntheticTool(
        name="symbol_search",
        integration="search",
        description=(
            "Search synthetic symbol definitions across repository files using bounded "
            "ripgrep-style filters and concise match previews."
        ),
        input_schema=_obj_schema(
            {
                "query": {"type": "string", "description": "Symbol name or prefix to search."},
                "kind": {"type": "string", "enum": ["function", "class", "constant", "any"]},
                "language": {"type": "string", "description": "Optional language filter."},
                "max_matches": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            required=("query",),
        ),
    ),
    SyntheticTool(
        name="text_search",
        integration="search",
        description=(
            "Find literal or regex matches inside workspace text files with strict "
            "per-file and total line limits."
        ),
        input_schema=_obj_schema(
            {
                "pattern": {"type": "string", "description": "Search pattern."},
                "case_sensitive": {"type": "boolean"},
                "max_matches": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            required=("pattern",),
        ),
    ),
    *_build_heavy_plugin_tools(),
)

TOOLS_BY_NAME: dict[str, SyntheticTool] = {tool.name: tool for tool in SYNTHETIC_TOOLS}


def estimate_schema_tokens(schemas: Iterable[dict]) -> int:
    """Heuristically estimate schema tokens offline via ceil(utf8_bytes / 4).

    This is a heuristic estimate, not a guaranteed conservative upper bound.
    Actual tokenizer counts vary by model and can be higher.
    """
    items = list(schemas)
    if not items:
        return 0
    payload = json.dumps(items, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return math.ceil(len(payload) / 4)


def get_profile(profile_name: str) -> ClientProfile:
    if profile_name not in CLIENT_PROFILES:
        raise ToolPolicyError(f"Unknown client profile: {profile_name!r}")
    return CLIENT_PROFILES[profile_name]


def select_tools(profile_name: str, requested: Iterable[str] = ()) -> SelectionResult:
    """Return ONLY requested & allowed tool schemas in deterministic sorted order.

    Enforces `base_tokens + schema_tokens < int(context_window * BUDGET_FRACTION)`,
    where `base_tokens` is an assumed offline baseline and `schema_tokens` is a
    heuristic estimate for the selected synthetic tool schemas only. Fails closed
    on unknown tools, disallowed integrations, or budget ceiling violation.
    """
    profile = get_profile(profile_name)
    unique_requested = sorted(set(requested))

    selected_schemas: list[dict] = []
    for name in unique_requested:
        tool = TOOLS_BY_NAME.get(name)
        if tool is None:
            raise ToolPolicyError(f"Unknown tool requested: {name!r}")
        if tool.integration not in profile.allowed_integrations:
            raise ToolPolicyError(
                f"Tool {name!r} (integration {tool.integration!r}) is disallowed "
                f"for profile {profile.name!r}"
            )
        selected_schemas.append(tool.to_schema())

    schema_tokens = estimate_schema_tokens(selected_schemas)
    total_tokens = profile.base_prompt_tokens + schema_tokens
    if total_tokens >= profile.budget_limit:
        raise BudgetExceededError(
            f"Heuristic prompt estimate ({total_tokens} tokens = "
            f"{profile.base_prompt_tokens} assumed base + {schema_tokens} synthetic schema) "
            f"meets or exceeds {int(BUDGET_FRACTION * 100)}% ceiling ({profile.budget_limit} tokens) "
            f"for profile {profile.name!r} (context {profile.context_window})"
        )

    return SelectionResult(
        profile=profile.name,
        requested_tools=tuple(unique_requested),
        schemas=tuple(selected_schemas),
        base_tokens=profile.base_prompt_tokens,
        schema_tokens=schema_tokens,
        total_tokens=total_tokens,
        budget_limit=profile.budget_limit,
    )
