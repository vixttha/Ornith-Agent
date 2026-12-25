#!/usr/bin/env python3
"""Reconcile results.json from scripts/verify_windows_live.ps1 for v0.0.2 gating.

Strictly rejects dry-run outputs, unredacted paths/tokens, missing issues,
unknown source commits, non-runtime evidence claiming pass, missing exit codes
for subprocess-backed checks, `pending_live_run`, or `unresolved_failure`
before reporting `READY_FOR_V0_0_2`.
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
NON_RUNTIME_EVIDENCE = frozenset({
    "config_only",
    "env_only",
    "manual_required",
    "not_implemented",
    "skipped",
    "missing",
    "runtime_reproduced",
    "partial_persistence",
    "partial_runtime",
    "contention_blocked",
    "incomplete",
})
SUBPROCESS_REQUIRED_EXIT_ISSUES = frozenset({1, 2, 3, 10})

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

    source_commit = data.get("source_commit")
    if mode == "live_local":
        if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
            errors.append(f"Invalid or unknown source_commit in live_local mode: {source_commit!r}")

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
        status = row.get("status")
        ev_kind = row.get("evidence_kind")
        timed_out = row.get("timed_out")
        exit_code = row.get("exit_code")

        if disp not in ALL_DISPOSITIONS:
            errors.append(f"Issue #{num}: invalid disposition {disp!r}")
        if isinstance(num, int):
            by_num[num] = row

        # Never allow missing/weak evidence to claim a passing disposition.
        if disp in ("fixed", "verified_workaround"):
            if ev_kind in NON_RUNTIME_EVIDENCE:
                errors.append(f"Issue #{num}: evidence_kind {ev_kind!r} cannot support disposition {disp!r}")
            if status != "pass":
                errors.append(f"Issue #{num}: status {status!r} cannot support disposition {disp!r}")
            if timed_out is True:
                errors.append(f"Issue #{num}: timed_out=True cannot support disposition {disp!r}")
        elif disp == "documented_upstream_blocker":
            if ev_kind in ("missing", "skipped", "not_implemented", "runtime_reproduced"):
                errors.append(
                    f"Issue #{num}: evidence_kind {ev_kind!r} lacks verified upstream attribution for {disp!r}"
                )

        if mode == "live_local" and disp in PASSING_DISPOSITIONS and num in SUBPROCESS_REQUIRED_EXIT_ISSUES:
            if not isinstance(exit_code, int) or isinstance(exit_code, bool):
                errors.append(f"Issue #{num}: missing integer exit_code")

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
        "source_commit": source_commit,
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
