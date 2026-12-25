# Contributing to Ornith-Agent

Pick an [open issue](https://github.com/vixttha/Ornith-Agent/issues) and comment with the behavior you plan to test. Use a topic branch or a fork and open a pull request against `main`. Include the issue number, the change, the commands you ran and any remaining limits.

## Offline development

You can test setup without a GPU, models, client accounts or an Ollama server. Run from the repository root on Windows.

```powershell
python3 scripts/check_policy.py
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 -m tools.measure_budget --profile codex
powershell.exe -NoProfile -File .\tests\Smoke.ps1
git diff --check
```

`scripts/check_policy.py` verifies profile schemas, cross-file context agreement, launcher guardrails, loopback endpoints, pinned CI actions, and privacy/secret exclusions using only the Python standard library. `tools.measure_budget` computes a heuristic offline estimate (`ceil(utf8_bytes / 4)`, not a guaranteed upper bound) of synthetic schema growth on top of assumed client baselines against the strict `<25%` context ceiling. The Windows smoke test uses a temporary data directory and a mock Ollama API to check read-only inspection, alias creation, repeat setup, config preservation, context agreement and conflict handling. GitHub Actions runs these checks on pushes and pull requests.

## Real client checks

Use a disposable folder and synthetic files. Record the Windows build, client versions, alias, actual context, cache type and GPU split. Distinguish fresh and resumed sessions. Bound generation and elapsed time. Stop a stalled test and record the last successful step.

Keep personal paths, session histories, tokens, private logs and model weights out of commits and issue reports. Use small redacted excerpts. Avoid changes to global client settings or sandbox permissions.

For profile changes, keep the alias context, catalog and client settings consistent. Update the smoke test and relevant documentation. For performance claims, include the prompt, sample count, hardware and individual results.
