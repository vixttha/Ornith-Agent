# Ornith-Agent Master Roadmap

Ornith-Agent is a **local-first optimization layer**, not a cloud platform or standalone agent harness. Its purpose is to make existing coding agents work reliably and efficiently with local models on a person's own computer.

This document defines **9 post-`v0.0.1` stages (10 versions total: `v0.0.1`–`v0.1.0`)**, architectural contracts locked before `v0.0.3`, support tiers, explicit non-features, and measurable exit gates.

---

## 1. Non-Features (Scope Guardrails)

These stay out of scope across all versions unless explicitly approved by the owner:

- No standalone agent harness or inside-the-loop agent orchestration.
- No silent cloud fallback, central database, or paid infrastructure requirement.
- No modification of upstream agent binaries or source trees.
- No root/admin requirement, fan control, or hidden background daemon.
- No default MCP/plugin bloat (lean defaults remain mandatory).
- No GitHub dependency for everyday local operation.

---

## 2. Architecture Contracts Locked Before `v0.0.3`

1. **Stdlib-Python core + thin OS wrappers:** Starting in `v0.0.3`, core logic (hardware detection, optimization, budgeting, policy checks, runtime/agent adapters) lives in **Python 3.12 standard library modules**. OS scripts (`.ps1`/`.cmd` on Windows, `.sh` on macOS/Linux) are thin launchers only.
2. **Coupled optimization contract:** The `v0.0.3` profile generator accepts `(hardware_spec, model_spec) -> runtime_profile` from day one (even while only `ornith-1.5:9b` is supported in `v0.0.3`) so `v0.0.4` plugs in without refactoring.
3. **Poly-strict offline gate:** Every version adds its invariants to [scripts/check_policy.py](../scripts/check_policy.py) and stdlib unit tests before live hardware testing.
4. **3-part SemVer only:** Use `vX.Y.Z` with standard prerelease tags (`-dev`, `-alpha`, `-beta`, `-rc.1`). Do not introduce 4-part version identifiers.

---

## 3. Support Tiers

To prevent verification matrix explosion (`OS × GPU × RAM × model × runtime × agent`), every claim must carry an explicit tier:

| Tier | Meaning | Evidence required |
|---|---|---|
| **Tier 1 (verified)** | Tested directly with recorded hardware, versions, and receipts | Live run on reference machine + CI offline checks |
| **Tier 2 (best-effort)** | Uses standard interfaces; not continuously tested by maintainer | Community report or isolated synthetic check |
| **Tier 3 (experimental)** | Unverified backend, OS, model, or client combination | Explicitly labeled experimental / unverified |

---

## 4. Product Version Pipeline & Exit Gates

