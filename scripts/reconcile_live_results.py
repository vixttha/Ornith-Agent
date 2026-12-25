#!/usr/bin/env python3
"""Reconcile results.json from scripts/verify_windows_live.ps1 for v0.0.2 gating.

Strictly rejects dry-run outputs, unredacted paths/tokens, missing issues,
`pending_live_run`, or `unresolved_failure` before reporting `READY_FOR_V0_0_2`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REQUIRED_ISSUES = tuple(range(1, 11))
PASSING_DISPOSITIONS = frozenset({"fixed", "verified_workaround", "documented_upstream_blocker"})
ALL_DISPOSITIONS = PASSING_DISPOSITIONS | frozenset({"unresolved_failure", "pending_live_run"})

LEAK_PATTERNS = (
    ("windows_user_path", re.compile(r"C:\\Users\\(?!<REDACTED>)", re.IGNORECASE)),
    ("macos_user_path", re.compile(r"/Users/(?!<REDACTED>)[^/\s\"']+")),
    ("token_leak", re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})\b")),
)


def _iter_strings(obj: object):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_strings(k)
            yield from _iter_strings(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_strings(item)


def reconcile(data: dict) -> dict:
    errors: list[str] = []
    mode = data.get("mode")
    if mode not in ("dry_run", "live_local"):
        errors.append(f"Invalid mode: {mode!r}")

    all_text = "\n".join(_iter_strings(data))
    for label, pat in LEAK_PATTERNS:
        if pat.search(all_text):
            errors.append(f"Unredacted sensitive pattern detected: {label}")

    rows = data.get("issues")
    if not isinstance(rows, list):
        return {"status": "BLOCKED", "ready_for_v0_0_2": False, "errors": [*errors, "issues must be a list"]}

    by_num: dict[int, dict] = {}
    for row in rows:
        num = row.get("issue")
        disp = row.get("disposition")
        if disp not in ALL_DISPOSITIONS:
            errors.append(f"Issue #{num}: invalid disposition {disp!r}")
        if isinstance(num, int):
            by_num[num] = row

    missing = [n for n in REQUIRED_ISSUES if n not in by_num]
    if missing:
        errors.append(f"Missing required issues: {missing}")

    pending = [n for n in REQUIRED_ISSUES if n in by_num and by_num[n]["disposition"] == "pending_live_run"]
    unresolved = [n for n in REQUIRED_ISSUES if n in by_num and by_num[n]["disposition"] == "unresolved_failure"]

    if mode == "dry_run":
        errors.append("dry_run results cannot satisfy live v0.0.2 acceptance gates")

    ready = not errors and not pending and not unresolved
    return {
        "status": "READY_FOR_V0_0_2" if ready else "NOT_READY_FOR_V0_0_2",
        "ready_for_v0_0_2": ready,
        "mode": mode,
        "source_commit": data.get("source_commit"),
        "pending_issues": pending,
        "unresolved_issues": unresolved,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile verify_windows_live.ps1 results.json.")
    parser.add_argument("results_json", type=Path, help="Path to results.json")
    args = parser.parse_args(argv)
    data = json.loads(args.results_json.read_text(encoding="utf-8-sig"))
    summary = reconcile(data)
    print(json.dumps(summary, indent=2))
    return 0 if summary["ready_for_v0_0_2"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
