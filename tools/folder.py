"""Offline Code Stack review of a bounded project folder, independent of Git."""
import argparse
from contextlib import redirect_stdout
import io
import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unicodedata

import audit
import scan
import stack

EXCLUDE = {"target", "build", "dist", "out", "vendor", "node_modules", "venv", "sources",
           "libraries", "private", "secrets", "__pycache__", "blackboard"}
NAMES = set(scan.MANIFESTS) | set(audit.SPECIAL) | {"Jenkinsfile", "Gemfile", "go.sum",
         "Pipfile", "Dockerfile", "Containerfile", "Makefile", "requirements.txt"}
SUFFIXES = set(audit.LANGUAGES) | (set(audit.FORMATS) - {".md", ".rst", ".adoc"}) | {
    ".lock", ".mod", ".csproj", ".fsproj", ".props", ".sln", ".sh", ".sum"}


def checked(path, directory):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    if not valid or getattr(info, "st_file_attributes", 0) & 1024:
        raise ValueError(f"Unsafe entry: {path.name}")
    return info


def snapshot(root):
    if not root.is_absolute() or ".." in root.parts or root == root.parent:
        raise ValueError("Select an absolute project directory")
    for parent in (*root.parents, root):
        checked(parent, True)
    blobs, entries, seen = {}, {}, set()
    total = 0
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            rel = path.relative_to(root).as_posix()
            key = unicodedata.normalize("NFC", rel).casefold()
            name = key.split("/")[-1]
            if name in EXCLUDE or (name.startswith(".") and rel not in
                                   {".github", ".gitlab-ci.yml", ".circleci"}):
                continue
            if key in seen or not rel.isprintable() or ":" in rel or "\\" in rel:
                raise ValueError("Ambiguous source path")
            seen.add(key)
            if len(seen) > 20000:
                raise ValueError("Too many entries")
            if path.is_dir():
                checked(path, True)
                pending.append(path)
            elif path.suffix.lower() in SUFFIXES or path.name in NAMES:
                info = checked(path, False)
                total += info.st_size
                if info.st_size > 16 * 1024**2 or total > 64 * 1024**2:
                    raise ValueError("Source limit exceeded")
                raw = path.read_bytes()
                if len(raw) != info.st_size:
                    raise ValueError("Source changed")
                digest = hashlib.sha256(raw).hexdigest()
                blobs[digest] = raw
                entries[rel] = ("100644", "blob", digest)
    if not entries:
        raise ValueError("No supported source files")
    index = {path: entry[2] for path, entry in entries.items()}
    digest = hashlib.sha256(json.dumps(index, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest(), blobs, dict(sorted(entries.items()))


def review(root, template=None):
    revision, blobs, entries = snapshot(root)
    groups = {"languages": {}, "formats": {}, "assets": [], "review_paths": [],
              "generated": [], "vendored": []}
    for path, entry in entries.items():
        group, label = audit.classify(blobs, path, entry, None)
        if label:
            groups[group].setdefault(label, []).append(path)
        else:
            groups[group].append(path)
    initial = {"state": "initial", "previous_commit": None, "changed_paths": []}
    registry = stack.analyze(blobs, revision, root.name, groups, entries, {}, {}, [],
                             initial, None, "local")
    registry.update(source_commit=None, folder_sha256=revision, blob_algorithm="sha256")
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp)
        with redirect_stdout(io.StringIO()):
            stack.write_reports(registry, output, template)
        return {path.name: path.read_text(encoding="utf8") for path in output.iterdir()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--template-commit")
    parser.add_argument("--digest", action="store_true")
    args = parser.parse_args()
    if args.digest:
        print(snapshot(args.root)[0])
    else:
        print(json.dumps(review(args.root, args.template_commit), sort_keys=True))
