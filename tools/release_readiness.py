"""Offline release hardening & v0.1.0 readiness evaluator (v0.0.9 / v0.1.0).

Explicitly distinguishes offline readiness (files, docs, policy, license present)
from owner/live release gates (Windows live verification and v0.1.0 license
decision). Never reports `READY_FOR_PUBLIC_V0_1_0` while live gates are open.
"""

from __future__ import annotations

from pathlib import Path

REQUIRED_DOCS: tuple[str, ...] = (
    "LICENSE",
    "README.md",
    "CONTRIBUTING.md",
    "BENCHMARKS.md",
    "AGENTS.md",
    "docs/ROADMAP.md",
    "docs/codex-compaction-blocker.md",
    "docs/windows-live-checklist.md",
)

REQUIRED_CORE_MODULES: tuple[str, ...] = (
    "scripts/check_policy.py",
    "tools/registry.py",
    "tools/measure_budget.py",
    "tools/compaction_guard.py",
    "tools/hardware_optimizer.py",
    "tools/model_catalog.py",
    "tools/agent_adapters.py",
    "tools/platform_support.py",
    "tools/bnai_manifest.py",
    "tools/coord_lock.py",
    "tools/release_readiness.py",
)


def evaluate_release_readiness(
    root: Path,
    *,
    offline_checks_passed: bool,
    live_windows_gate_verified: bool = False,
    license_v0_1_0_decision_recorded: bool = False,
) -> dict[str, object]:
    missing_docs = [rel for rel in REQUIRED_DOCS if not (root / rel).is_file()]
    missing_modules = [rel for rel in REQUIRED_CORE_MODULES if not (root / rel).is_file()]

    offline_ready = offline_checks_passed and not missing_docs and not missing_modules
    public_ready = offline_ready and live_windows_gate_verified and license_v0_1_0_decision_recorded

    if public_ready:
        status = "READY_FOR_PUBLIC_V0_1_0"
    elif offline_ready:
        status = "READY_FOR_OFFLINE_RC"
    else:
        status = "BLOCKED_OFFLINE_GATES"

    return {
        "status": status,
        "offline_ready": offline_ready,
        "public_v0_1_0_ready": public_ready,
        "missing_docs": missing_docs,
        "missing_modules": missing_modules,
        "pending_owner_gates": [
            name
            for name, ok in (
                ("live_windows_gate_verified", live_windows_gate_verified),
                ("license_v0_1_0_decision_recorded", license_v0_1_0_decision_recorded),
            )
            if not ok
        ],
    }
