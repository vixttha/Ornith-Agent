#!/usr/bin/env python3
"""Offline prompt-budget measurement report by synthetic integration.

Estimates token growth as integrations are added on top of each client's lean
baseline using `ceil(utf8_bytes / 4)` (no network access or live model calls).
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass

from tools.registry import (
    CLIENT_PROFILES,
    SYNTHETIC_TOOLS,
    estimate_schema_tokens,
    get_profile,
)

INTEGRATION_ORDER: tuple[str, ...] = ("core", "git", "docs", "search", "heavy_plugin")


@dataclass(frozen=True)
class IntegrationRow:
    integration: str
    tool_count: int
    allowed_by_default: bool
    delta_tokens: int
    cumulative_tokens: int
    budget_limit: int
    status: str


def build_report(profile_name: str) -> dict:
    profile = get_profile(profile_name)
    rows: list[IntegrationRow] = []
    cumulative_schemas: list[dict] = []
    previous_total = profile.base_prompt_tokens

    for integration in INTEGRATION_ORDER:
        group = [tool.to_schema() for tool in SYNTHETIC_TOOLS if tool.integration == integration]
        cumulative_schemas.extend(group)
        schema_tokens = estimate_schema_tokens(cumulative_schemas)
        cumulative_total = profile.base_prompt_tokens + schema_tokens
        delta = cumulative_total - previous_total
        previous_total = cumulative_total
        status = "PASS" if cumulative_total < profile.budget_limit else "OVER_BUDGET"
        rows.append(
            IntegrationRow(
                integration=integration,
                tool_count=len(group),
                allowed_by_default=integration in profile.allowed_integrations,
                delta_tokens=delta,
                cumulative_tokens=cumulative_total,
                budget_limit=profile.budget_limit,
                status=status,
            )
        )

    return {
        "profile": profile.name,
        "estimator": "heuristic_ceil_utf8_bytes_div_4_not_upper_bound",
        "scope": "assumed_base_plus_synthetic_schemas_only",
        "context_window": profile.context_window,
        "budget_limit": profile.budget_limit,
        "base_prompt_tokens": profile.base_prompt_tokens,
        "baseline_status": "PASS" if profile.base_prompt_tokens < profile.budget_limit else "OVER_BUDGET",
        "integrations": [asdict(row) for row in rows],
    }


def render_markdown(report: dict) -> str:
    lines = [
        f"### Prompt Budget Report: `{report['profile']}`",
        "",
        f"- Estimator: `{report['estimator']}` (heuristic estimate, not a guaranteed upper bound)",
        f"- Measurement scope: `{report['scope']}` (excludes user input, repo instructions, and live client overhead)",
        f"- Context window: `{report['context_window']}` tokens",
        f"- Strict ceiling (<25%): `{report['budget_limit']}` tokens",
        f"- Assumed lean baseline (0 opt-in schemas): `{report['base_prompt_tokens']}` tokens (`{report['baseline_status']}`)",
        "",
        "| Integration added | Tools | Allowed | Schema delta (est.) | Cumulative base+schema (est.) | Status |",
        "|---|---:|:---:|---:|---:|---|",
    ]
    for row in report["integrations"]:
        allowed = "yes" if row["allowed_by_default"] else "no"
        lines.append(
            f"| `{row['integration']}` | {row['tool_count']} | {allowed} | "
            f"+{row['delta_tokens']} | {row['cumulative_tokens']} | `{row['status']}` |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure synthetic prompt budget growth by integration.")
    parser.add_argument(
        "--profile",
        choices=sorted(CLIENT_PROFILES),
        default="codex",
        help="Client profile to measure (default: codex).",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    args = parser.parse_args()
    report = build_report(args.profile)
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
