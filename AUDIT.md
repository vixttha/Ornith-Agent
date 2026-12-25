# Run and refresh Code Stack

## First run

Provide a Git repository, a ref, and an output directory. Code Stack resolves the ref to a commit, classifies tracked entries, detects known manifests and first-party sources, and generates the three outputs described in the [README](README.md). A GitHub origin contributes exact-commit source links. Other Git repositories still get source paths and blob IDs. Use `--project` to set a stable display name across differently named local clones. A hosted run can set `--template-commit` to the full archive pin.

Each candidate is a draft recommendation. **Keep** favors an observed implementation, **adopt** nominates a candidate for a specified unmet role, **defer** calls for more evidence or a concrete requirement, and **drop** identifies a known mismatch for a role. A finding of co-located languages and manifests does not prove a dependency or deployed use. The inventory uses file patterns and executable shebangs, so generated paths outside recognized conventions may need review. CI definitions indicate intended checks. Use actual job logs for runtime claims.

## Add a future requirement when you know it

The first scan needs no configuration. Pass `--context goals.json` if you want it to compare languages for a planned capability. Each goal has a component path, role, and requirement.

~~~json
{
  "goals": [
    {"component": "preview", "role": "browser", "need": "Preview exported assets without opening the desktop application"}
  ]
}
~~~

Role IDs and their comparison catalogs are in [language_profiles.py](tools/language_profiles.py). Add a goal where the tree lacks evidence for a planned component. Put project information suitable for the output audience in the context file.

## Record an owner decision

Add `--approve decisions.json` on the approved source commit to record explicit decisions. The recommendation continues to show the tool's judgment. An approval must identify a candidate in the generated report.

~~~json
[
  {"component": ".", "role": "cli", "language": "Python", "action": "keep", "reason": "Preserve the shared command and library code"}
]
~~~

## Rerun

~~~sh
python3 tools/stack.py --repo /path/to/project --ref main \
  --previous /path/to/previous/code-stack.json --out /path/to/new-review
~~~

Rerunning into the same output directory automatically uses its prior registry. Earlier context is reused when available. To replace it, pass a new context file. To clear planned work, pass a file containing an empty goals array. The new registry carries earlier owner decisions and marks them for review if recommendation evidence or a recommendation changes. Decisions also remain visible when the component or candidate disappears. If the earlier commit is unavailable, Git path comparisons are incomplete and fingerprints still surface recommendation changes. The receipt hashes detect a report and registry that came from different write attempts. Retain or archive the generated registry to supply it on future runs.

## Public CI and migration

[workflow.example.yml](workflow.example.yml) is an optional workflow for a public repository. Place it in its default branch to use the manual trigger. It reads the triggering commit and retains the resulting report. The template archive workflow checks the portable kit on multiple pinned projects.

The [legacy audit tool](tools/audit.py) and its tests are included for existing schema 2 registries. Run a new review to generate schema 3. Carry any earlier owner decision with explicit approval input on its corresponding recommendation. Schema 2 records remain readable through the legacy entry point and as their original archival evidence.

## Foundation operating boundary

Before invoking the existing engine, follow [AGENTS.md](AGENTS.md), [WORKFLOW.md](WORKFLOW.md) and [LIFECYCLE.md](LIFECYCLE.md). The command is an inherited mechanical capability, not a new Layer 4 CLI product. Source-only reasoning is permitted when compute is unavailable; disclose that the command did not run. Keep outputs disposable until authorized state publication. Read [state/README.md](state/README.md) for authority and receipt checks. The inherited audit, scanner and recommendation semantics remain unchanged; v0.0.3.2 adds discovery and targeted verification.

## v0.0.3.2 — Advanced Technology Discovery (review candidate)

The additive `technology_discovery` section (schema 1 inside registry schema 3) records stable ecosystem-qualified technologies, existing component associations, dependency scopes, and committed path/blob/source evidence. Eleven categories are declared; database and communication protocol have reserved coverage, not detectors. Unknown package classification is null, and runtime/installed versions are unknown. No target code is executed, no package installation, network resolution, transitive resolution or lockfile parsing occurs. The inherited language comparison engine and its approval fingerprints retain v0.0.3 semantics; package_version identifies v0.0.3.2 separately.

Supported content: PEP 621 direct and optional Python dependencies; four package.json dependency scopes; simple Cargo dependency tables; direct go.mod requirements. Runtime constraints and recognized package/build tools, CI and deployment path signals, Godot marker, paired Unity markers and inherited Blender integration signal are bounded static evidence. Unsupported declaration forms (including URLs, aliases, conditionals, workspace/target inheritance, indirect Go dependencies and unsupported manifests), malformed inputs, unknown classifications and conflicting observations are diagnosed; they are not evidence of absence. Content limits: 256 KiB per manifest, 32 nesting levels, 16,384 parsed nodes, 2,048 manifests, 16,384 distinct evidence observations and 2,048 diagnostics. Coverage is explicitly partial when diagnostics or limits apply. Safe bounded name/version/path forms only; no arbitrary configuration snippets or credential-bearing URLs in new fields. Do not place secrets in names, paths or syntactically valid version fields. Existing legacy fields remain unchanged. Do not infer actual deployment, installed versions or runtime use from markers or declarations.

Older schema 3 registries remain valid previous-review inputs. An older writer may omit the additive section; never use it to overwrite newer canonical state without owner review. The legacy schema 2 auditor is unchanged. The generated receipt binds the same output files and source/template pins; success is not runtime validation.

## v0.0.3.3 — Component-Level Technology Intelligence (review candidate)

Additive `component_intelligence` schema 1 inside registry schema 3 derives component profiles, boundary basis, technology associations and conservative role signals from the same pinned inventory and discovery. Existing component ownership and recommendation semantics remain authoritative. Root fallback and goal-influenced ownership are conventions, not established architecture. Planned goals reference the existing component/role key, not implemented source. Static containment and shared identity do not establish runtime dependencies. Category and scope signals are not runtime responsibility; unresolved roles, malformed and conflicting evidence, reserved coverage and limits remain visible. Exact source/path/blob/locator evidence is retained, with output caps of 2048 profiles, 16384 association units and 2048 diagnostics. No target execution or network resolution. See [frozen plan](https://github.com/vixttha/Code-Stack/blob/728d80a7f2439d342d4d1e2e0173dfb6e675c9ce/context/ideas/IDEA-000004.md) and [issue #7](https://github.com/vixttha/Code-Stack/issues/7). All owner decisions and prior registry compatibility remain separate. No runtime, release or installation authorization is asserted.
