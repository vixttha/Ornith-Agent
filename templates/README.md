# Adopter documentation workspace

Start with a blank project-owned history. Create a separate working directory for each proposed documentation version and retain the owner-accepted bytes and associated assets.

Record the documentation version, target repository and exact commit, source evidence, selected technique IDs and their library revision, validation result and limitations, owner acceptance reference, and publication commit when applicable. Never invent approval or release status.

Suggested structure (illustrative):

```text
workspace/
  VERSION/
    DRAFT.md
    EVIDENCE.json
versions/
  VERSION/
    README.md
    CHANGELOG.md
```

Keep a local index of accepted versions and publication status. Preserve old records during upgrades. Project records are adopter-owned and are not part of the neutral distribution. Historical archive provenance and historical Graphify evidence stay upstream; the portable verifier checks the adopter-owned inventory and frozen bytes.

## Verify frozen archives

Use the documentation repository root as `--repo`, with every tracked file under `versions/` indexed. Use version names such as `v1.2.3` (or `v1.2.3.4`), lowercase 40-hex Git commit IDs, and lowercase 64-hex SHA-256 digests.

Copy the [blank archive index](archive-index.json) into `versions/index.json` in your project-owned documentation workspace. For each accepted version, add a record with `version`, `status` (accepted or published), `target_commit` (full Git SHA), and `files` (relative paths within the version folder to SHA-256 of frozen bytes, including README.md and CHANGELOG.md). A published record also requires `publication_commit`. Include every archived asset. Commit the records and files, then run from the toolkit root:

```sh
python tools/check_archive.py --repo /path/to/docs-workspace --ref HEAD
```

This checks the exact committed inventory and byte digests without external archives. It does not authenticate the stated target/publication commits, owner decision, or external evidence, nor prove continuity from a previous archive. Preserve prior reviewed Git commits and confirm those facts separately.
