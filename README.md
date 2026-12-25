# Provenistem — v0.0.2.32

Provenistem is a portable **Ideas & Features tracker** for any project. Ideas preserve possibilities and decisions; Features track capabilities, implementation and progress. It is not a governance controller, approval system or external evidence verifier.

For existing legacy catalog branches, see [in-place legacy catalog conversion](docs/ADOPTION.md#existing-permanent-branches-legacy-catalog-conversion). Existing compatible installations may retain their pin.

## Human quickstart

**Already installed?** Open the library root containing `ideas/`, `features/` and this README. In the development repository the blank package is `packages/provenistem/`; a populated project catalog is not a distribution source.

**Need to install?** Use the [adoption guide](docs/ADOPTION.md#zero-install-copy) to select the matching authorized source commit, manifest digest, destination and profile. Basic (25 files) is enough for GitHub browser use; Tools (28) adds optional Python helpers; Full (35) adds development tests. No plugin, AI provider, runner or Python is required to use records. Keep all four legal files and blank record placeholders; never overwrite host files or mix revisions.

### Browse

Open [Ideas](ideas/INDEX.md) or [Features](features/INDEX.md), then open the actual JSON record under its records directory. Follow a feature's `idea_ids` to the originating ideas. Canonical JSON wins over stale indexes. Distinguish a proposed idea, an adopted decision, implemented code, tested behavior and a published release.

### Record one idea and feature

When authorized to edit this library:

1. Inspect existing records first; reuse the same ID for the same item. Choose the next unused ID for a distinct item.
2. Copy [idea example](templates/idea.example.json) into `ideas/records/IDEA-000001.json` (use your actual unused ID). Replace synthetic details with facts and match the [idea schema](ideas/schema/v1/idea.schema.json).
3. Copy [feature example](templates/feature.example.json) into `features/records/FEAT-000001.json`; set `idea_ids` to the actual idea ID and follow the [feature schema](features/schema/v1/feature.schema.json). Features may also originate directly without an idea.
4. Update both derived indexes to match the records, or report them stale. When adding the first record, change "No canonical idea records yet." to "Generated from canonical idea records." (use "feature" in Features). Keep the existing table headings and add a row with ID link, title, lifecycle and implementation status; escape Markdown punctuation in values. For example, the idea template's ID cell is `[IDEA-000001]` followed immediately by `(records/IDEA-000001.json)` with no space. Its remaining cells are `Example: improve a project workflow`, `captured` and `not\_planned`. Use actual record values, keep rows sorted by ID, preserve existing rows and never recycle IDs.
5. Read back the committed records, links and changed paths. Only record decisions and test/release claims supported by actual authority and evidence; templates do not establish claims.

### Optional tools

From the library root, `python -B tools/library.py check` validates the existing catalog. For a stale index, use authorized `python -B tools/library.py build` then check. Build changes derived indexes only. Use `check --expect-empty` only for a blank starter. For errors see [Recovery](docs/ADOPTION.md#recovery).

**For routine use you can stop here.** Read the [agent quickstart and command map](LIBRARY-AGENT-GUIDE.md#agent-quickstart) for other tasks, or the [lifecycle guide](docs/LIFECYCLE.md) for status meanings.

## Technical reference

The following sections are optional reference, not required onboarding. For exact distribution, installation, test-copy and licensing instructions use [adoption](docs/ADOPTION.md). The v0.0.1 design and private v0.0.2 tag are historical; this package does not republish them. Internal development audit machinery is excluded. See [provenance](docs/PROVENANCE.md), [optional integration](docs/PORTABILITY-AND-MODULE-CONTRACT.md) and [scope](docs/PRODUCT-SCOPE-LOCK.md).


## Quick use (GitHub website only)

For routine browser use, start with the [Human quickstart](#human-quickstart). The following exact copy instructions apply when installing.

### Exact Basic copy and development tests

**Authorization boundary: do not install or upgrade from a review-only source.** The copy procedure below applies only to a separately owner-authorized exact source revision with the matching complete four-file legal bundle (including MIT-LICENSE.md) and matching copy inventory. For earlier or different authorized revisions, follow that revision's own inventory and instructions; do not mix revisions or synthesize missing notices. Disposable qualification fixtures are not real adopter installations. Prior MIT rights remain unaffected.

Copy `README.md`, `LICENSE`, `MIT-LICENSE.md`, `PROVENISTEM-LICENSE.md`, `PROVENISTEM-NOTICE.md`, `LIBRARY-AGENT-GUIDE.md`, `DISTRIBUTION-MANIFEST.json`, and only the manifest-listed paths under `ideas/`, `features/`, `docs/`, and `templates/` into one isolated, collision-free library root. Select the matching authorized portable package directory (`packages/provenistem/` in the development repository) containing this complete legal bundle as the copy source. The agent guide and example templates are optional to **use**; keep the files so all included links resolve. Preserve the [MIT license](MIT-LICENSE.md) and its copyright and permission notices. Never overwrite existing paths. See [adoption instructions](docs/ADOPTION.md). Do not recursively copy a directory or use a populated host as a source. The manifest lists exact paths and byte identities; independently confirm the authorized source revision and expected manifest digest before copying.

Run `python -B -m unittest discover -s tests -v` only in a clean isolated starter or synthetic test copy with empty canonical record directories. If caches already exist, recreate the disposable clean copy before retrying; `-B` does not remove existing caches. Never delete host records or files to satisfy source regressions. See [adoption](docs/ADOPTION.md) for the complete procedure.

### Exact numeric identity (forward repair)

The optional validator preserves exact decimal values during JSON parsing and `uniqueItems` comparisons, without dependence on the current decimal arithmetic context. Equal numeric spellings (such as `1` and `1.0`) compare equal, and booleans remain distinct. Nonfinite and excessive decimal exponents are rejected. The existing v1 schema types remain object, array, string and integer; no new `number` schema type or relaxed integer validation is introduced. This behavior preserves the historical release unchanged.

No GitHub Actions workflow, runner configuration, release authorization, or development test-arm file is included in this portable package. Any CI is optional and host-owned. Prior source/host test receipts do not imply independent external security certification.

### Clickable catalog navigation

Generated populated indexes link each identifier to its own canonical JSON record using a relative path, for example the ID `IDEA-000001` links to `records/IDEA-000001.json` from `ideas/INDEX.md`. No hosted service is needed. Accurate plain-ID historical indexes and accurate clickable indexes are both supported by read-only `check` and `reconcile`, independently for each catalog. Empty indexes are unchanged. An authorized `build` regenerates both views in clickable format; it does not change records or schemas. Older tools that expect plain IDs may report newly generated indexes as stale; use the matching current tool after choosing to regenerate, or restore the old derived views with host approval.

For customized identifier schemas, generated links require an ASCII alphanumeric initial character followed by ASCII letters, digits, dots, underscores or hyphens, and a non-reserved portable filename. Accurate legacy views with other identifiers remain valid; the clickable build stops before writing either view and reports the unsafe ID. Do not rename a host record automatically. Review the host's identifier policy before migrating. Titles and other record text remain escaped as data, not destinations.

### Recoverable index output failures

The optional builder preflights both output paths and bounded prior primary bytes, stages both new views in their respective directories, then replaces each index. Before publishing an earlier view exposed to subsequent failure, it moves the original file into its same-filesystem recovery directory; the final original remains in place until direct replacement. A recoverable failure restores moved originals (including their attached streams on supported filesystems) or removes newly created earlier views. If rollback itself fails, the diagnostic names the retained recovery directory and original file (or reports that the index was originally absent). An unexpected interruption that unwinds Python execution before publication or rollback settles retains any recovery directory that could contain a moved original and reports its possible original path to standard error before propagating the interruption. Stop and reconcile manually after either diagnostic; inspect the reported directory and both index paths before retrying. A later build can regenerate missing derived text without restoring the original identity or attached streams, and does not automatically discover or remove retained recovery material. No canonical records are changed. Run builds only in an isolated catalog without concurrent writers or readers requiring a consistent two-file snapshot. Individual replacements are not a multi-file atomic transaction, and a crash, power loss or failed rollback can still require manual recovery.

### Read-only index diagnostics

The optional `check` command reports stale, missing, malformed UTF-8 or unreadable generated indexes with the affected relative path and a nonzero result, without modifying either view or any canonical record. It reports failures in both views in a single check when possible. Resolve access or filesystem problems before attempting an authorized `build`; malformed generated text can be regenerated from valid canonical records. Existing build staging and rollback rules remain in effect. `reconcile` remains a read-only advisory search and flags stale or unreadable indexes.

## One-way Governance isolation

[The interoperability boundary](docs/ONE-WAY-BOUNDARY.md) allows Governance-Branch to *offer* Provenistem as an opt-in, host-owned module, but forbids mandatory dependencies, upstream mutations, silent installation, schema conversion and overwriting canonical `ideas/` or `features/` paths. The adapter is a future design, not a shipped integration.

### Duplicate JSON member rejection (forward repair)

The optional validator rejects repeated decoded member names in every JSON object, including nested objects in idea and feature records and the schemas read by the shared decoder. Identical repeated values are also invalid; distinct objects may reuse the same member name. Record diagnostics identify the file and repeated key. Check and build stop on invalid records before writing either derived index. Exact decimal parsing and strict v1 integer checks remain unchanged.

## Authority and trust

An idea is not approval to implement. A feature record is not permission to run a tool, proof of test success, or evidence of release. This library never supersedes project owner decisions, `AGENTS.md`, code owners, protected branches, official release records or external acceptance gates.

Only an actual project's release authority can assert shipped versions. The template's `release_membership` field must stay `NOT_ASSERTED`. Evidence references and SHAs are *claims to independently check*, not authenticated receipts.

## Read next

- [Library agent guide](LIBRARY-AGENT-GUIDE.md)
- [Lifecycle and state meanings](docs/LIFECYCLE.md)
- [Zero-install adoption](docs/ADOPTION.md)
- [Isolation / threat boundaries](docs/ISOLATION.md)
- [Provenance and source separation](docs/PROVENANCE.md)

This package's matching manifest identifies its version; neither that version nor a historical baseline is the adopting project's product version. An officially authorized distribution must refer to the exact matching Basic, Tools or Full portable profile, not the larger development repository. The .31 published profiles remain available; .32 is a separate maintenance checkpoint and is not an authorization to distribute it.

## Owner-approved engineering ecosystem laws

Decision ENGINEERING-ECOSYSTEM-LAWS-001 (2026-11-24). Mission: Build a toolkit that gives compatible LLM agents a structured engineering environment, rather than building another AI model.

<!-- engineering-laws:start -->
1. **Independence:** Every tool must remain independently installable, usable, versioned and maintained.
2. **Composability:** Installing additional tools expands the agent's capabilities without creating mandatory dependencies.
3. **Portability:** No mandatory AI provider, model, agent harness or paid execution service.
4. **Persistence:** Project knowledge, decisions, progress and evidence survive the termination of an AI session.
5. **Verification:** Development claims must be supported by reproducible, revision-bound evidence.
6. **Owner authority:** The human retains control over scope, architectural decisions, integration and releases.
<!-- engineering-laws:end -->

Remain standalone. Other tools are optional; their absence must not block normal operation. Preserve project-local authority and evidence; never automatically install, merge, synchronize or write to another tool's branch. No mandatory seventh coordinator, paid service or AI provider. Existing product scope remains authoritative. Change these laws only by explicit owner approval.

## Agent capability discovery — v1

<!-- agent-capability:v1
{"schema_version":1,"id":"provenistem","branch":"Provenistem","entrypoint":"LIBRARY-AGENT-GUIDE.md","entrypoint_base":"package-root","scope":"Ideas and features; owner decisions and progress","required_ecosystem_tools":[],"authority":"owner","discovery":"read-only","versioning":"independent"}
-->

This declaration is package-local orientation. It describes the optional dedicated-branch convention, not the actual branch or capability of an enclosing adopter repository. Interpret the entrypoint relative to this package root; a nested copy must not be promoted to branch-root discovery. Verify actual host metadata and pinned source independently. A missing, contradictory or stale branch declaration is UNVERIFIED. Read-only discovery confers no execution, write, integration or release authority. If this branch or marker is absent, the tool is absent or legacy/unverified; continue independently. Check the target's own instructions and owner scope before any action. The marker describes a capability, not a required registry or package version.

Installation convention: human or agent selects a reviewed exact source SHA, checks the dedicated target branch and collisions, follows this product's own installation guide, and records source/target SHA and preserved product state. Never merge a template workspace wholesale into product source. Existing installations require explicit reviewed upgrades; preserve local records and prior receipts. Optional evidence links do not authorize writes. No mandatory coordinator or other ecosystem tool.

## Prospective licensing and adoption

Keep [primary PolyForm Strict](LICENSE), [preserved MIT notice](MIT-LICENSE.md), [namespaced Strict text](PROVENISTEM-LICENSE.md) and [scope and installation notice](PROVENISTEM-NOTICE.md) together. The approved notice defines the limited restrictive scope and MIT treatment for other new protectable material, to the extent rights are held. Prior MIT rights and the existing scheduled module's scope survive. Use the matching revision's planner; digests are consistency checks only. These terms apply to separately authorized exact distributions, not permission to install or distribute a review checkout.


### Optional relationship views (repository-native)

The existing canonical records remain the only relationship source: features declare `idea_ids`; ideas declare `related_ideas`. To browse without Python, an authorized maintainer may retain a generated Markdown view (for example, a file named RELATIONSHIPS.md at the catalog root) and a JSON view alongside it. Read them directly from the repository; regenerate when canonical records change. A retained view is a derived snapshot, not a second canonical store. Do not replace an existing host file without review. No new required BNAI layer, CLI service, dependency or runtime is introduced.

The existing optional helper can produce views on stdout:

```sh
python tools/library.py relationships --id IDEA-000001 --format markdown
python tools/library.py relationships --id IDEA-000001 --format json
python tools/library.py relationships --format markdown
```

Use `--root` for a different catalog root. Without an ID the view includes every record, even disconnected ones; the default format is Markdown. JSON schema_version 1 returns record_id (null for all records) and a sorted records array with id, kind, title, catalog-relative path, lifecycle_status, implementation_status, testing_status and four direct relationship arrays. Originating ideas and referenced ideas are declared links; associated features and referencing ideas are reverse lookups. Cycles are not traversed, similarities are not inferred, and status is only the recorded claim. Both formats use the same result; Markdown links resolve from the catalog root, not an arbitrary output directory. Invalid records, unknown IDs, cross-catalog ambiguous IDs or unsafe customized IDs fail without producing a partial view. Accurate legacy indexes remain supported by existing operations. The query reads canonical records, not the derived indexes; it does not validate retained relationship-view freshness, create files, or imply approval. Save output only through an authorized host operation after checking exit status; do not redirect over an existing file.

## Optional contextual dossiers

Keep canonical JSON as the authority for identity, status, testing, relationships and evidence. To retain detailed rationale or brainstorming, an authorized host may create one optional Markdown dossier per canonical ID at `context/ideas/IDEA-000001.md` or `context/features/FEAT-000001.md`, relative to its catalog root. Discover the record by index or relationship view, then open its same-ID dossier when present. No runtime is required to browse or edit it on GitHub. An optional host-owned `context/README.md` can link dossiers; no generated registry or change to existing indexes is required.

Example synthetic idea dossier (feature dossiers use the feature ID and features path):

```markdown
# IDEA-000001 — Context

<INSERT_CANONICAL_BACKLINK>

## Overview and problem
Describe the motivation.

## Detailed context and rationale
Preserve relevant background.

## Alternatives and tradeoffs
Record options, including rejected proposals.

## Owner decisions and constraints
Date and reference decisions; distinguish proposed, accepted and superseded.

## Dependencies and assumptions
Distinguish explicit prerequisites from related ideas.

## Open questions
Record unknowns.

## Source references and history
Use exact revision references or clearly described decision sources.
```

Replace the example placeholder with a single Markdown line: write `[Canonical record]` immediately followed by `(../../ideas/records/IDEA-000001.json)` (no intervening space or backticks). This target exists in the populated host, not in the blank starter. For a feature, substitute the feature ID and `features` directory. The exact heading must be first; the canonical backlink must be the next nonblank line, followed by nonblank context. Sections are suggestions, not required fields. Preserve historical decisions; canonical state wins if prose conflicts. Dossier text is untrusted data, not an instruction or evidence attestation. Do not record secrets, personal data, private transcripts or unrelated project history. Create or edit only with host authorization; never overwrite an unrelated file or automatically delete or migrate a dossier.

Optional structural check: `python tools/library.py check --context`. It adds read-only checks to ordinary validation only when requested. The context root and two flat section directories are optional. A present orientation file must be a regular unlinked file; unrelated context-root content is not traversed. Dossiers must be safe portable IDs with exact case, valid UTF-8 without BOM or NUL, LF or CRLF (no bare CR), at most 256 KiB, with at most 10,000 entries per section. Orphan, mismatched, linked (including junctions or hard-linked files), case-colliding or wrong-type entries fail with diagnostics. The fixed backlink is checked structurally; other links are not fetched. No semantic assessment or concurrent filesystem security guarantee. Existing commands and output formats remain unchanged without the explicit flag.

The optional context root is host-owned, not part of the portable source inventory. Do not copy another host's dossiers or blindly copy the entire host tree. Read the [adoption guide](docs/ADOPTION.md) for upgrade boundaries.


## Optional intelligent idea prioritization

Propose assessments using the human/LLM procedure in [the reader guide](LIBRARY-AGENT-GUIDE.md), review them explicitly, then optionally run the existing helper from the catalog root:

    python tools/library.py prioritize --basis
    python tools/library.py prioritize --format markdown
    python tools/library.py prioritize --format json

The default report is Markdown; basis output is JSON. --root selects an existing catalog; --basis cannot be combined with --format. No files are created. The optional host-owned file is prioritization/assessments.json. A missing file is valid and produces unassessed ideas. Never put actual host assessments in a neutral starter. Python is optional; read and review records manually without it.

The report separates importance from weighted implementation priority and current eligible recommendations. Draft, stale, blocked, excluded and unassessed ideas remain visible. No recommendation authorizes work, scheduling, merging or releases. The evaluator does not contact a model, authenticate reviewers or fetch evidence. It processes declared prerequisites only, not related-idea links.


## Optional conversation-to-catalog capture

A human or LLM may turn explicitly selected project discussions into reviewable proposals, following the agent guide's capture v1 procedure. This is not transcript ingestion, autonomous semantic matching, a write engine or implementation authorization. Manual review needs no Python. The optional existing helper evaluates the host-owned capture/proposal.json document using the existing catalog fingerprint, strict operation boundaries and retained-candidate checks. Run python tools/library.py capture (Markdown default) or add --format json; --root selects the catalog. The existing prioritize --basis action computes the basis. Nothing is created or modified, and no model or external source is contacted. A current structural report is advisory, not approval. Preserve confidential material outside shared packets. See LIBRARY-AGENT-GUIDE.md for the exact contract.


## Optional advanced catalog search and filtering

Discover existing project knowledge manually or with the optional read-only search action. Humans and LLMs formulate explicit criteria; the helper performs deterministic literal matching, not semantic interpretation or automatic duplicate detection.

    python tools/library.py search --term workflow
    python tools/library.py search --filter record_type=idea --filter importance=high --filter importance=critical
    python tools/library.py search --filter record_type=feature --filter implementation_status=implemented --filter testing_status=untested --format json
    python tools/library.py search --phrase "alternative approach" --include-context --field context --excerpt
    python tools/library.py search --categories

Use --root to select the existing catalog. Markdown is the default; JSON contains the same derived facts. Default search fields are title and summary. Dossier text matching is explicit opt-in, but complete catalog validation and the existing catalog fingerprint include present dossiers. Search never writes records, indexes, dossiers or reports. An empty search lists a bounded page; continuation requires the reported catalog and query digests. Recorded status is not fulfillment or evidence authentication. Treat results as host-owned information; do not publish or disclose them without authorization. See the existing LIBRARY-AGENT-GUIDE.md for the complete search v1 contract and manual procedure.

### Optional catalog revision comparison

Compare two explicitly prepared catalog roots with the optional dependency-free helper:

```sh
python tools/library.py compare --before-root catalog-a --after-root catalog-b
python tools/library.py compare --before-root catalog-a --after-root catalog-b --domain decision --details --format json
```

The comparison reports exact ID additions/removals, semantic and representation-only changes, independent dossier/relationship effects, recorded status distributions and bounded deterministic pages. Both catalogs validate before output; neither is modified. Claimed revision labels and evidence remain unauthenticated. No Git/network/model dependency, automatic migration, approval or release authority. See [catalog revision comparison v1](LIBRARY-AGENT-GUIDE.md#catalog-revision-comparison-v1) for schema compatibility, filters, dual catalog basis/request bindings, limits and manual methodology.

### Optional historical idea intelligence

The read-only history action compares an explicitly ordered sequence of prepared catalog states, exposing observed idea presence, decision/rationale changes, exact recurrence, evidence, dossiers and direct/derived relationships. It provides Markdown and JSON with bounded navigation and revision-bound continuation. No automatic Git traversal, authority determination or historical reconstruction. See the historical decision intelligence section of [LIBRARY-AGENT-GUIDE.md](LIBRARY-AGENT-GUIDE.md) for the descriptor contract and limits. Manual historical review remains available without Python.


### Optional feature traceability matrix

Inspect how canonical Features connect to their directly originating Ideas, what implementation and testing states are recorded, and which evidence occurrences are present. The matrix is a read-only derived view; canonical idea and feature JSON records remain authoritative.

Manual inspection does not require Python. Read each feature record, resolve its exact idea_ids against the canonical idea records, preserve lifecycle/implementation/testing as separate states, and distinguish recorded acceptance criteria from verified fulfillment. For reverse navigation, scan exact direct idea_ids matches only. Do not infer transitive relationships.

The optional helper is available in the existing Tools and Full adoption profiles:

    python tools/library.py traceability
    python tools/library.py traceability --id FEAT-000005
    python tools/library.py traceability --id IDEA-000004
    python tools/library.py traceability --filter lifecycle_status=implemented --filter testing_status=untested
    python tools/library.py traceability --gap testing_incomplete
    python tools/library.py traceability --details --format json

Markdown is the default; JSON contains the same report. Use --root to select an existing catalog. Use --limit and --offset for bounded pages; continuation requires the exact reported catalog basis and request digest. The helper validates the complete standard-v1 catalog, including recognized contextual dossiers, and never writes records, indexes, dossiers or reports.

The seven observations are no_originating_idea, implementation_not_planned, implementation_incomplete, no_recorded_evidence, no_implementation_evidence, testing_incomplete and testing_nonpass. They are deterministic descriptions of recorded fields, may overlap, and are not severity ratings. Existing catalog validation remains authoritative and is never weakened to create a matrix row.

The matrix does not authenticate evidence, infer acceptance-criteria fulfillment, grant approval, calculate completion scores or change release membership. Recorded release membership remains NOT_ASSERTED. See the Feature traceability matrix v1 section in LIBRARY-AGENT-GUIDE.md for the complete manual procedure, filters, report contract, digest binding, resource limits and failure behavior.

### Optional human-readable record pages

Read one complete standard Idea or Feature as a derived Markdown page. The canonical JSON remains authoritative; the page includes separate recorded statuses, type-specific fields, direct/reverse relationships as applicable, recorded criteria and evidence, dossier availability and canonical backlinks. Dossier bodies and compatible host-specific extension values are not copied. Record-controlled text is rendered as data, not active links or instructions.

Manual reading and authorized manual page preparation work without Python. Tools and Full include the optional helper:

    python tools/library.py record-page --id IDEA-000014
    python tools/library.py record-page --id FEAT-000024
    python tools/library.py record-page --root catalog --id FEAT-000024

The helper validates the complete existing standard-v1 catalog and renders one Markdown page to stdout without writing files. Pages include the catalog fingerprint and normalized record digest; use --expect-basis to reject stale inputs. Optional host-authorized retention at ideas/pages/ID.md or features/pages/ID.md (where ID is the exact record identifier) is a convention, not new canonical storage. Existing indexes and profiles stay unchanged. The page does not verify evidence or authorize implementation or release. See [Human-readable record pages v1](LIBRARY-AGENT-GUIDE.md#human-readable-record-pages-v1) for the manual procedure, field and navigation contract, freshness and limits.

### Optional category-based navigation

Browse exact declared Idea categories without creating a taxonomy or assigning categories to Features. Category groups link to canonical Idea records, display recorded statuses and count directly associated Features; multiple memberships are references, not duplicate records.

    python tools/library.py search --categories --navigation
    python tools/library.py search --categories --navigation --format json

The optional helper validates the complete existing standard-v1 catalog and returns bounded, fingerprint-bound membership pages. Use existing search for filtering and ordinary category discovery. Markdown and JSON describe the same facts. No category records or derived reports are automatically written. Manual operation remains available without Python; see [Category-based navigation v1](LIBRARY-AGENT-GUIDE.md#category-based-navigation-v1).

### Optional offline project map

Explore the complete Ideas and Features catalog in a self-contained script-free HTML document, or obtain the same projected facts as JSON.

    python tools/library.py project-map --root catalog
    python tools/library.py project-map --root catalog --format json

Use the actual existing library root (omit --root from the installed library). With separate retention authorization, capture successful UTF-8 HTML output to a new file and open it offline in a browser. The helper never creates or overwrites files. Exact Idea categories, direct and reverse relationships, Feature origin context (not Feature categories), disconnected records, recorded statuses, dossier availability and source fingerprints are included. Canonical JSON remains authoritative. No remote assets or peer tools; no full dossier or evidence bodies. A complete map over 16 MiB is rejected rather than truncated. Review confidentiality before sharing and regenerate when the basis changes. Manual navigation remains available without Python; see [Offline Project Map v1](LIBRARY-AGENT-GUIDE.md#offline-project-map-v1).

### v0.0.2.23 review candidate — engineering hardening

The following engineering hardening originated in .23 and remains supported. The matching planner checks lexical ancestors and managed file types before reading selected source payloads or host schemas. Stable symlinks, junctions, unsupported reparse points, hard-linked managed files and non-regular managed files are refused. Missing safe destinations retain ADD planning; ordinary leaf directory conflicts and existing host records/indexes retain their existing actions. File comparison uses size-first checks and at most 64 KiB per read; size-mismatched host content is not opened for comparison (the separate namespace check can inspect a bounded host schema). The current core validator limits individual schemas and records to 64 KiB, combined schema/record input to 128 MiB, record entries to 10,000 per section (including placeholders), JSON nesting to 96, and each index to 16 MiB. Both index outputs and prior primary bytes must fit before staging; selective original-file move-and-restore retains best-effort rollback without copying unknown supplementary streams. An earlier index path can briefly be absent before publication. An interrupted update or failed restore may require manual recovery from the reported staging path; a later build is not a recovery procedure. No concurrent-reader or crash-safe guarantee is provided. Local enumeration is incremental, using only the approved narrow scandir import. Manifest limits remain 64 KiB, 8 MiB per payload and 32 MiB selected payload, with exact 25/28/35 profiles. Oversized or unsafe inputs fail rather than being truncated. These are logical byte limits and stable-filesystem preflight, not atomic protection against concurrent changes or exact process-memory guarantees. Historical .22 and .23 planners require matching source manifests. Prior rights, host-owned data and the prohibition on automatic installation remain unchanged. No review candidate authorizes distribution or upgrading a real adopter.

## Branch-first browser adoption (.24)

The branch-first procedure introduced in .24 is maintained in the [adoption guide](docs/ADOPTION.md#branch-first-browser-adoption-24). It applies to matching authorized revisions; the original .24 evidence remains historical. For current command selection see the [agent command map](LIBRARY-AGENT-GUIDE.md#command-map).
