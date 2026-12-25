"""Verify adopter-owned frozen README archives at an exact Git commit.

This verifies inventory and bytes, not owner authority, external claims or publication.
It does not write, create records, or require README HQ's historical Git objects.
"""
import argparse
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import sys

from hq_data import GitTree, SHA, parse_json

INDEX = "versions/index.json"
VERSION = re.compile(r"v[0-9]+(?:\.[0-9]+){2,3}")
DIGEST = re.compile(r"[a-f0-9]{64}")


def verify(tree):
    data = parse_json(tree.read(INDEX), INDEX)
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("invalid archive index schema")
    records = data.get("records")
    if not isinstance(records, list):
        raise ValueError("records must be an array")
    expected = {INDEX}
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("invalid archive record")
        version = record.get("version")
        if not isinstance(version, str) or not VERSION.fullmatch(version) or version in seen:
            raise ValueError("invalid or duplicate archive version")
        seen.add(version)
        if record.get("status") not in ("accepted", "published"):
            raise ValueError(f"{version}: expected accepted or published status")
        for key in ("target_commit", "publication_commit"):
            value = record.get(key)
            if key == "publication_commit" and record["status"] == "accepted" and value is None:
                continue
            if not isinstance(value, str) or not SHA.fullmatch(value):
                raise ValueError(f"{version}: invalid {key}")
        files = record.get("files")
        if not isinstance(files, dict) or not {"README.md", "CHANGELOG.md"} <= set(files):
            raise ValueError(f"{version}: README and CHANGELOG required")
        for name, digest in files.items():
            path = PurePosixPath(name)
            if (not name or path.is_absolute() or path.as_posix() != name
                    or any(part in (".", "..") for part in path.parts)
                    or "\\" in name or ":" in name or any(ord(c) < 32 for c in name)):
                raise ValueError(f"{version}: invalid archive file path")
            full = f"versions/{version}/{name}"
            if full in expected or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                raise ValueError(f"{version}: invalid or duplicate digest")
            expected.add(full)
            if sha256(tree.read(full)).hexdigest() != digest:
                raise ValueError(f"{full}: archived bytes differ")
    actual = {name for name in tree.entries() if name.startswith("versions/")}
    if actual != expected:
        raise ValueError("archive inventory mismatch: " + repr(sorted(actual ^ expected)))
    return len(records), len(expected) - 1


def verify_continuity(tree, previous):
    """Check prior accepted archive records against a reviewed ancestor."""
    if not isinstance(previous, str) or not SHA.fullmatch(previous):
        raise ValueError("previous archive must be a full commit SHA")
    baseline = GitTree(tree.root, previous)
    tree.git("merge-base", "--is-ancestor", baseline.commit, tree.commit)
    verify(baseline)
    count, files = verify(tree)
    old = parse_json(baseline.read(INDEX), INDEX)["records"]
    current = {r["version"]: r for r in parse_json(tree.read(INDEX), INDEX)["records"]}
    for record in old:
        version = record["version"]
        candidate = current.get(version)
        if candidate is None:
            raise ValueError(f"{version}: previously accepted archive missing")
        expected = dict(record)
        if record["status"] == "accepted" and candidate["status"] == "published":
            if record.get("publication_commit") not in (None, candidate["publication_commit"]):
                raise ValueError(f"{version}: prior publication identity changed")
            expected.update(status="published", publication_commit=candidate["publication_commit"])
        if candidate != expected:
            raise ValueError(f"{version}: prior archive record changed")
        for path in record["files"]:
            name = f"versions/{version}/{path}"
            if baseline.entries()[name] != tree.entries()[name]:
                raise ValueError(f"{name}: prior archive object changed")
    return count, files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--previous", help="reviewed full prior archive commit for continuity comparison")
    args = parser.parse_args()
    try:
        tree = GitTree(args.repo, args.ref)
        count, files = verify_continuity(tree, args.previous) if args.previous else verify(tree)
    except (ValueError, KeyError, OSError, TypeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"{tree.commit}: {count} archive record(s), {files} frozen files; bytes and inventory verified")
    if args.previous:
        print(f"Continuity against {args.previous} verified; owner authority and remote publication remain unverified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
