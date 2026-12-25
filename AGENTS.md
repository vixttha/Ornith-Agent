# README HQ standalone package — agent entry

Read [README.md](README.md), [REUSE.md](REUSE.md) and [DISTRIBUTION.json](DISTRIBUTION.json). Confirm official publication, exact source tag and checksum before installation; a source checkout alone does not establish publication. Read [the scoped notice](NOTICE.md). The package is separate from product and archive branches. Use one agent in Head → Worker → Validate → Internal Auditor → Head order. Resolve source and target commits separately. Do not infer write, distribution or release authority. Use only authorized public GitHub-hosted runners for public checks. Keep private records private. Always use an explicit consumer repository with the reader; the inherited historical archive checks belong to the pinned upstream source; use `tools/check_archive.py` for adopter-owned frozen byte and inventory checks. Follow the [local construction guide](README-GUIDE.md#construct-and-improve-a-readme) and distinguish discovery, execution and handoff. Use the [archive continuity mode](README-GUIDE.md#maintain-adopter-owned-history) with a reviewed prior commit. Report actual checks and gaps. Do not overwrite adopter-owned records.

## Owner-approved engineering ecosystem laws

Read [ENGINEERING-LAWS.md](ENGINEERING-LAWS.md).

<!-- engineering-laws:start -->
1. **Independence:** Every tool must remain independently installable, usable, versioned and maintained.
2. **Composability:** Installing additional tools expands the agent's capabilities without creating mandatory dependencies.
3. **Portability:** No mandatory AI provider, model, agent harness or paid execution service.
4. **Persistence:** Project knowledge, decisions, progress and evidence survive the termination of an AI session.
5. **Verification:** Development claims must be supported by reproducible, revision-bound evidence.
6. **Owner authority:** The human retains control over scope, architectural decisions, integration and releases.
<!-- engineering-laws:end -->

## Agent capability discovery — v1

<!-- agent-capability:v1
{"schema_version":1,"id":"readme-hq","branch":"readme-hq","entrypoint":"AGENTS.md","scope":"Documentation authoring and version history","required_ecosystem_tools":[],"authority":"owner","discovery":"read-only","versioning":"independent"}
-->

A compatible agent may enumerate the target repository's branch refs, resolve this branch to a commit, and read its entry point at that exact commit. Read-only discovery confers no execution, write, integration or release authority. If this branch or marker is absent, the tool is absent or legacy/unverified; continue independently. Check the target's own instructions and owner scope before any action. The marker describes a capability, not a required registry or package version.

Installation convention: human or agent selects a reviewed exact source SHA, checks the dedicated target branch and collisions, follows [this package's installation guide](README-GUIDE.md#install-on-a-dedicated-target-branch), and records source/target SHA and preserved product state. Never merge a template workspace wholesale into product source. Existing installations require explicit reviewed upgrades; preserve local records and prior receipts. Optional evidence links do not authorize writes. No mandatory coordinator or other ecosystem tool.

