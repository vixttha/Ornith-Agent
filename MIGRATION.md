# Migrate an earlier Code Stack installation

Run the new [one-run review](AUDIT.md) at the source ref you want to assess. It generates a new schema 3 registry and leaves your archived reports available at their original commits. Transfer earlier owner decisions with the approval input after checking their component and role in the new report.

For a schema 2 installation, keep using the legacy auditor with the existing registry. A [schema 2 example](registry.example.json) is included for reference. Follow the archived [v0.0.2 migration guide](https://github.com/vixttha/Code-Stack/blob/0d291a47f5ab8f6ea3f9b64aecc82aa3617be052/v0.0.2/MIGRATION.md) if you need to update a schema 1 registry for the legacy entry point.

## v0.0.3.1 foundation

No schema 3 or legacy schema 2 engine changes. Preserve original registries and receipts at their exact revisions. Initialize a reviewed separate installation using [LIFECYCLE.md](LIFECYCLE.md), then import only authorized project-owned records with checked provenance. Existing evidence is not automatically fresh. Do not change historical licenses; see [NOTICE.md](NOTICE.md).
