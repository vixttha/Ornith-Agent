# Author and maintain a project README

Use this local guide with the pinned consumer reader. Start by reading the target's actual instructions, source, version information and existing documentation. Record its repository, ref and full commit. Choose one first useful task for the intended reader.

| Step | Review |
| --- | --- |
| Orient | Explain the project and its present maturity; distinguish released functionality from plans. |
| Start | Document prerequisites, working directory, exact command and recognizable outcome. |
| Navigate | Give humans and agents role-specific routes, descriptive links, headings and useful image alternatives. |
| Verify | Check links, media, documented commands and the actual evidence supporting claims. |
| Archive | Preserve the accepted draft, associated assets, version identity, source revision and validation evidence. |
| Publish | Promote only the owner-accepted draft, verify the destination and record the publication commit separately. |

Use the [Technique Library](https://github.com/vixttha/README-HQ/tree/README-Technique-Library) at a reviewed exact revision when selecting practices; record IDs and rationale. No external companion product is required for manual authoring or local consumer validation.

## Construct and improve a README

Resolve the target's exact commit and applicable instructions. Inspect real entry points, dependencies, capabilities, tests and release evidence. Separate source observations, verified behavior, plans and unknown claims. Identify the reader's first useful task and success signal.

For a new page, write the real purpose, prerequisites, first action, expected result, relevant next steps, support and terms. For an existing page, compare the original and candidate reader routes; retain accurate content, working links, branding, notices and examples. Repair the underlying reader problem rather than impose a template. Use relative links within the checkout and immutable source links for other revisions.

When useful, consult the [pinned library v0.1.11](https://github.com/vixttha/README-HQ/tree/792c4647fe7746206acf68627e82adaff1af7013). Choose one technique for one gap, a combination for a reader journey or adapt a preset for broader needs. Resolve active steps in order, omit overlaps and irrelevant practices, retain selected IDs, exact library and target commits, rationale and observed outcome. The library is optional. The [public learning intake](learning/README.md) supports all three selection types; never share private evidence.

Compare original and committed candidate from the package root:

```sh
python tools/check_readme_hq.py --repo TARGET_GIT_ROOT --ref ORIGINAL_SHA --receipt before.json
python tools/check_readme_hq.py --repo TARGET_GIT_ROOT --ref CANDIDATE_SHA --receipt after.json
```

Use `--draft` only for tracked working-tree content. Commit new files on the authorized working branch before exact-revision checks. Distinguish discovery, advertised action execution and agent handoff. Linking to instructions does not prove a fresh-agent trial; unrelated command success does not prove the advertised action. Verify actual claims and visual presentation independently.

## First action

From the package root, with Git and Python 3.11 or newer:

```sh
python -m pip install --require-hashes -r tools/requirements.txt
python examples/first_action_demo.py first-action-evidence
```

Inspect the generated passing, failing and unchecked receipts. The example is disposable and does not execute target project code.

## Review a consumer

```sh
python tools/check_readme_hq.py --repo /path/to/project --ref HEAD --receipt audit.json
```

Replace the path with the authorized Git root and select the exact commit you intend to review. Use `--subproject` for a nested package and `--profile reference` for a reference-only README. Use `--draft` only for tracked working-tree files at HEAD. Exit 1 means a reported error; exit 2 means required validation is incomplete. Read the receipt for actual outcomes and unchecked observations, rather than treating exit 0 as full coverage.

A first-action spec is JSON with the full target `commit`, an `argv` array, and `expected` containing an exit code plus an output marker or file outcome. Run only reviewed commands with the caller's permissions; opt in to network probes explicitly. Use `--smoke` and `--require-smoke` where an actual successful first action is necessary. Do not expose private evidence or raw command output publicly. For the complete smoke specification, see the [pinned original guide](https://github.com/vixttha/README-HQ/blob/43e29074099742a2c73741176286a44ccdf861a1/README-GUIDE.md).

## Maintain adopter-owned history

Keep a separate adopter-owned README workspace. Use [the archive starter](templates/README.md) to distinguish working drafts, accepted archives and published homepages. Do not copy foreign records or merge the toolkit branch into product source. For adopter-owned frozen archives, follow the [archive verifier instructions](templates/README.md#verify-frozen-archives) to check the exact committed inventory and byte digests. Archive authoring remains manual; the verifier does not authenticate owner approval or remote publication. Without an explicit prior commit it checks only the selected archive inventory and bytes. Use `python tools/check_archive.py --repo TARGET_DOCS_ROOT --ref CANDIDATE_SHA --previous PRIOR_ACCEPTED_SHA` to compare a committed archive with its reviewed ancestor. It detects changed or removed prior records, including rehashed replacements, and permits new versions and recording publication of accepted versions. Owner authority and remote publication remain independent. The inherited historical provenance checks and rebuilding historical Graphify maps remain upstream-only.

Use the project’s actual name and approved visual identity. Do not invent a logo, mascot, wordmark or other branding. Keep companion products out of illustrative dependency diagrams. When the target has independent BNAI branch tools, list the actual durable branch names, verified local branch destinations and responsibilities in a separate directory; do not imply runtime dependency or write authority. Omit absent, retired and temporary review branches from the active directory.

## Install on a dedicated target branch

The revised package retains the existing license and supplemental permissions, effective upon authorized publication. Do not install or redistribute a development candidate as an approved release.

Use the reviewed full source SHA, not a moving branch tip. Before copying or publishing files, confirm that applicable reuse terms authorize the installation. A trial or review-only licensing draft grants no additional rights. Verify an official published release and its exact source tag and checksum before installation; until then, use a separate authorized source checkout for read-only audits.

The root checkout is the development and historical archive workspace, not the adopter package. The [standalone package](README.md) is the isolated payload. Use the official release ZIP and checksum when available; source extraction below is for authorized exact-revision verification and is not publication.

For an authorized fresh installation, confirm that the target's dedicated `readme-hq` branch is absent and that the target worktree is clean. Record the target product HEAD. Download the versioned ZIP and matching `.zip.sha256` file from the [official releases](https://github.com/vixttha/README-HQ/releases), and record the full source commit named in the release. For v0.0.7, verify the actual archive hash with Python (works on Windows and Linux):

```sh
python -c "import hashlib,pathlib; p=pathlib.Path('README-HQ-v0.0.7.zip'); h=hashlib.sha256(p.read_bytes()).hexdigest(); assert h == pathlib.Path(str(p)+'.sha256').read_text().split()[0], 'checksum mismatch'; print(h)"
python -m zipfile -e README-HQ-v0.0.7.zip EMPTY_DESTINATION
```

For a later version, substitute its exact version in both filenames. Confirm the official tag points to the recorded commit. For authorized source-byte comparison, fetch that approved full commit to a separate source checkout and extract only its `distribution/` tree into a different empty directory:

```sh
git -c core.autocrlf=false -c core.eol=lf archive --format=zip --output=readme-hq-verified-source.zip APPROVED_SHA:distribution
python -m zipfile -e readme-hq-verified-source.zip EMPTY_DESTINATION
```

Replace APPROVED_SHA with the approved full SHA and EMPTY_DESTINATION with a new empty directory. Run the source-extraction commands in the separate source checkout. The ZIP extraction route works with Git and Python on Windows and Linux; before creating the dedicated branch, compare every extracted byte and required file mode with the source tree. Do not install if the source is review-only. Check the extracted inventory against the exact Git tree and applicable notices. Create an orphan `readme-hq` branch in a separate disposable clean clone under the target's authorized Git procedure (for example, `git switch --orphan readme-hq`). Confirm its index and working directory contain no inherited product files before copying the extracted package. Commit only the extracted package and verify the resulting tree; never run cleanup on the product checkout. Do not copy the root developer tree, historical foreign snapshots, or another project's workspace. Do not overwrite a pre-existing installation or adopter-owned records. Record the source and target commits, authorization, inventory, and verification results. Keep the product branch unchanged. Push only with explicit owner permission and applicable distribution rights.