| Version | Stage | Status | Purpose & Bounded Scope | Measurable Exit Gate | `Provenistem` Features |
|---|---|---|---|---|---|
| `v0.0.1` | Foundation | Released (`2ce403b`) | Connect Ollama to Codex CLI, Claude Code, and Hermes Desktop without building a harness. | Setup script, isolated launchers, offline Windows smoke test, initial 16K benchmark. | `FEAT-000001`–`000003`, `000005`, `000007` |
| `v0.0.2` | Reliability | Alpha (`v0.0.2-alpha`) | Harden policy checks, offline contracts, and diagnose real client failures (`#1`–`#10`). | All offline checks pass (`check_policy.py`, `unittest`, `Smoke.ps1`). Each `#1`–`#10` dispositioned on Windows as **fixed**, **verified workaround**, or **documented upstream blocker** (upstream bugs must not deadlock `v0.0.3`). | `FEAT-000004`, `000006`, `000008`–`000019` |
| `v0.0.3` | Mechanical hardware optimization | Proposed | Core Python `(hardware_spec, model_spec) -> runtime_profile`: detector, resource analyzer, optimizer, benchmark engine, optional read-only pre/between-run thermal abort check (**no fan control, root, or daemon**). | Deterministic unit tests on synthetic hardware specs; valid profile emitted for reference GTX 1660 SUPER 6 GB; Tier 1 benchmark rerun reproducible. | `FEAT-000020`, `000021` |
| `v0.0.4` | Model compatibility | Proposed | Support multiple model sizes, quantizations (e.g., dense 9B vs. MoE 35B-A3B), reasoning flags, context windows, and compatible runtimes via the `v0.0.3` contract. | Offline compatibility matrix tests pass; at least two distinct model specs validated on Tier 1 hardware without modifying existing aliases. | `FEAT-000005`, `000021` |
| `v0.0.5` | Agent compatibility | Proposed | Standardize explicit compatibility adapters (Codex CLI, Claude Code, Hermes, OpenCode, or others) for tools, context, compaction, and config isolation. | Adapter contract tests pass offline; each Tier 1 client keeps isolated home, lean defaults, and loopback-only endpoints. | `FEAT-000002`–`000004`, `000011`–`000016` |
| `v0.0.6` | Cross-platform portability | Proposed | Verify the stdlib-Python core and thin OS wrappers on Windows, macOS (Apple Silicon / supported Intel), and Linux. | CI matrix passes offline tests on Windows, Linux, and macOS; Tier 1 vs. Tier 2/3 platforms labeled honestly. | `FEAT-000024` |
| `v0.0.7` | BNAI integration | Proposed | Split into (a) **repo-level branches** (already installed: `A.R.C.H`, `Provenistem`, `Lydite-Test-Vault`, `Veraphify`; `Code Stack` and `README HQ` pending) and (b) **opt-in, budget-gated runtime activation** for local agents. | Activation stays opt-in, mechanical, and strictly below `#8`'s `<25%` initial context ceiling; zero default prompt bloat. | `FEAT-000022` |
| `v0.0.8` | Execution management | Proposed | **External coordination only:** single-flight lockfile (prevent `16K ↔ 65K` reload thrash), bounded timeouts, read-only health checks, safe shutdowns, and optional external scheduler compatibility. No inside-the-loop agent orchestration. | Deterministic contention/timeout tests pass offline; concurrent client invocation fails bounded or queues cleanly without corrupting profiles. | `FEAT-000016`, `000023` |
| `v0.0.9` | Release hardening | Proposed | Clean install, upgrade, uninstall, backward compatibility, security/privacy review, regression suite, and **license review**. | Clean-room install/upgrade/uninstall verified; zero leaked paths/secrets; **explicit owner decision recorded on `PolyForm-Strict-1.0.0` vs. open-source license before `v0.1.0`**. | `FEAT-000025` |
| `v0.1.0` | Public foundation | Proposed | First broadly usable release matching its declared license and support tiers. | All `v0.0.9` gates green; reproducible release artifacts; honest Tier 1–3 support matrix and known limits published. | `FEAT-000025` |

---

## 5. License Note

`main` currently uses the [PolyForm Strict License 1.0.0](../LICENSE) (`PolyForm-Strict-1.0.0`): source-available for **noncommercial use**, with no modification or redistribution rights without separate permission. Before `v0.0.9` / `v0.1.0`, the owner must confirm whether `v0.1.0` remains source-available / noncommercial or adopts a different license for broader public reuse and contribution.

---

## 6. Mechanical Release Pipeline

Every version follows the same sequential single-lane pipeline (no multi-agent requirement, no paid infrastructure, no model-driven release authority):

1. **Head** — Define scope, contracts, and measurable acceptance criteria.
2. **Worker** — Implement approved requirements on a topic branch.
3. **Validate** — Run `scripts/check_policy.py`, stdlib `unittest`, and `tests/Smoke.ps1` (local + GitHub Actions).
4. **Internal Auditor** — Challenge evidence, check boundaries, confirm zero scope creep or config drift.
5. **Head** — Reconcile results and authorize PR merge / release candidate.
6. **Release candidate (`-rc.1`)** — Package and verify clean offline state.
7. **Local verification** — Run bounded tests on real Tier 1 hardware.
8. **Release (`vX.Y.Z`)** — Publish verified version tag and release notes.

---

## 7. Local vs. Cloud Responsibilities

| Responsibility | Local PC | Free GitHub Runners |
|---|:---:|:---:|
| Model inference & live client runs | Yes | No |
| Hardware benchmarking & GPU tuning | Yes | No |
| Optional read-only thermal checks | Yes | No |
| Offline unit tests & policy validation | Yes | Yes |
| Release packaging & repo verification | Yes | Yes |

---

## 8. Version Naming

| Example | Meaning |
|---|---|
| `v0.0.3-dev` | Active development |
| `v0.0.3-alpha` | Initial offline functionality implemented |
| `v0.0.3-beta` | Feature-complete, undergoing verification |
| `v0.0.3-rc.1` | First release candidate |
| `v0.0.3` | All exit gates passed |
