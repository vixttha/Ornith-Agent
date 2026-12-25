#!/usr/bin/env python3
"""Read-only, no-clobber adoption/upgrade preflight.

Never copies, modifies, deletes or overwrites host or source files.
Only the selected candidate is inspected; no unrelated repository is accessed.
This is NOT an atomic safeguard against concurrent filesystem changes.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

# The preflight must not create bytecode in its selected source.
sys.dont_write_bytecode = True
import library
from license_guard import verify_notices

PACKAGE_ROOTS = ("ideas", "features", "templates")
PACKAGE_TOPLEVEL = ("README.md", "LICENSE", "LIBRARY-AGENT-GUIDE.md",
                    "MIT-LICENSE.md",
                    "PROVENISTEM-LICENSE.md", "PROVENISTEM-NOTICE.md")
PACKAGE_DOCS = {
    "ADOPTION.md", "ISOLATION.md", "LIFECYCLE.md",
    "ONE-WAY-BOUNDARY.md", "PROVENANCE.md",
    "PORTABILITY-AND-MODULE-CONTRACT.md", "PORTABILITY-AND-MODULE-CONTRACT.json",
    "PRODUCT-SCOPE-LOCK.md",
}
PACKAGE_TOOL_FILES = {"library.py", "adopter.py", "license_guard.py"}
PACKAGE_TEST_FILES = {
    "test_library.py", "test_one_way_boundary.py", "test_hardening.py",
    "test_adopter_profiles.py", "test_v002_six_team_repairs.py",
    "test_modularity_contract.py", "test_unicode_index_integrity.py",
}


# The basic distribution includes the documented blank-record placeholders.
PACKAGE_BASIC_FILES = (
    set(PACKAGE_TOPLEVEL)
    | {f"docs/{name}" for name in PACKAGE_DOCS}
    | {f"{section}/{name}" for section in ("ideas", "features")
       for name in ("README.md", "INDEX.md", "records/.gitkeep")}
    | {"ideas/schema/v1/idea.schema.json", "features/schema/v1/feature.schema.json",
       "templates/idea.example.json", "templates/feature.example.json"}
)
PROFILES = ("auto", "basic", "tools", "full")
MANIFEST = "DISTRIBUTION-MANIFEST.json"
MANIFEST_SCHEMA = "provenistem/distribution-manifest/v1"
MANIFEST_MAX = 64 * 1024
PAYLOAD_MAX = 8 * 1024 * 1024
TOTAL_MAX = 32 * 1024 * 1024
PROFILE_COUNTS = {"basic": 25, "tools": 28, "full": 35}

# Revision-specific legal inventory; not source authentication or authorization.
LICENSE_DIGESTS = {
    "LICENSE": "9eb48619fbc193ab7bb327b090cfcc703000265b83e670f81f231d0b1c43c56e",
    "MIT-LICENSE.md": "c12fd1b8185dd55dc131bce9529719650d928b3b2d92016d721ff8258e083c93",
    "PROVENISTEM-LICENSE.md": "9eb48619fbc193ab7bb327b090cfcc703000265b83e670f81f231d0b1c43c56e",
    "PROVENISTEM-NOTICE.md": "c4df793c4b4f6f808c931f0d8c9f8d39fa00aafaeb6a337b3ebab07fa51e68af"
}


def payload_groups():
    """Independent fixed membership; the manifest cannot add a path."""
    return {**dict.fromkeys(PACKAGE_BASIC_FILES, "basic"),
            **dict.fromkeys((f"tools/{name}" for name in PACKAGE_TOOL_FILES), "tools"),
            **dict.fromkeys((f"tests/{name}" for name in PACKAGE_TEST_FILES), "full")}


def canonical_manifest(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def unique_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate manifest member")
        result[key] = value
    return result


def sha256_text(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def required_file(source, name):
    path = source / name
    try:
        library.inspect_managed_path(path)
    except (ValueError, OSError) as exc:
        raise ValueError(f"required source file missing or unsafe: {name}: {exc}") from exc
    return path


def load_manifest(source, expected_sha256=None):
    path = required_file(source, MANIFEST)
    raw = library.bounded_managed_bytes(path, MANIFEST_MAX, label="distribution manifest")
    if expected_sha256 is not None and (
            not isinstance(expected_sha256, str) or
            re.fullmatch(r"[0-9A-Fa-f]{64}", expected_sha256) is None or
            hashlib.sha256(raw).hexdigest() != expected_sha256.lower()):
        raise ValueError("expected manifest SHA-256 mismatch or invalid pin")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_members)
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid distribution manifest") from exc
    fields = {"schema", "product", "version", "manifest_path", "digest_algorithm",
              "profiles", "files"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid distribution manifest fields")
    if (value["schema"], value["product"], value["version"], value["manifest_path"],
            value["digest_algorithm"]) != (
            MANIFEST_SCHEMA, "Provenistem", "v0.0.2.32", MANIFEST, "sha256"):
        raise ValueError("unsupported distribution manifest identity")
    profiles = value["profiles"]
    if (not isinstance(profiles, dict) or
            any(type(count) is not int for count in profiles.values()) or
            profiles != PROFILE_COUNTS):
        raise ValueError("invalid distribution profile counts")
    expected = payload_groups()
    rows = value["files"]
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("invalid distribution payload inventory")
    files = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"path", "group", "size_bytes", "sha256"}:
            raise ValueError("invalid distribution payload entry")
        name = row["path"]
        # Membership in the exact ASCII path inventory also rejects traversal,
        # absolute paths, backslashes, aliases, case collisions and drive names.
        if not isinstance(name, str) or name not in expected or name in files:
            raise ValueError("invalid or duplicate distribution payload path")
        if (row["group"] != expected[name] or type(row["size_bytes"]) is not int
                or not 0 <= row["size_bytes"] <= PAYLOAD_MAX or not sha256_text(row["sha256"])):
            raise ValueError(f"invalid distribution payload metadata: {name}")
        files[name] = row
    if list(files) != sorted(expected) or canonical_manifest(value) != raw:
        raise ValueError("distribution manifest is not canonical")
    return files


def verify_managed_directories(source, names):
    # Enumerate only the expected directories; never recursively discover copy
    # candidates or inspect unknown file contents. Stop at the first extra.
    children = {}
    for name in names:
        relative = Path(name)
        for child in (relative, *relative.parents):
            if child == Path(".") or child.parent == Path("."):
                continue
            children.setdefault(child.parent, set()).add(child.name)
    for directory, allowed in sorted(children.items(), key=lambda item: item[0].as_posix()):
        folder = source / directory
        library.inspect_managed_path(folder, kind="directory")
        for entry in library.iter_local_entries(folder):
            if entry.name not in allowed:
                raise ValueError(f"unexpected managed source entry under {directory.as_posix()}")
    # A case-insensitive filesystem must not accept a misspelled root member.
    # Include optional managed roots even when their payloads are unselected.
    # Wrong-case spellings must not silently downgrade automatic detection.
    top = {Path(name).parts[0] for name in (*payload_groups(), MANIFEST)}
    folded = {name.casefold() for name in top}
    for entry in library.iter_local_entries(source):
        if entry.name.casefold() in folded and entry.name not in top:
            raise ValueError("ambiguous managed source root entry")


def verify_payload(path, row):
    size = row["size_bytes"]
    if library.inspect_managed_path(path).st_size != size:
        raise ValueError(f"distribution payload size mismatch: {row['path']}")
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            count += len(chunk)
            if count > size:
                raise ValueError(f"distribution payload size mismatch: {row['path']}")
            digest.update(chunk)
    if count != size or digest.hexdigest() != row["sha256"]:
        raise ValueError(f"distribution payload identity mismatch: {row['path']}")


def candidates(source, profile="auto"):
    return verified_candidates(source, profile)


def verified_candidates(source, profile="auto", expected_sha256=None):
    source = Path(source)
    if profile not in PROFILES:
        raise ValueError(f"unknown source profile: {profile}")
    library.inspect_managed_path(source, kind="directory")
    if profile == "auto":
        # Detect optional group presence by metadata, without following a link.
        def present(name):
            try:
                (source / name).lstat()
                return True
            except FileNotFoundError:
                return False
        profile = "full" if present("tests") else "tools" if present("tools") else "basic"
    groups = ("basic",) if profile == "basic" else (
        ("basic", "tools") if profile == "tools" else ("basic", "tools", "full"))
    selected = sorted(name for name, group in payload_groups().items() if group in groups)
    paths = {name: required_file(source, name) for name in selected}
    files = load_manifest(source, expected_sha256)
    verify_managed_directories(source, [*selected, MANIFEST])
    if sum(files[name]["size_bytes"] for name in selected) > TOTAL_MAX:
        raise ValueError("selected distribution exceeds aggregate payload limit")
    for name, path in paths.items():
        verify_payload(path, files[name])
    # A self-consistent manifest is not authority to distribute a populated catalog.
    for section in ("ideas", "features"):
        expected_index = library.index(section, {}).encode("utf-8")
        index_path = required_file(source, f"{section}/INDEX.md")
        with index_path.open("rb") as stream:
            actual_index = stream.read(len(expected_index) + 1)
        if (required_file(source, f"{section}/records/.gitkeep").lstat().st_size != 0
                or actual_index != expected_index):
            raise ValueError(f"non-neutral starter catalog: {section}")
    verify_notices(source, LICENSE_DIGESTS)
    return [Path(name) for name in sorted([*selected, MANIFEST])]


def governance_collision(destination):
    """Inspect namespace markers at the chosen host root, failing closed on links."""
    found = []
    for relative in ("ideas/library.yaml",
                     "src/governance_branch/libraries/ideas.py",
                     "governance"):
        path = destination / relative
        # A marker is a collision, not permission to follow linked content.
        current = destination
        for part in Path(relative).parts:
            current = current / part
            try:
                info = current.lstat()
            except (FileNotFoundError, NotADirectoryError):
                break
            if current == path:
                found.append(relative)
                break
            if (stat.S_ISLNK(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) &
                    getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                found.append(relative + " (uninspectable linked or reparse ancestor: "
                             + current.relative_to(destination).as_posix() + ")")
                break
            if not stat.S_ISDIR(info.st_mode):
                break
    relative = "ideas/schema/v1/idea.schema.json"
    idea_schema = destination / relative
    # A linked schema is an indeterminate namespace, not permission to read
    # through it. Preserve .22's collision classification and stop at the
    # first unsafe lexical component, before any descendant inspection.
    try:
        current = destination
        for part in Path(relative).parts:
            current = current / part
            try:
                meta = current.lstat()
            except FileNotFoundError:
                break
            if stat.S_ISLNK(meta.st_mode):
                found.append(relative + " (symlink)")
                return sorted(set(found))
            if (getattr(meta, "st_file_attributes", 0) &
                    getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                found.append(relative + " (uninspectable reparse path)")
                return sorted(set(found))
            if current != idea_schema and not stat.S_ISDIR(meta.st_mode):
                break
        # Retain managed-file type and hard-link rejection. A directory leaf
        # keeps the original unreadable-schema collision.
        info = library.inspect_managed_path(idea_schema, kind="file-or-directory",
                                            allow_missing=True)
    except (ValueError, OSError):
        # A known collision must not be masked by another unsafe schema.
        # Without a collision, propagate the original fail-closed rejection.
        if found:
            return sorted(set(found))
        raise
    if info is not None:
        if not stat.S_ISREG(info.st_mode):
            found.append(relative + " (unreadable schema)")
        elif info.st_size > library.MAX_RECORD_BYTES:
            found.append(relative + " (unrecognized oversized schema)")
        else:
            try:
                with idea_schema.open("rb") as stream:
                    raw = stream.read(library.MAX_RECORD_BYTES + 1)
                if len(raw) > library.MAX_RECORD_BYTES:
                    found.append(relative + " (unrecognized oversized schema)")
                else:
                    spec = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_members)
                    if isinstance(spec, dict) and (
                        "uid" in spec.get("required", []) or
                        "uid" in spec.get("properties", {}) or
                        "$defs" in spec or "$ref" in spec):
                        found.append(relative + " (Governance schema signature)")
            except (OSError, ValueError, TypeError, RecursionError):
                found.append(relative + " (unreadable schema)")
    return sorted(set(found))


COMPARISON_CHUNK = 64 * 1024


def same_managed_bytes(source, target, limit):
    """Size-first exact comparison; never open a size-mismatched host file."""
    source_info = library.inspect_managed_path(source)
    target_info = library.inspect_managed_path(target)
    size = source_info.st_size
    if size > limit or target_info.st_size != size:
        return False
    with source.open("rb") as left, target.open("rb") as right:
        remaining = size
        while remaining:
            count = min(remaining, COMPARISON_CHUNK)
            a, b = left.read(count), right.read(count)
            if len(a) != count or len(b) != count or a != b:
                return False
            remaining -= count
        return left.read(1) == right.read(1) == b""


def plan(source, destination, profile="auto"):
    return verified_plan(source, destination, profile)


def verified_plan(source, destination, profile="auto", expected_sha256=None):
    source = Path(source)
    destination = Path(destination)
    library.inspect_managed_path(source, kind="directory")
    destination_info = library.inspect_managed_path(destination, kind="directory",
                                                    allow_missing=True)
    source, destination = source.absolute(), destination.absolute()
    if destination_info is None:
        # Inspection stops at the first absent component. Do not resolve
        # an unchecked suffix, or allow a parent step to escape that absence.
        for i, part in enumerate(destination.parts):
            if part == ".." and library.inspect_managed_path(
                    Path(*destination.parts[:i]), kind="directory",
                    allow_missing=True) is None:
                raise ValueError("parent traversal after missing destination component")
        # Resolve only the inspected existing prefix, never the absent suffix.
        # Parent steps after the first absence were rejected above.
        for prefix in (*reversed(destination.parents), destination):
            if library.inspect_managed_path(prefix, kind="directory",
                                            allow_missing=True) is None:
                suffix = destination.parts[len(prefix.parent.parts):]
                destination_resolved = prefix.parent.resolve().joinpath(*suffix)
                break
        else:
            raise ValueError("destination changed during preflight")
    else:
        # Both complete paths have passed lexical inspection before resolution.
        destination_resolved = destination.resolve()
    source_resolved = source.resolve()
    if source_resolved == destination_resolved:
        raise ValueError("source and host destination may not be the same")
    if (source_resolved.is_relative_to(destination_resolved) or
            destination_resolved.is_relative_to(source_resolved)):
        raise ValueError("source and host destination may not overlap")
    if destination_info is None:
        return {"status": "NEW_DESTINATION", "writes": False,
                "entries": [{"path": p.as_posix(), "action": "ADD"}
                            for p in verified_candidates(source, profile, expected_sha256)]}
    collision = governance_collision(destination)
    if collision:
        return {"status": "NAMESPACE_COLLISION", "writes": False,
                "entries": [], "markers": collision}
    entries = []
    for relative in verified_candidates(source, profile, expected_sha256):
        target = destination / relative
        info = library.inspect_managed_path(target, kind="file-or-directory",
                                            allow_missing=True)
        if info is None:
            action = "ADD"
        elif stat.S_ISDIR(info.st_mode):
            action = "CONFLICT_DIRECTORY"
        elif "records" in relative.parts or relative.name == "INDEX.md":
            action = "KEEP_HOST"
        elif same_managed_bytes(source / relative, target,
                                MANIFEST_MAX if relative.name == MANIFEST else PAYLOAD_MAX):
            action = "SAME"
        else:
            action = "REVIEW_LOCAL_DIFFERENCE"
        entries.append({"path": relative.as_posix(), "action": action})
    return {"status": "EXISTING_DESTINATION", "writes": False, "entries": entries}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     epilog="Read-only plan; never installs or overwrites. "
                                            "Basic 25 (manual), Tools 28, Full 35 files. "
                                            "Use the matching pinned source and manifest. "
                                            "See docs/ADOPTION.md for recovery.")
    parser.add_argument("destination", type=Path, help="chosen host library directory")
    parser.add_argument("--source", type=Path, default=library.ROOT)
    parser.add_argument("--profile", choices=PROFILES, default="auto",
                        help="basic: manual; tools: optional helpers; full: tests; auto: detect groups")
    parser.add_argument("--expect-manifest-sha256", help="trusted exact manifest digest (optional)")
    args = parser.parse_args(argv)
    try:
        result = verified_plan(args.source, args.destination, args.profile,
                               args.expect_manifest_sha256)
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "BLOCKED", "writes": False, "error": str(exc)}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["status"] == "NAMESPACE_COLLISION":
        return 2
    return 1 if any(e["action"] in ("REVIEW_LOCAL_DIFFERENCE", "CONFLICT_DIRECTORY")
                    for e in result["entries"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
