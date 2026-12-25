"""BNAI ecosystem manifest and budget-gated opt-in activation check (v0.0.7).

Separates repo-level branch installation status from runtime activation.
Runtime activation is strictly opt-in (default False) and gated by the `<25%`
initial context ceiling from `tools/registry.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from tools.registry import BUDGET_FRACTION, BudgetExceededError, get_profile


@dataclass(frozen=True)
class BnaiComponent:
    name: str
    role: str
    branch_name: str | None
    repo_branch_status: str  # "installed" | "pending"
    runtime_activation_default: bool = False


BNAI_COMPONENTS: dict[str, BnaiComponent] = {
    "provenistem": BnaiComponent(
        name="Provenistem",
        role="Ideas and features catalog",
        branch_name="Provenistem",
        repo_branch_status="installed",
    ),
    "arch": BnaiComponent(
        name="A.R.C.H",
        role="Branch and development history",
        branch_name="A.R.C.H",
        repo_branch_status="installed",
    ),
    "lydite": BnaiComponent(
        name="Lydite",
        role="Testing vault",
        branch_name="Lydite-Test-Vault",
        repo_branch_status="installed",
    ),
    "veraphify": BnaiComponent(
        name="Veraphify",
        role="Verification tooling",
        branch_name="Veraphify",
        repo_branch_status="installed",
    ),
    "code_stack": BnaiComponent(
        name="Code Stack",
        role="Development workflows and tech stewardship",
        branch_name="Code-Stack",
        repo_branch_status="installed",
    ),
    "readme_hq": BnaiComponent(
        name="README HQ",
        role="Documentation provenance and structure",
        branch_name="readme-hq",
        repo_branch_status="installed",
    ),
}


def validate_bnai_activation(
    profile_name: str,
    requested: Iterable[str],
    extra_schema_tokens: int,
) -> dict[str, object]:
    """Validate opt-in BNAI runtime activation against the <25% context ceiling."""
    if extra_schema_tokens < 0:
        raise ValueError("extra_schema_tokens must be >= 0")
    profile = get_profile(profile_name)
    unique = sorted(set(requested))
    for key in unique:
        if key not in BNAI_COMPONENTS:
            raise ValueError(f"Unknown BNAI component: {key!r}")
        if BNAI_COMPONENTS[key].repo_branch_status != "installed":
            raise ValueError(f"BNAI component {key!r} is not installed yet")

    total = profile.base_prompt_tokens + extra_schema_tokens
    ceiling = int(profile.context_window * BUDGET_FRACTION)
    if total >= ceiling:
        raise BudgetExceededError(
            f"BNAI activation estimate ({total} tokens) meets or exceeds "
            f"{int(BUDGET_FRACTION * 100)}% ceiling ({ceiling} tokens) for {profile.name!r}"
        )
    return {
        "profile": profile.name,
        "activated": unique,
        "total_tokens_est": total,
        "budget_limit": ceiling,
        "status": "PASS",
    }
