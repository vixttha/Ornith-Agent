# README HQ v0.0.7 — standalone package

**Development candidate: existing PolyForm Strict 1.0.0 and supplemental permissions take effect upon authorized publication. Do not install or redistribute this candidate as a release.**

**Install only from an authorized [official release](https://github.com/vixttha/README-HQ/releases) after verifying its source tag and SHA-256 checksum. A source checkout does not establish publication.**

This isolated package contains the consumer README reader, evidence receipts, first-action demonstration and public learning intake from the pinned v0.0.6.140 publication candidate. Historical source snapshots, prebuilt Graphify maps, development plans and project archives remain in the upstream repository at the exact source revision. Those historical records are not included in this tree. The optional Graphify compiler is included for adopter-owned evidence.

## First useful result

For an authorized package checkout, use Git and Python 3.11 or newer. From this package root, run:

```sh
python -m pip install --require-hashes -r tools/requirements.txt
python examples/first_action_demo.py first-action-evidence
```

The example creates a disposable Git repository and three receipts (passing, failing and unchecked). The output directory must not already exist. No target project is changed.

## Audit a repository

```sh
python tools/check_readme_hq.py --repo /path/to/project --ref HEAD --receipt audit.json
```

Replace the path with an authorized checkout's Git root. Select an exact commit for durable evidence. Always supply `--repo` in this package: the no-argument HQ archive checks intentionally require the original source workspace and are not standalone capabilities. Use `--profile reference` for reference-only projects. See the [local authoring guide](README-GUIDE.md) and [upstream authoring guide](https://github.com/vixttha/README-HQ/blob/43e29074099742a2c73741176286a44ccdf861a1/README-GUIDE.md) for smoke specifications and limits; upstream archive and publication commands do not apply to this package.

## Author and archive your README

Use the [local authoring guide](README-GUIDE.md) and [archive starter](templates/README.md) to create project-owned drafts, accepted versions and publication records without importing another project's history. Verify committed frozen README bytes and asset inventory with the [portable archive checker](templates/README.md#verify-frozen-archives).

## Learn and preserve evidence

Use [learning intake](learning/README.md) with an independently pinned [Technique Library](https://github.com/vixttha/README-HQ/tree/README-Technique-Library). Keep project-specific receipts in the adopter's own workspace. Browse historical [version records](https://github.com/vixttha/README-HQ/blob/43e29074099742a2c73741176286a44ccdf861a1/versions/README.md) and [Graphify maps](https://github.com/vixttha/README-HQ/blob/43e29074099742a2c73741176286a44ccdf861a1/graphify-hq/README.md) in the original repository. Build fresh adopter-owned evidence with the optional [Graphify kit](graphify-hq/template/v0.0.8/README.md) on the documented Linux environment. Rebuilding the inherited historical maps remains an upstream capability. The [portable archive check](templates/README.md#verify-frozen-archives) verifies adopter-owned frozen bytes and complete inventory at an exact commit; original historical source-provenance validation remains upstream.

## Status and rights

See [distribution inventory](DISTRIBUTION.json), [reuse terms](REUSE.md) and [agent instructions](AGENTS.md). The owner approved [PolyForm Strict 1.0.0](LICENSE) for the exact covered material and the separate [supplemental notice](NOTICE.md), effective only upon authorized publication. The owner selected the full package, including the optional Graphify kit. [Separate exact-path installation permissions](licensing/APPROVED-SCOPE.json) cover owner-held rights in that kit, shared policy and lockfiles, without relicensing third-party dependencies or narrowing prior grants. No distribution of uncleared third-party expression is authorized. Verify the actual official release and applicable reuse terms before installing.

The [engineering laws](ENGINEERING-LAWS.md) also apply to this independent package.
