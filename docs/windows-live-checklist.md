# Windows Live Verification Checklist (`v0.0.2` Gate)

Run these bounded checks on your Windows PC using a **disposable folder and synthetic inputs only**. Never commit personal paths, tokens, session logs, or model weights. Keep offline CI results strictly separate from live results.

## Automated One-Command Pipeline

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\path\to\Ornith-Agent\scripts\verify_windows_live.ps1" -IncludeLiveClientProbes -TimeoutSec 90
```

Works from any working directory (repo root is resolved relative to the script). Prints `[1/10]`–`[10/10]` progress, checks `/api/ps` resource contention before each local model probe, runs strictly sequentially, kills the full process tree on timeout, and writes redacted outputs to `%TEMP%\ornith-live-verify-<timestamp>\`:
- `results.json` (machine-readable `#1`–`#10` results)
- `report.md` (human-readable table)
- `evidence-receipt.json` (SHA-256 digests compatible with `Lydite-Test-Vault` and `Veraphify`)

To validate without running live client probes, pass `-DryRun`. Reconcile with:

```powershell
python3 scripts/reconcile_live_results.py "<OutDir>\results.json"
```

## Pre-check (read-only)

```powershell
.\Ornith.ps1 Check
ollama --version
ollama ps
```

Record Windows build, Ollama version, GPU/RAM, client versions (`codex`, `claude`, `hermes`), active alias, effective context length, KV cache type, and GPU layer split.

## Per-issue checks

- **#7 (`q8_0` cold-start & cache drift):** Run isolated loopback tests for `f16` vs `q8_0` with `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`. Record first request and steady-state rates separately; confirm effective cache type and layer count in server output without changing the shared server by default.
- **#9 (Ollama MLX startup diagnostic):** Capture redacted startup output, version, and backend (`llama.cpp` vs other). Confirm whether `CHECK failed: mlx_compile_cache_new_` affects serving without deleting model files.
- **#8 (Live `prompt_eval_count`):** Run one fresh short prompt in `ornith-codex` and `ornith-claude`. Compare Ollama's reported `prompt_eval_count` against the offline heuristic estimates (`3200` / `2800` in `tools/measure_budget.py`).
- **#1 (Codex sandbox file reads):** In a disposable folder with `input.txt`, test a fresh read and a resumed read with `ornith-codex.cmd exec --skip-git-repo-check`. Confirm an out-of-scope read stays denied. Keep `sandbox_mode = "workspace-write"` and `[windows].sandbox = "unelevated"`.
- **#2 (Codex CLI `0.180.0` hooks check — Option A):** Inspect `codex features list` and Codex CLI hook docs/flags on Windows **without permanently enabling hooks**. Record whether a supported pre/post-compaction abort hook exists.
- **#3 (Claude Code repetitive-input output cap):** Send a bounded synthetic repetitive log + one-word ack prompt under `ornith-claude.cmd`. Confirm generation terminates cleanly with a bounded timeout and leaves the protected fixture unchanged.
- **#4 (Claude Code compaction trigger):** Run `ornith-claude.cmd` against a synthetic mock endpoint to observe the actual compaction trigger token count (confirm it fires near `11,000`, not `22,000`) and verify resumed instructions stay under `16,384` tokens.
- **#6 (Hermes auxiliary calls & reloads):** Measure Hermes title/auxiliary call latency separately. Confirm `auxiliary.compression.provider: main` has no cloud fallback and run one client at a time to avoid `16K <-> 65K` reloads.
- **#5 (Hermes Desktop GUI chat):** Open Hermes Desktop, record effective working directory, run a new chat, a scoped file read, and a resumed turn with a corrected instruction.
- **#10 (Post-restart release gate):** Reboot Windows, re-run `.\Ornith.ps1 Check`, run `.\Ornith.ps1 Setup` twice confirming existing files are preserved, verify profile isolation, and confirm all three clients respond on their pinned aliases. Only tag full `v0.0.2` once `#10` passes.
