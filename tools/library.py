#!/usr/bin/env python3
"""Optional, dependency-free structural validator and index builder.

Not a JSON-Schema compliance engine; does not authenticate evidence or approve releases.
"""
import argparse
import hashlib
import json
import re
import shutil
import stat
import sys
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath, PureWindowsPath
from os import scandir

ROOT = Path(__file__).absolute().parents[1]
DECISION_STATES = {"adopted", "parked", "rejected", "superseded", "duplicate", "retired"}
MAX_RECORD_BYTES = 65536
MAX_RECORD_FILES = 10000
MAX_SCHEMA_BYTES = 64 * 1024
MAX_CORE_INPUT_BYTES = 128 * 1024 * 1024
MAX_INDEX_BYTES = 16 * 1024 * 1024
MAX_JSON_DEPTH = 96
# Bound exponent magnitude without expanding scientific notation into strings.
MAX_DECIMAL_EXPONENT = MAX_RECORD_BYTES


SUPPORTED_SCHEMA_KEYS = {
    "$schema", "title", "type", "required", "properties",
    "additionalProperties", "const", "enum", "minLength", "maxLength", "pattern",
    "minItems", "uniqueItems", "items",
}


def schema_issues(spec, where):
    """Fail closed if the bundled schema outgrows this limited interpreter."""
    if not isinstance(spec, dict):
        return [f"{where}: expected schema object"]
    issues = [f"{where}: unsupported schema keyword {key}" for key in
              sorted(set(spec) - SUPPORTED_SCHEMA_KEYS)]
    if "type" in spec and spec["type"] not in ("object", "array", "string", "integer"):
        issues.append(f"{where}: unsupported schema type")
    for key in ("minLength", "maxLength", "minItems"):
        if key in spec and (type(spec[key]) is not int or spec[key] < 0):
            issues.append(f"{where}: invalid {key}")
    for key in ("uniqueItems", "additionalProperties"):
        if key in spec and type(spec[key]) is not bool:
            issues.append(f"{where}: invalid {key}")
    for key in ("required", "enum"):
        if key in spec and (not isinstance(spec[key], list) or
                            (key == "required" and not all(isinstance(v, str) for v in spec[key]))):
            issues.append(f"{where}: invalid {key}")
    if ("minLength" in spec and "maxLength" in spec and
            type(spec["minLength"]) is int and type(spec["maxLength"]) is int and
            spec["maxLength"] < spec["minLength"]):
        issues.append(f"{where}: maxLength below minLength")
    if "pattern" in spec:
        if not isinstance(spec["pattern"], str):
            issues.append(f"{where}: invalid pattern")
        else:
            try:
                re.compile(spec["pattern"])
            except (re.error, OverflowError):
                issues.append(f"{where}: invalid pattern")
    props = spec.get("properties", {})
    if not isinstance(props, dict):
        issues.append(f"{where}: invalid properties")
    else:
        for key, child in props.items():
            issues.extend(schema_issues(child, f"{where}.properties.{key}"))
    if "items" in spec:
        issues.extend(schema_issues(spec["items"], f"{where}.items"))
    return issues


def within_depth(value, limit=MAX_JSON_DEPTH):
    """Bound already-parsed JSON nesting without recursive Python calls."""
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > limit:
            return False
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
    return True


def parse_decimal(literal):
    """Parse JSON fractional/exponent notation exactly, without context rounding."""
    try:
        value = Decimal(literal)
    except InvalidOperation as exc:
        raise ValueError("invalid decimal JSON number") from exc
    if not value.is_finite():
        raise ValueError("invalid nonfinite JSON number")
    parts = value.as_tuple()
    if (len(parts.digits) > MAX_RECORD_BYTES
            or abs(parts.exponent) > MAX_DECIMAL_EXPONENT
            or abs(value.adjusted()) > MAX_DECIMAL_EXPONENT):
        raise ValueError("decimal JSON number exceeds bounds")
    return value


def reject_constant(literal):
    raise ValueError("invalid nonfinite JSON constant: " + literal)


def reject_duplicate_keys(pairs):
    """Reject repeated decoded member names in each JSON object."""
    result = {}
    for key, value in pairs:
        if key in result:
            # ASCII repr keeps malformed Unicode and control characters safe to report.
            raise ValueError(f"duplicate JSON key: {ascii(key)}")
        result[key] = value
    return result


def parse_json(text):
    # Leave integer tokens as int, preserving strict existing v1 type checks.
    return json.loads(text, parse_float=parse_decimal, parse_constant=reject_constant,
                      object_pairs_hook=reject_duplicate_keys)


def valid_unicode(value):
    """Reject lone UTF-16 surrogates in parsed JSON keys and string values."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                return False
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return True


def json_identity(value):
    """JSON value equality for uniqueItems; object key order is insignificant.

    Keep booleans distinct from numbers and treat 1 and 1.0 as equal.
    Caller must first enforce MAX_JSON_DEPTH on untrusted records.
    """
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, Decimal):
        return ("number", value)
    if isinstance(value, (int, float)):
        return ("number", Decimal(str(value)))
    if isinstance(value, str):
        return ("string", value)
    if isinstance(value, list):
        return ("array", tuple(json_identity(item) for item in value))
    if isinstance(value, dict):
        return ("object", tuple(sorted(
            (key, json_identity(item)) for key, item in value.items())))
    raise TypeError("unsupported JSON value")


def shape(value, schema, where):
    """Check only the JSON-Schema v1 keywords used by this template."""
    issues = []
    kind = schema.get("type")
    types = {"object": lambda x: isinstance(x, dict),
             "array": lambda x: isinstance(x, list),
             "string": lambda x: isinstance(x, str),
             "integer": lambda x: type(x) is int}
    if kind in types and not types[kind](value):
        return [f"{where}: expected {kind}"]
    if "const" in schema and (type(value) is not type(schema["const"]) or
                              json_identity(value) != json_identity(schema["const"])):
        issues.append(f"{where}: const mismatch")
    if "enum" in schema and not any(json_identity(value) == json_identity(item)
                                    for item in schema["enum"]):
        issues.append(f"{where}: invalid enum value")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            issues.append(f"{where}: text too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            issues.append(f"{where}: text too long")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            issues.append(f"{where}: invalid format")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            issues.append(f"{where}: too few entries")
        if schema.get("uniqueItems") and len({json_identity(item) for item in value}) != len(value):
            issues.append(f"{where}: duplicate entries")
        for i, item in enumerate(value):
            issues.extend(shape(item, schema.get("items", {}), f"{where}[{i}]"))
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                issues.append(f"{where}: missing {key}")
        if schema.get("additionalProperties") is False:
            for key in value.keys() - props.keys():
                issues.append(f"{where}: unknown field {key}")
        for key in value.keys() & props.keys():
            issues.extend(shape(value[key], props[key], f"{where}.{key}"))
    return issues


def safe_repo_path(value):
    if not (isinstance(value, str) and value and valid_unicode(value) and
            "\\" not in value and not PurePosixPath(value).is_absolute() and
            not PureWindowsPath(value).drive and
            not PureWindowsPath(value).is_absolute() and
            not any(c in value for c in '<>:"|?*') and
            not any(ord(c) < 32 or 127 <= ord(c) <= 159 or
                    ord(c) in (0x061c, 0x200e, 0x200f) or
                    0x2028 <= ord(c) <= 0x202e or
                    0x2066 <= ord(c) <= 0x2069 for c in value)):
        return False
    for part in value.split("/"):
        if not part.strip() or part in (".", "..") or part.endswith((".", " ")):
            return False
        # Windows devices remain reserved when followed by an extension.
        stem = part.split(".", 1)[0].rstrip(" ").upper()
        if re.fullmatch(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])", stem):
            return False
    return True

def _linked_metadata(info):
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, "st_file_attributes", 0) &
                 getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))


def inspect_managed_path(path, *, kind="file", allow_missing=False):
    """Inspect a stable local path in lexical ancestor order, without resolving it.

    Return the leaf lstat result, or None for an allowed absent component.
    All existing ancestors must be plain directories; a managed regular
    file must have one link. A leaf directory is allowed only when requested.
    No content is read, and unexpected metadata errors are not swallowed.
    This preflight cannot isolate concurrent filesystem changes.
    """
    if kind not in ("file", "directory", "file-or-directory"):
        raise ValueError("unknown managed path kind")
    path = Path(path)
    # A drive-relative Windows spelling can require implicit drive resolution.
    if path.drive and not path.is_absolute():
        raise ValueError(f"drive-relative managed path is not supported: {path}")
    path = path.absolute()
    if not path.is_absolute():
        raise ValueError(f"managed path must have an absolute anchor: {path}")
    # In particular, do not collapse '..' before inspecting earlier components.
    for candidate in (*reversed(path.parents), path):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            if allow_missing:
                return None
            raise
        if _linked_metadata(info):
            raise ValueError(f"linked or reparse managed path: {candidate}")
        if candidate != path:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"managed path ancestor is not a directory: {candidate}")
            continue
        if stat.S_ISDIR(info.st_mode):
            if kind in ("directory", "file-or-directory"):
                return info
        elif stat.S_ISREG(info.st_mode):
            if info.st_nlink != 1:
                raise ValueError(f"linked managed file: {candidate}")
            if kind in ("file", "file-or-directory"):
                return info
        raise ValueError(f"wrong-type managed path: {candidate}")


def implicit_catalog_root(parser):
    """Refuse an unsafe launcher before choosing its default catalog."""
    try:
        inspect_managed_path(Path(__file__))
    except (ValueError, OSError) as exc:
        parser.error(f"unsafe implicit catalog launcher; specify --root explicitly: {exc}")
    return ROOT


def has_link_component(root, path):
    """Reject pre-existing symlinks along template-owned input/output paths.

    This is a read-only preflight, NOT an atomic filesystem security boundary:
    hostile concurrent changes still require host-level isolation.
    """
    current = root
    if current.is_symlink():
        return True
    for name in path.relative_to(root).parts:
        current = current / name
        if current.is_symlink():
            return True
    return False


def iter_local_entries(folder):
    """Incremental local directory enumeration; callers enforce their own limits."""
    with scandir(folder) as entries:
        for entry in entries:
            yield folder / entry.name


def bounded_managed_bytes(path, limit, *, budget=None, label="input"):
    """Bound reads by actual bytes, charging a shared budget before parsing."""
    info = inspect_managed_path(path)
    if info.st_size > limit:
        raise ValueError(f"{path}: oversize {label}")
    remaining = limit if budget is None else budget[0]
    if remaining < 0 or info.st_size > remaining:
        raise ValueError(f"{path}: aggregate core input budget exceeded")
    with path.open("rb") as stream:
        raw = stream.read(min(limit, remaining) + 1)
    if budget is not None:
        budget[0] -= len(raw)
        if budget[0] < 0:
            raise ValueError(f"{path}: aggregate core input budget exceeded")
    if len(raw) > limit:
        raise ValueError(f"{path}: oversize {label}")
    return raw


def bounded_managed_text(path, limit, *, budget=None, label="input"):
    # Preserve Path.read_text's previous universal-newline behavior.
    text = bounded_managed_bytes(path, limit, budget=budget, label=label).decode("utf-8").replace("\r\n", "\n")
    if label in ("schema", "record") and "\r" in text:
        raise ValueError("bare CR in JSON input")
    return text.replace("\r", "\n")


def read_records(root, section, schema, budget=None):
    problems, records = [], {}
    folder = root / section / "records"
    if budget is None:
        budget = [MAX_CORE_INPUT_BYTES]
    try:
        inspect_managed_path(folder, kind="directory")
        entries = []
        for path in iter_local_entries(folder):
            if len(entries) >= MAX_RECORD_FILES:
                return [f"{section}/records: too many entries"], records
            entries.append(path)
        if len({path.name.casefold() for path in entries}) != len(entries):
            return [f"{section}/records: case-colliding record filenames"], records
        entries.sort()
    except ValueError as exc:
        return [f"{section}/records: symlink component is forbidden or unsafe: {exc}"], records
    except FileNotFoundError:
        return [f"missing {section}/records directory"], records
    except OSError as exc:
        return [f"{section}/records: unreadable directory: {exc}"], records
    for path in entries:
        try:
            inspect_managed_path(path)
        except (ValueError, OSError) as exc:
            problems.append(f"{path}: symlink record entry forbidden or unexpected record entry: {exc}")
            continue
        if path.name == ".gitkeep":
            continue
        if path.suffix != ".json":
            problems.append(f"{path}: unexpected record entry")
            continue
        try:
            row = parse_json(bounded_managed_text(path, MAX_RECORD_BYTES,
                                                  budget=budget, label="record"))
        except (ValueError, OSError, RecursionError) as exc:
            problems.append(f"{path}: bad JSON: {exc}")
            continue
        if not within_depth(row):
            problems.append(f"{path}: JSON nesting exceeds {MAX_JSON_DEPTH}")
            continue
        if not valid_unicode(row):
            problems.append(f"{path}: invalid Unicode (unpaired surrogate)")
            continue
        if not isinstance(row, dict):
            problems.append(f"{path}: expected object")
            continue
        ident = row.get("id")
        if not isinstance(ident, str) or path.stem != ident:
            problems.append(f"{path}: mismatched ID and filename")
            continue
        schema_errors = shape(row, schema, str(path))
        problems.extend(schema_errors)
        if schema_errors:
            continue  # Never run semantic checks on malformed record fields.
        if ident in records:
            problems.append(f"{path}: repeated record ID")
        records[ident] = row
    return problems, records


def core_record_structure(spec):
    """Retain canonical field types and required fields, not host ID policies.

    Host schemas may extend or constrain records. They may not remove the
    structural guarantees on which the core semantic checks and views rely.
    """
    result = {key: spec[key] for key in ("type", "required") if key in spec}
    if "properties" in spec:
        result["properties"] = {key: core_record_structure(child)
                                for key, child in spec["properties"].items()}
    if "items" in spec:
        result["items"] = core_record_structure(spec["items"])
    return result


def canonical_text_issues(value, spec, where):
    """Reject whitespace-only required canonical text, without changing host extension fields."""
    if isinstance(value, str):
        if spec.get("minLength", 0) > 0 and not value.strip():
            return [f"{where}: canonical text must not be blank"]
    elif isinstance(value, dict):
        return [issue for key, child in spec.get("properties", {}).items()
                if key in value and key != "categories"
                for issue in canonical_text_issues(value[key], child, f"{where}.{key}")]
    elif isinstance(value, list) and "items" in spec:
        return [issue for i, item in enumerate(value)
                for issue in canonical_text_issues(item, spec["items"], f"{where}[{i}]")]
    return []


def valid_decision_timestamp(value):
    if not isinstance(value, str) or re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value) is None:
        return False
    year, month, day, hour, minute, second = (int(part) for part in re.findall(r"[0-9]+", value))
    if not (1 <= year <= 9999 and 1 <= month <= 12 and
            0 <= hour < 24 and 0 <= minute < 60 and 0 <= second < 60):
        return False
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    days = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    return 1 <= day <= days[month - 1]


def _testing_issues(ident, test):
    """Shared outcome prerequisites; record-specific evidence rules stay separate."""
    problems = []
    if test.get("status") == "tested" and (
        test.get("outcome") not in {"pass", "fail", "mixed", "inconclusive"} or
        not test.get("refs")):
        problems.append(f"{ident}: tested without outcome and references")
    if test.get("status") != "tested" and "outcome" in test:
        problems.append(f"{ident}: premature testing outcome")
    return problems


def validate(root=ROOT):
    root = Path(root)
    problems = []
    budget = [MAX_CORE_INPUT_BYTES]
    # Inspect both sections before opening schemas or generated views.
    for section, filename in (("ideas", "idea"), ("features", "feature")):
        for candidate in (f"{section}/schema/v1/{filename}.schema.json",
                          f"{section}/INDEX.md"):
            try:
                index_path = candidate.endswith("/INDEX.md")
                inspect_managed_path(root / candidate,
                                     kind="file-or-directory" if index_path else "file",
                                     allow_missing=index_path)
            except ValueError as exc:
                problems.append(f"{candidate}: symlink component forbidden or unsafe: {exc}")
            except OSError as exc:
                problems.append(f"{candidate}: schema unavailable or invalid or index inaccessible: {exc}")
    if problems:
        return problems, {}, {}
    try:
        idea_schema = parse_json(bounded_managed_text(
            root / "ideas/schema/v1/idea.schema.json", MAX_SCHEMA_BYTES,
            budget=budget, label="schema"))
        feat_schema = parse_json(bounded_managed_text(
            root / "features/schema/v1/feature.schema.json", MAX_SCHEMA_BYTES,
            budget=budget, label="schema"))
    except (ValueError, OSError, RecursionError) as exc:
        return [f"schema unavailable or invalid: {exc}"], {}, {}
    for name, spec in (("ideas", idea_schema), ("features", feat_schema)):
        if not within_depth(spec):
            problems.append(f"{name}: schema nesting exceeds {MAX_JSON_DEPTH}")
        if not valid_unicode(spec):
            problems.append(f"{name}: schema contains invalid Unicode (unpaired surrogate)")
    if problems:
        return problems, {}, {}
    for path, schema in (("ideas", idea_schema), ("features", feat_schema)):
        problems.extend(schema_issues(schema, f"{path}.schema"))
        if not isinstance(schema, dict) or schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
            problems.append(f"{path}: schema dialect changed")
    if problems:
        return problems, {}, {}
    p, ideas = read_records(root, "ideas", idea_schema, budget)
    problems.extend(p)
    p, feats = read_records(root, "features", feat_schema, budget)
    problems.extend(p)
    # Validate semantic prerequisites independently of custom schema policy.
    # Keep custom safe IDs and extensions supported; never execute semantic
    # checks against structurally incompatible canonical fields.
    structure_errors = []
    for kind, rows in (("idea", ideas), ("feature", feats)):
        structure = core_record_structure(COMPARE_STANDARD[kind])
        for ident, row in rows.items():
            structure_errors.extend(shape(row, structure, ident))
            structure_errors.extend(canonical_text_issues(row, COMPARE_STANDARD[kind], ident))
    if structure_errors:
        return problems + ["unsupported custom catalog structure: " + issue
                           for issue in structure_errors], ideas, feats
    problems.extend(_idea_semantic_issues(ideas))
    problems.extend(_feature_semantic_issues(ideas, feats))
    return problems, ideas, feats


def _idea_semantic_issues(ideas):
    problems = []
    for ident, row in ideas.items():
        decision = row.get("decision")
        if decision is not None and not valid_decision_timestamp(decision["decided_at"]):
            problems.append(f"{ident}: invalid decision timestamp")
        if row.get("lifecycle_status") in DECISION_STATES and "decision" not in row:
            problems.append(f"{ident}: decision-bearing state without recorded decision")
        if row.get("lifecycle_status") not in DECISION_STATES and "decision" in row:
            problems.append(f"{ident}: premature decision on non-decision state")
        test = row.get("testing") or {}
        problems.extend(_testing_issues(ident, test))
        if test.get("status") == "tested" and not row.get("evidence"):
            problems.append(f"{ident}: tested idea without evidence")
        if (test.get("status") == "tested" and test.get("outcome") == "pass" and
                not any(ev.get("relation") == "supports" for ev in row.get("evidence", []))):
            problems.append(f"{ident}: passing idea test without supporting evidence")
        for target in row.get("related_ideas", []):
            if target == ident or target not in ideas:
                problems.append(f"{ident}: missing or self-linked idea {target}")
        for ev in row.get("evidence", []):
            if re.fullmatch(r"[a-f0-9]{40}", ev["commit"]) is None:
                problems.append(f"{ident}: invalid evidence commit format")
            if not safe_repo_path(ev.get("path")):
                problems.append(f"{ident}: unsafe evidence path")
    return problems


def _feature_semantic_issues(ideas, feats):
    problems = []
    compatible_states = {
        "proposed": {"not_planned"},
        "planned": {"not_planned", "planned"},
        "in_progress": {"in_progress"},
        "implemented": {"implemented"},
        "verified": {"implemented"},
        "deprecated": {"implemented", "removed"},
        "retired": {"removed"},
    }
    for ident, row in feats.items():
        impl = row.get("implementation_status")
        lifecycle = row.get("lifecycle_status")
        if lifecycle in compatible_states and impl not in compatible_states[lifecycle]:
            problems.append(f"{ident}: incompatible lifecycle and implementation status")
        if impl == "implemented" and not row.get("evidence"):
            problems.append(f"{ident}: implemented without source evidence")
        for target in row.get("idea_ids", []):
            if target not in ideas:
                problems.append(f"{ident}: unresolved idea {target}")
        test = row.get("testing") or {}
        problems.extend(_testing_issues(ident, test))
        if test.get("status") == "tested" and not any(
                e.get("kind") in ("test", "audit") and e.get("source_sha") and
                e.get("source_path") and e.get("receipt")
                for e in row.get("evidence", [])):
            problems.append(f"{ident}: tested without source-bound test/audit evidence")
        if row.get("lifecycle_status") == "verified":
            if (row.get("implementation_status") != "implemented" or
                test.get("status") != "tested" or test.get("outcome") != "pass" or
                not any(e.get("kind") in ("test", "audit") for e in row.get("evidence", []))):
                problems.append(f"{ident}: unsupported verified claim")
        for ev in row.get("evidence", []):
            if re.fullmatch(r"[a-f0-9]{40}", ev["source_sha"]) is None:
                problems.append(f"{ident}: invalid evidence source SHA format")
            if not safe_repo_path(ev.get("source_path")):
                problems.append(f"{ident}: unsafe evidence path")
    return problems


def legacy_cell(text):
    """Escape record text as plain data inside a GitHub Markdown table."""
    value = (str(text).replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace("|", "&#124;")
             .replace("\r", " ").replace("\n", " "))
    for ch in "\\`*_[]()!~":
        value = value.replace(ch, "\\" + ch)
    return value

def _markdown_control(ch):
    code = ord(ch)
    return (code < 32 or 127 <= code <= 159 or
            code in (0x061c, 0x200e, 0x200f) or
            0x2028 <= code <= 0x202e or 0x2066 <= code <= 0x2069)


def _diagnostic_text(value):
    """Render unsafe terminal controls visibly without changing ordinary text."""
    return "".join("\\u%04x" % ord(ch) if _markdown_control(ch) else ch
                   for ch in str(value))


def cell(text):
    """Escape record text and prevent GFM bare autolinks in new views."""
    value = "".join(ch if not _markdown_control(ch)
                    else " " if ch in "\r\n" else "\\u%04x" % ord(ch)
                    for ch in str(text))
    value = legacy_cell(value)
    # Encode delimiters only where needed, preserving ordinary punctuation.
    value = re.sub(r"(?i)(https?):(?=//)", r"\1&#58;", value)
    value = re.sub(r"(?i)www\.", lambda match: match[0][:-1] + "&#46;", value)
    return value.replace("@", "&#64;")


def _report_plain(value):
    """Preserve existing report-specific visible C0/DEL escapes."""
    return cell("".join(ch if ord(ch) >= 32 and ord(ch) != 127 else
                        f"\\x{ord(ch):02x}" for ch in value))


def record_link(ident, *, legacy=False):
    """Only portable, unambiguous filename segments may become Markdown links."""
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", ident)
            or PureWindowsPath(ident + ".json").is_reserved()):
        raise ValueError(f"unsafe record ID for clickable navigation: {ident!r}; "
                         "retain the legacy index until the host reviews its identifier policy")
    return f"[{(legacy_cell if legacy else cell)(ident)}](records/{ident}.json)"


def index(kind, rows, *, linked=True, legacy=False):
    name = "Ideas" if kind == "ideas" else "Features"
    prefix = "IDEA" if kind == "ideas" else "FEAT"
    singular = "idea" if kind == "ideas" else "feature"
    description = (f"No canonical {singular} records yet." if not rows
                   else f"Generated from canonical {singular} records.")
    output = [f"# {name} — index (derived)", "",
              (f"> {description} This index is a convenience view; the records in "
               f"`{kind}/records/` are authoritative. Optional generator: "
               "`python tools/library.py build`."), "",
              f"| ID | {singular.title()} | Lifecycle | Implementation |",
              "| --- | --- | --- | --- |"]
    size = sum(len(line.encode("utf-8", errors="strict")) + 1 for line in output)
    if size > MAX_INDEX_BYTES:
        raise ValueError("derived index exceeds byte limit")
    for ident, data in sorted(rows.items()):
        render = legacy_cell if legacy else cell
        identifier = record_link(ident, legacy=legacy) if linked else render(ident)
        line = (f"| {identifier} | {render(data.get('title', ''))} | "
                f"{render(data.get('lifecycle_status', ''))} | "
                f"{render(data.get('implementation_status', ''))} |")
        size += len(line.encode("utf-8", errors="strict")) + 1
        if size > MAX_INDEX_BYTES:
            raise ValueError("derived index exceeds byte limit")
        output.append(line)
    return "\n".join(output) + "\n"


def index_matches(kind, rows, actual):
    """Accept only complete, accurate legacy or clickable renderings."""
    if any(actual == index(kind, rows, linked=False, legacy=legacy)
           for legacy in (False, True)):
        return True
    try:
        return any(actual == index(kind, rows, legacy=legacy)
                   for legacy in (False, True))
    except ValueError:
        # Customized legacy IDs can remain readable without manufacturing unsafe links.
        return False


def replace_indexes(root, encoded):
    """Stage both views, preserving originals exposed to later failure.

    Requires an isolated, non-concurrently modified catalog. Not a multi-file
    atomic transaction or crash/power-loss recovery protocol.
    """
    plans = []
    staged = []
    rollback = []
    retained = set()
    # Arm cleanup protection before an original can move, including an
    # interruption inside Path.replace before it returns to Python.
    at_risk = set()
    settled = False
    problems = []
    try:
        for kind, content in encoded.items():
            path = root / kind / "INDEX.md"
            if len(content) > MAX_INDEX_BYTES:
                raise ValueError("derived index exceeds byte limit")
            info = inspect_managed_path(path, allow_missing=True)
            mode = None if info is None else info.st_mode
            if mode is not None and not mode & stat.S_IWUSR:
                raise PermissionError("index output is read-only")
            # Bound and verify both existing primary streams before staging.
            # No supplementary streams are read or copied.
            if info is not None:
                bounded_managed_bytes(path, MAX_INDEX_BYTES, label="index")
            plans.append((path, content, mode))
        for path, content, mode in plans:
            directory = Path(tempfile.mkdtemp(prefix=".provenistem-index-", dir=path.parent))
            staged.append((path, directory, mode))
            new = directory / "new"
            new.write_bytes(content)
            if mode is not None:
                new.chmod(stat.S_IMODE(mode))
        for position, (path, directory, mode) in enumerate(staged):
            needs_rollback = position < len(staged) - 1
            # The final original stays in place until its direct replacement.
            # Earlier originals move within their own parent filesystem.
            if needs_rollback and mode is not None:
                at_risk.add(directory)
                path.replace(directory / "previous")
                # Register the moved original even if publishing new fails.
                rollback.append((path, directory, mode))
            (directory / "new").replace(path)
            if needs_rollback and mode is None:
                rollback.append((path, directory, mode))
        settled = True
    except (OSError, ValueError) as exc:
        problems.append(f"{path}: index update failed: {exc}")
        for path, directory, mode in reversed(rollback):
            try:
                if mode is None:
                    path.unlink()
                else:
                    (directory / "previous").replace(path)
            except OSError as rollback_error:
                retained.add(directory)
                prior = ("original index absent" if mode is None
                         else f"previous bytes at {directory / 'previous'}")
                problems.append(f"{path}: rollback failed: {rollback_error}; {prior}; "
                                f"recovery directory retained: {directory}")
        settled = True
    finally:
        if not settled:
            # Unexpected unwinding (including interrupted rollback) must not
            # delete a possible original. Do not probe or move it again here:
            # the prior operation may have completed before interruption.
            retained.update(at_risk)
            if at_risk:
                for issue in problems:
                    print(issue, file=sys.stderr, flush=True)
                for path, directory, _ in staged:
                    if directory in at_risk:
                        print(f"{path}: interrupted index update; recovery directory retained: "
                              f"{directory}; possible original at {directory / 'previous'}; "
                              "stop and reconcile manually", file=sys.stderr, flush=True)
        for path, directory, _ in staged:
            if directory not in retained:
                try:
                    shutil.rmtree(directory)
                except OSError as exc:
                    problems.append(f"{path}: staging cleanup failed: {exc}; retained {directory}")
    return problems


MAX_DOSSIER_BYTES = 256 * 1024


def validate_context(root, ideas, features):
    """Check only the optional host-owned dossier layout, without writes.

    Canonical records must already have passed validate(). This is a preflight,
    not protection against hostile concurrent filesystem modifications.
    """
    problems = []
    context = root / "context"

    def problem(path, message):
        problems.append(f"{ascii(path.relative_to(root).as_posix())}: {message}")

    def inspect(path, directory=False, optional=False):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not optional:
                problem(path, "missing context entry")
            return False
        except OSError as exc:
            problem(path, f"context inspection failed: {ascii(str(exc))}")
            return False
        # Reject junctions and other Windows reparse points as well as symlinks.
        linked = _linked_metadata(info)
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if linked or not expected(info.st_mode) or (not directory and info.st_nlink > 1):
            problem(path, "linked or wrong-type context entry")
            return False
        return True

    if not inspect(context, directory=True, optional=True):
        return problems
    inspect(context / "README.md", optional=True)
    for section, rows in (("ideas", ideas), ("features", features)):
        folder = context / section
        if not inspect(folder, directory=True, optional=True):
            continue
        entries = []
        try:
            # Incrementally enumerate and retain only the configured number of paths.
            for path in iter_local_entries(folder):
                if len(entries) >= MAX_RECORD_FILES:
                    problem(folder, "too many context entries")
                    break
                entries.append(path)
            else:
                # Sort only a bounded directory listing.
                entries.sort(key=lambda p: p.name)
                folded_records = {}
                for ident in rows:
                    key = ident.casefold()
                    folded_records[key] = folded_records.get(key, 0) + 1
                folded_entries = set()
                for path in entries:
                    folded = path.name.casefold()
                    if folded in folded_entries:
                        problem(path, "case-colliding dossier filename")
                        continue
                    folded_entries.add(folded)
                    if not inspect(path):
                        continue
                    if path.name == ".gitkeep":
                        try:
                            if path.lstat().st_size != 0:
                                problem(path, "context placeholder must be empty")
                        except OSError as exc:
                            problem(path, f"context placeholder inspection failed: {ascii(str(exc))}")
                        continue
                    ident = path.stem
                    if path.suffix != ".md":
                        problem(path, "expected a Markdown dossier filename")
                        continue
                    try:
                        record_link(ident)
                    except ValueError:
                        problem(path, "unsafe dossier ID")
                        continue
                    if ident not in rows:
                        problem(path, "orphan dossier or case-mismatched canonical ID")
                        continue
                    if folded_records[ident.casefold()] != 1:
                        problem(path, "case-colliding canonical record IDs")
                        continue
                    try:
                        with path.open("rb") as stream:
                            raw = stream.read(MAX_DOSSIER_BYTES + 1)
                        if len(raw) > MAX_DOSSIER_BYTES:
                            problem(path, "oversized dossier")
                            continue
                        data = raw.decode("utf-8", errors="strict")
                    except (OSError, UnicodeError) as exc:
                        problem(path, f"dossier read or UTF-8 failure: {ascii(str(exc))}")
                        continue
                    if data.startswith("\ufeff") or "\x00" in data:
                        problem(path, "BOM or NUL forbidden in dossier")
                        continue
                    data = data.replace("\r\n", "\n")
                    if "\r" in data:
                        problem(path, "bare carriage return in dossier")
                        continue
                    lines = data.split("\n")
                    if lines[0] != f"# {ident} — Context":
                        problem(path, "mismatched or missing dossier heading")
                        continue
                    remaining = [line for line in lines[1:] if line.strip()]
                    backlink = f"[Canonical record](../../{section}/records/{ident}.json)"
                    if not remaining or remaining[0] != backlink:
                        problem(path, "mismatched or missing canonical backlink")
                        continue
                    if len(remaining) < 2:
                        problem(path, "empty dossier body")
        except OSError as exc:
            problem(folder, f"context directory read failed: {ascii(str(exc))}")
    return problems


def run(root, action):
    root = Path(root)
    return _run_validated(root, action, *validate(root))


def _run_validated(root, action, problems, ideas, feats):
    """Render/check indexes using the validation result from this operation."""
    if problems:
        for issue in problems:
            print("FAIL:", _diagnostic_text(issue))
        return 1
    records = {"ideas": ideas, "features": feats}
    if action == "build":
        # Encode every view before opening either index. A Unicode failure must
        # leave both existing files intact; bytes also preserve LF on Windows.
        encoded = {}
        for kind, rows in records.items():
            try:
                content = index(kind, rows)
                encoded[kind] = content.encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                print(f"FAIL: {kind}/INDEX.md: invalid Unicode (unpaired surrogate)")
                return 1
            except ValueError as exc:
                print(f"FAIL: {kind}/INDEX.md: {_diagnostic_text(exc)}")
                return 1
        problems.extend(replace_indexes(root, encoded))
    else:
        for kind, rows in records.items():
            path = root / kind / "INDEX.md"
            try:
                info = inspect_managed_path(path, kind="file-or-directory", allow_missing=True)
                if (info is None or not stat.S_ISREG(info.st_mode) or
                        not index_matches(kind, rows, bounded_managed_text(
                            path, MAX_INDEX_BYTES, label="index"))):
                    problems.append(f"{kind}/INDEX.md: stale or missing; run build")
            except UnicodeDecodeError as exc:
                problems.append(f"{kind}/INDEX.md: invalid UTF-8 at byte {exc.start}: "
                                f"{exc.reason}; run build")
            except (OSError, ValueError) as exc:
                problems.append(f"{kind}/INDEX.md: index read failed: {exc}")
    if problems:
        for issue in problems:
            print("FAIL:", _diagnostic_text(issue))
        return 1
    print(f"PASS: {len(ideas)} ideas, {len(feats)} features, index {action}; "
          "STRUCTURE ONLY — no external evidence or authority verified")
    return 0


def _check_options(root, *, expect_empty=False, context=False):
    """Validate once; retain empty, context and index check ordering."""
    root = Path(root)
    problems, ideas, feats = validate(root)
    if problems:
        return _run_validated(root, "check", problems, ideas, feats)
    if expect_empty and (ideas or feats):
        print("FAIL: starter must contain zero canonical records")
        return 1
    if context:
        problems = validate_context(root, ideas, feats)
    result = _run_validated(root, "check", problems, ideas, feats)
    if result == 0 and context:
        print("context checked; STRUCTURE ONLY — no dossier claims verified")
    return result


def check_context(root):
    """Opt-in dossier checks before the ordinary index check."""
    return _check_options(root, context=True)


def reconcile(root, title):
    """Read-only literal candidate search; not semantic conflict detection."""
    query = " ".join(title.casefold().split())
    if not query:
        print("FAIL: reconciliation title must not be empty")
        return 1
    problems, ideas, feats = validate(root)
    if problems:
        for issue in problems:
            print("FAIL:", _diagnostic_text(issue))
        return 1
    if ideas.keys() & feats.keys():
        print("FAIL: ambiguous record ID across Ideas and Features")
        return 1
    rows = {**ideas, **feats}
    def normalized(value):
        return " ".join(value.casefold().split())
    matches = {ident for ident, row in rows.items()
               if query in normalized(row["title"]) or
               query in normalized(row["summary"])}
    links = {ident: set(row.get("related_ideas", []) + row.get("idea_ids", []))
             for ident, row in rows.items()}
    related = set()
    for ident, targets in links.items():
        if ident in matches:
            related.update(targets)
        if targets & matches:
            related.add(ident)
    stale = []
    for kind, records in (("ideas", ideas), ("features", feats)):
        path = root / kind / "INDEX.md"
        try:
            info = inspect_managed_path(path, kind="file-or-directory", allow_missing=True)
            if (info is None or not stat.S_ISREG(info.st_mode) or
                    not index_matches(kind, records, bounded_managed_text(
                        path, MAX_INDEX_BYTES, label="index"))):
                stale.append(kind)
        except (OSError, ValueError):
            stale.append(kind)
    result = {
        "scope": "literal candidates only; owner review required",
        "stale_indexes": stale,
        "matches": [
            {"id": ident, "match": "literal" if ident in matches else "related",
             "title": rows[ident]["title"],
             "lifecycle_status": rows[ident]["lifecycle_status"],
             "implementation_status": rows[ident]["implementation_status"],
             "testing_status": rows[ident]["testing"]["status"]}
            for ident in sorted(matches | related)
        ],
    }
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


def relationship_report(ideas, features, ident=None):
    """Derive direct relationships once from validated canonical records."""
    if ideas.keys() & features.keys():
        raise ValueError("ambiguous record ID across Ideas and Features")
    records = {}
    for section, rows in (("ideas", ideas), ("features", features)):
        for key, row in sorted(rows.items()):
            # Reuse the existing portable filename policy for both representations.
            record_link(key)
            records[key] = {
                "id": key, "kind": "idea" if section == "ideas" else "feature",
                "title": row["title"], "path": f"{section}/records/{key}.json",
                "lifecycle_status": row["lifecycle_status"],
                "implementation_status": row["implementation_status"],
                "testing_status": row["testing"]["status"],
            }
    if ident is not None and ident not in records:
        raise ValueError(f"unknown record ID: {ident!r}")
    groups = {key: {"originating_ideas": [], "associated_features": [],
                    "referenced_ideas": [], "referencing_ideas": []}
              for key in records}
    for key, row in sorted(ideas.items()):
        for target in sorted(row.get("related_ideas", [])):
            groups[key]["referenced_ideas"].append(records[target])
            groups[target]["referencing_ideas"].append(records[key])
    for key, row in sorted(features.items()):
        for target in sorted(row.get("idea_ids", [])):
            groups[key]["originating_ideas"].append(records[target])
            groups[target]["associated_features"].append(records[key])
    keys = sorted(records) if ident is None else [ident]
    return {
        "schema_version": 1,
        "scope": "direct declared relationships only; recorded status, not verified authority",
        "record_id": ident,
        "records": [
            {**records[key], **groups[key]} for key in keys
        ],
    }


def relationship_markdown(report):
    """Render catalog-root-relative links from the same structured result."""
    labels = (("originating_ideas", "Originating ideas (feature idea_ids)"),
              ("associated_features", "Associated features (reverse idea_ids)"),
              ("referenced_ideas", "Referenced ideas (related_ideas)"),
              ("referencing_ideas", "Referencing ideas (reverse related_ideas)"))

    plain = _report_plain

    def line(row):
        link = f"[{plain(row['id'])}]({row['path']})"
        return ("| " + " | ".join([link, plain(row["title"]), plain(row["kind"]),
                plain(row["lifecycle_status"]), plain(row["implementation_status"]),
                plain(row["testing_status"])]) + " |")

    header = ["| ID | Title | Kind | Lifecycle | Implementation | Testing |",
              "| --- | --- | --- | --- | --- | --- |"]
    out = ["# Relationships (derived)", "",
           "> Direct declared relationships only; recorded status, not verified authority.",
           "> Links resolve from the catalog root. Regenerate after record changes.", ""]
    if not report["records"]:
        out.extend(["No canonical records.", ""])
    for row in report["records"]:
        out.extend(["## " + plain(row["id"]), "", *header, line(row), ""])
        for field, label in labels:
            out.extend(["### " + label, ""])
            if row[field]:
                out.extend([*header, *(line(item) for item in row[field]), ""])
            else:
                out.extend(["None.", ""])
    return "\n".join(out)


def relationships(root, ident=None, output_format="markdown"):
    """Optional read-only renderer; stdout only, never mutates a catalog."""
    problems, ideas, features = validate(root)
    if problems:
        for problem in problems:
            print("FAIL:", ascii(problem), file=sys.stderr)
        return 1
    try:
        report = relationship_report(ideas, features, ident)
        if output_format == "json":
            result = json.dumps(report, ensure_ascii=True, indent=2) + "\n"
        elif output_format == "markdown":
            result = relationship_markdown(report)
        else:
            raise ValueError("unknown relationship output format")
        encoded = result.encode("utf-8", errors="strict")
    except (ValueError, UnicodeError) as exc:
        print("FAIL:", ascii(str(exc)), file=sys.stderr)
        return 1
    # Explicit UTF-8 LF bytes on both public runner platforms; StringIO for callers.
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return 0



# Optional prioritization v1. No catalog writes or external evidence retrieval.
PRIORITY_ALGORITHM = "provenistem-catalog-sha256-v1"
PRIORITY_MAX_BYTES = 16 * 1024 * 1024
PRIORITY_WEIGHTS = {"importance": 48, "urgency": 20, "foundational_value": 20,
                    "relative_ease": 12}
PRIORITY_SCALES = {
    "importance": {"critical": 4, "high": 3, "medium": 2, "low": 1},
    "urgency": {"immediate": 4, "near-term": 3, "moderate": 2, "low": 1, "none": 0},
    "foundational_value": {"transformative": 4, "major": 3, "moderate": 2,
                           "limited": 1, "none": 0},
    "complexity": {"trivial": 4, "low": 3, "medium": 2, "high": 1, "very_high": 0},
}
PRIORITY_ENUMS = {
    "risk": ("critical", "high", "moderate", "low", "unknown"),
    "readiness": ("ready", "not_ready", "unknown"),
    "confidence": ("high", "medium", "low", "unknown"),
    "disposition": ("active", "fulfilled", "in_progress", "deferred", "unresolved"),
}
PRIORITY_EXCLUDED = {"parked", "rejected", "superseded", "duplicate", "retired"}
PRIORITY_REASON_KEYS = set(PRIORITY_SCALES) | set(PRIORITY_ENUMS) | {"dependencies"}


def priority_path(root, path, directory=False, optional=False):
    """Preflight every component, including Windows reparse points."""
    parts = [root]
    for part in path.relative_to(root).parts:
        parts.append(parts[-1] / part)
    for i, candidate in enumerate(parts):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            if optional:
                return False
            raise ValueError(f"missing priority input: {path.relative_to(root)}")
        want_dir = i < len(parts) - 1 or directory
        expected = stat.S_ISDIR if want_dir else stat.S_ISREG
        if (_linked_metadata(info) or not expected(info.st_mode) or
                (not want_dir and info.st_nlink > 1)):
            raise ValueError(f"linked or wrong-type priority input: {candidate.relative_to(root)}")
    return True


def priority_bytes(root, path, limit):
    priority_path(root, path)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"oversized priority input: {path.relative_to(root)}")
    text = raw.decode("utf-8", errors="strict").replace("\r\n", "\n")
    if text.startswith("\ufeff") or "\x00" in text or "\r" in text:
        raise ValueError(f"invalid text in priority input: {path.relative_to(root)}")
    return text.encode("utf-8")


def priority_entries(root, folder):
    priority_path(root, folder, directory=True)
    entries = []
    for path in iter_local_entries(folder):
        if len(entries) >= MAX_RECORD_FILES:
            raise ValueError(f"too many priority inputs: {folder.relative_to(root)}")
        entries.append(path)
    if len({p.name.casefold() for p in entries}) != len(entries):
        raise ValueError(f"case-colliding priority inputs: {folder.relative_to(root)}")
    return entries


def _update_catalog_digest(digest, path, raw):
    """Frame the same normalized catalog path and bytes for each independent read."""
    for part in (path.encode("utf-8"), raw):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)


def priority_catalog(root):
    """Validate and fingerprint a stable host snapshot; not an atomic FS boundary."""
    # Check lexical ancestors before any catalog read. Do not resolve the
    # supplied root first: resolution would conceal a pre-existing link.
    for ancestor in reversed(root.absolute().parents):
        info = ancestor.lstat()
        if not stat.S_ISDIR(info.st_mode) or _linked_metadata(info):
            raise ValueError("linked or wrong-type ancestor of priority catalog root")
    files = {}
    for section, singular in (("ideas", "idea"), ("features", "feature")):
        schema = root / section / "schema/v1" / (singular + ".schema.json")
        files[schema] = MAX_RECORD_BYTES
        for path in priority_entries(root, root / section / "records"):
            priority_path(root, path)
            if path.name != ".gitkeep":
                if path.suffix != ".json":
                    raise ValueError("unexpected canonical record entry")
                files[path] = MAX_RECORD_BYTES
    context = root / "context"
    if priority_path(root, context, directory=True, optional=True):
        priority_path(root, context / "README.md", optional=True)
        for section in ("ideas", "features"):
            folder = context / section
            if priority_path(root, folder, directory=True, optional=True):
                for path in priority_entries(root, folder):
                    if path.name == ".gitkeep":
                        priority_path(root, path)
                        if path.lstat().st_size != 0:
                            raise ValueError("context placeholder must be empty")
                        continue
                    files[path] = MAX_DOSSIER_BYTES
    # Preserve strict text preflight across all selected inputs before semantic
    # validation. This pass has distinct failure ordering and is not a cache.
    for path, limit in files.items():
        priority_bytes(root, path, limit)
    problems, ideas, features = validate(root)
    if not problems:
        problems = validate_context(root, ideas, features)
    if problems:
        raise ValueError("; ".join(problems))
    if ideas.keys() & features.keys():
        raise ValueError("ambiguous record ID across Ideas and Features")
    for ident in list(ideas) + list(features):
        record_link(ident)
    digest = hashlib.sha256()
    digest.update(PRIORITY_ALGORITHM.encode("ascii") + b"\0")
    refs = set()
    for path, limit in sorted(files.items(), key=lambda item: item[0].relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        raw = priority_bytes(root, path, limit)
        _update_catalog_digest(digest, rel, raw)
        refs.add(rel)
    return {"algorithm": PRIORITY_ALGORITHM, "digest": digest.hexdigest()}, ideas, features, refs


def priority_object(value, required, optional=()):
    if (not isinstance(value, dict) or not set(required) <= value.keys() or
            not value.keys() <= set(required) | set(optional)):
        raise ValueError("invalid priority object fields")


def priority_text(value):
    return isinstance(value, str) and bool(value.strip())


def priority_strings(value, unique=False):
    if (not isinstance(value, list) or not all(priority_text(v) for v in value) or
            (unique and len(set(value)) != len(value))):
        raise ValueError("invalid priority string list")


def priority_review_timestamp(value):
    """Validate the exact UTC second format and Gregorian calendar values."""
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        return False
    year, month, day, hour, minute, second = map(int, (
        value[:4], value[5:7], value[8:10], value[11:13], value[14:16], value[17:19]))
    if not (1 <= year <= 9999 and 1 <= month <= 12 and
            0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return False
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    days = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    return 1 <= day <= days[month - 1]


def priority_load(root, ideas, refs, current_basis):
    path = root / "prioritization/assessments.json"
    if not priority_path(root, path, optional=True):
        return {}, dict(PRIORITY_WEIGHTS), "absent", None
    data = parse_json(priority_bytes(root, path, PRIORITY_MAX_BYTES).decode("utf-8"))
    if not within_depth(data) or not valid_unicode(data):
        raise ValueError("invalid priority JSON depth or Unicode")
    priority_object(data, ("schema_version", "basis", "weights", "assessments"))
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("unsupported priority schema version")
    basis = data["basis"]
    priority_object(basis, ("algorithm", "digest"), ("source_sha",))
    if (basis["algorithm"] != PRIORITY_ALGORITHM or
            not isinstance(basis["digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", basis["digest"]) or
            ("source_sha" in basis and (not isinstance(basis["source_sha"], str) or
             not re.fullmatch(r"[0-9a-f]{40}", basis["source_sha"])))):
        raise ValueError("invalid priority basis")
    freshness = "current" if basis["digest"] == current_basis["digest"] else "stale"
    weights = data["weights"]
    priority_object(weights, PRIORITY_WEIGHTS)
    if any(type(v) is not int or not 0 <= v <= 100 for v in weights.values()) or sum(weights.values()) != 100:
        raise ValueError("invalid priority weights")
    rows = data["assessments"]
    if not isinstance(rows, list) or len(rows) > MAX_RECORD_FILES:
        raise ValueError("invalid priority assessment count")
    out = {}
    required = (PRIORITY_REASON_KEYS - {"dependencies"}) | {
        "idea_id", "assessment_status", "prerequisites", "external_blockers",
        "unresolved_material_risk", "reasoning", "source_references"}
    for row in rows:
        priority_object(row, required, ("review",))
        ident = row["idea_id"]
        if not isinstance(ident, str) or ident in out:
            raise ValueError("invalid or duplicate assessment ID")
        record_link(ident)
        # A formerly valid assessment can outlive a removed idea. Retain stale
        # orphan rows as diagnostics; a current orphan is malformed.
        if ident not in ideas and freshness != "stale":
            raise ValueError("unknown assessment ID")
        for field, scale in PRIORITY_SCALES.items():
            if not isinstance(row[field], str) or row[field] not in set(scale) | {"unknown"}:
                raise ValueError(f"invalid priority dimension: {field}")
        for field, values in PRIORITY_ENUMS.items():
            if row[field] not in values:
                raise ValueError(f"invalid priority dimension: {field}")
        if row["assessment_status"] not in ("draft", "reviewed"):
            raise ValueError("invalid assessment status")
        if type(row["unresolved_material_risk"]) is not bool:
            raise ValueError("invalid material risk flag")
        priority_object(row["reasoning"], PRIORITY_REASON_KEYS)
        if not all(priority_text(v) for v in row["reasoning"].values()):
            raise ValueError("missing assessment rationale")
        for field in ("prerequisites", "external_blockers", "source_references"):
            priority_strings(row[field], unique=True)
        for target in row["prerequisites"]:
            record_link(target)
            if target == ident or (target not in ideas and freshness != "stale"):
                raise ValueError("invalid prerequisite ID")
        for ref in row["source_references"]:
            if not safe_repo_path(ref) or (ref not in refs and freshness != "stale"):
                raise ValueError("invalid assessment source reference")
        if row["assessment_status"] == "reviewed":
            priority_object(row.get("review"), ("reviewed_by", "reviewed_at", "reason"))
            review = row["review"]
            if (review["reviewed_by"] not in ("owner", "maintainer", "authorized_human") or
                    not priority_review_timestamp(review["reviewed_at"]) or
                    not priority_text(review["reason"]) or
                    f"ideas/records/{ident}.json" not in row["source_references"]):
                raise ValueError("invalid review metadata or missing canonical source")
        elif "review" in row:
            raise ValueError("draft assessment contains review metadata")
        out[ident] = row
    return out, {k: weights[k] for k in PRIORITY_WEIGHTS}, freshness, basis


def priority_score(row, weights):
    values = [PRIORITY_SCALES[k].get(row[k]) for k in PRIORITY_SCALES]
    if None in values:
        return None
    return sum(v * weights[k] for v, k in zip(values, PRIORITY_WEIGHTS))


def priority_score_text(numerator):
    if numerator is None:
        return None
    return str(numerator // 4) + ("", ".25", ".5", ".75")[numerator % 4]


def priority_fulfillment(ident, row, idea, features):
    if (idea["lifecycle_status"] in PRIORITY_EXCLUDED or
            idea["implementation_status"] in ("in_progress", "removed", "not_applicable")):
        return False
    sources = set(row["source_references"])
    if (idea["implementation_status"] == "implemented" and
            any(ev.get("relation") == "supports" for ev in idea["evidence"])):
        return True
    for ref in sorted(sources):
        if not ref.startswith("features/records/") or not ref.endswith(".json"):
            continue
        feature = features.get(ref[len("features/records/"):-len(".json")])
        if (feature and ident in feature["idea_ids"] and
                feature["lifecycle_status"] == "verified" and
                feature["implementation_status"] == "implemented" and
                feature["testing"]["status"] == "tested" and
                feature["testing"].get("outcome") == "pass" and feature["evidence"]):
            return True
    return False


def priority_report(basis, ideas, features, assessments, weights, freshness, assessment_basis=None):
    """One result for both renderers. Kahn processing blocks cyclic residuals."""
    ids = sorted(ideas)
    # Stale dependencies may refer to removed ideas; do not count them as edges.
    edges = {i: [p for p in assessments.get(i, {}).get("prerequisites", []) if p in ideas]
             for i in ids}
    reverse = {i: [] for i in ids}
    degrees = {i: len(edges[i]) for i in ids}
    for i in ids:
        for p in edges[i]:
            reverse[p].append(i)
    queue = [i for i in ids if degrees[i] == 0]
    for i in queue:
        for child in reverse[i]:
            degrees[child] -= 1
            if degrees[child] == 0:
                queue.append(child)
    residual = set(ids) - set(queue)
    fulfilled = set()
    for i in queue:
        row = assessments.get(i)
        if (row and freshness == "current" and row["assessment_status"] == "reviewed" and
                row["disposition"] == "fulfilled" and not row["external_blockers"] and
                set(row["prerequisites"]) <= fulfilled and
                priority_fulfillment(i, row, ideas[i], features)):
            fulfilled.add(i)
    records = []
    for ident in ids:
        idea = ideas[ident]
        row = assessments.get(ident)
        reasons = []
        excluded = (idea["lifecycle_status"] in PRIORITY_EXCLUDED or
                    idea["implementation_status"] in ("implemented", "in_progress", "removed", "not_applicable"))
        if excluded:
            reasons.append("canonical state excludes new work")
        if not row:
            reasons.append("unassessed")
        score = priority_score(row, weights) if row else None
        if row:
            if freshness != "current":
                reasons.append("stale assessment")
            if row["assessment_status"] != "reviewed":
                reasons.append("draft assessment")
            if row["disposition"] != "active":
                reasons.append("disposition: " + row["disposition"])
            if row["disposition"] == "fulfilled" and ident not in fulfilled:
                reasons.append("fulfillment not established")
            if row["disposition"] == "active" and excluded:
                reasons.append("conflicting active disposition")
            if score is None:
                reasons.append("unknown scoring dimensions: " + ", ".join(
                    k for k, scale in PRIORITY_SCALES.items() if row[k] not in scale))
            if row["readiness"] != "ready":
                reasons.append("readiness not established")
            if row["confidence"] not in ("medium", "high"):
                reasons.append("insufficient assessment confidence")
            if row["risk"] == "unknown" or row["unresolved_material_risk"]:
                reasons.append("unresolved or unknown risk")
            if row["external_blockers"]:
                reasons.append("external blockers")
            for target in sorted(set(row["prerequisites"]) - fulfilled):
                reasons.append("unfulfilled prerequisite: " + target)
            if ident in residual:
                reasons.append("dependency cycle or dependent on cycle")
        differences = {k: {"canonical": idea[k], "assessed": row[k]}
                       for k in ("importance", "complexity") if row and idea[k] != row[k]}
        records.append({"idea_id": ident, "title": idea["title"],
                        "canonical_importance": idea["importance"],
                        "canonical_complexity": idea["complexity"],
                        "canonical_lifecycle": idea["lifecycle_status"],
                        "canonical_implementation": idea["implementation_status"],
                        "assessment": row, "freshness": freshness if row else "absent",
                        "rating_differences": differences,
                        "score_numerator": score, "score": priority_score_text(score),
                        "fulfilled": ident in fulfilled, "eligible": not reasons,
                        "reasons": reasons})
    current = [r for r in records if r["assessment"] and freshness == "current" and
               r["assessment"]["assessment_status"] == "reviewed"]
    def key(r):
        a = r["assessment"]
        return (-r["score_numerator"], *(-PRIORITY_SCALES[k][a[k]] for k in PRIORITY_SCALES),
                r["idea_id"])
    scored = sorted((r for r in current if r["score_numerator"] is not None), key=key)
    important = sorted((r for r in current if r["assessment"]["importance"] != "unknown"),
                       key=lambda r: (-PRIORITY_SCALES["importance"][r["assessment"]["importance"]], r["idea_id"]))
    return {"schema_version": 1, "basis": basis, "assessment_basis": assessment_basis,
            "freshness": freshness, "weights": weights,
            "idea_count": len(ids), "records": records,
            "importance_ranking": [r["idea_id"] for r in important],
            "implementation_priority": [r["idea_id"] for r in scored],
            "ready_recommendations": [r["idea_id"] for r in scored if r["eligible"]],
            "diagnostics": ["stale assessment for removed idea: " + i
                            for i in sorted(set(assessments) - set(ideas))]}


def priority_markdown(report):
    def plain(value):
        return _report_plain(str(value))
    out = ["# Idea prioritization (derived)", "",
           "> Decision support only; review and evidence claims are not authenticated.",
           "", "Current basis: " + report["basis"]["digest"],
           "Assessment basis: " + (report["assessment_basis"]["digest"]
                                   if report["assessment_basis"] else "absent"),
           "Assessment source SHA (claimed): " + ((report["assessment_basis"] or {}).get("source_sha", "not supplied")),
           "Freshness: " + report["freshness"],
           "Weights: " + ", ".join(f"{k}={v}" for k, v in report["weights"].items()),
           f"Canonical ideas: {report['idea_count']}", ""]
    for key, label in (("importance_ranking", "Importance ranking"),
                       ("implementation_priority", "Implementation priority"),
                       ("ready_recommendations", "Ready recommendations")):
        out.extend(["## " + label, ""])
        out.extend([f"{n}. {plain(i)}" for n, i in enumerate(report[key], 1)] or ["None."])
        out.append("")
    out.extend(["## All ideas and eligibility", "",
                "| ID | Title | State | Score / 100 | Eligible | Reasons |",
                "| --- | --- | --- | --- | --- | --- |"])
    for r in report["records"]:
        a = r["assessment"]
        state = "unassessed" if a is None else a["assessment_status"] + "/" + r["freshness"]
        out.append("| " + " | ".join(plain(x) for x in
                   (r["idea_id"], r["title"], state, r["score"] or "unscored",
                    "yes" if r["eligible"] else "no", "; ".join(r["reasons"]))) + " |")
    for r in report["records"]:
        a = r["assessment"]
        if not a:
            continue
        out.extend(["", "### " + plain(r["idea_id"]), "",
                    "| Dimension | Assessment | Rationale |", "| --- | --- | --- |"])
        for k in sorted(PRIORITY_REASON_KEYS):
            if k == "dependencies":
                value = ", ".join(a["prerequisites"]) or "none"
                if a["external_blockers"]:
                    value += "; external blockers: " + ", ".join(a["external_blockers"])
            else:
                value = a[k]
            out.append("| " + " | ".join(plain(x) for x in (k, value, a["reasoning"][k])) + " |")
        out.extend(["", "Canonical importance / complexity: " +
                    plain(r["canonical_importance"]) + " / " + plain(r["canonical_complexity"]),
                    "Rating differences: " + plain(", ".join(sorted(r["rating_differences"])) or "none"),
                    "Source references: " + plain(", ".join(a["source_references"])),
                    "External blockers: " + plain(", ".join(a["external_blockers"]) or "none"),
                    "Material risk unresolved: " + str(a["unresolved_material_risk"]),
                    "Fulfilled for ranking: " + str(r["fulfilled"])])
    out.extend(["", "## Diagnostics", ""])
    out.extend([plain(d) for d in report["diagnostics"]] or ["None."])
    return "\n".join(out) + "\n"


def prioritize(root, basis_only=False, output_format="markdown"):
    try:
        basis, ideas, features, refs = priority_catalog(root)
        if basis_only:
            result = json.dumps(basis, ensure_ascii=True, indent=2) + "\n"
        else:
            rows, weights, freshness, assessment_basis = priority_load(root, ideas, refs, basis)
            report = priority_report(basis, ideas, features, rows, weights, freshness, assessment_basis)
            if output_format == "json":
                result = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
            elif output_format == "markdown":
                result = priority_markdown(report)
            else:
                raise ValueError("unknown priority report format")
        encoded = result.encode("utf-8", errors="strict")
    except (ValueError, OSError, RecursionError, UnicodeError) as exc:
        print("FAIL:", ascii(str(exc)), file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return 0



# Optional conversation capture v1. Proposal review only; never apply.
CAPTURE_MAX_BYTES = 4 * 1024 * 1024
CAPTURE_MAX_ITEMS = 256
CAPTURE_MAX_SOURCES = 128
CAPTURE_MAX_TEXT = 16 * 1024
CAPTURE_MAX_BODY = 64 * 1024
CAPTURE_CLASSES = {"new_idea", "idea_refinement", "feature_proposal", "alternative",
                   "preference", "requirement", "decision", "rejected_approach",
                   "open_question", "relationship", "implementation_claim",
                   "testing_claim", "out_of_scope"}
CAPTURE_OPS = {
    "same": {"no_change", "create_context", "append_context"},
    "refinement": {"refine_record", "add_relationships", "create_context", "append_context"},
    "related": {"create_idea", "create_feature", "add_relationships", "create_context", "append_context"},
    "new": {"create_idea", "create_feature", "create_context"},
    "conflict": {"no_change"}, "unresolved": {"no_change"},
}
CAPTURE_DESCRIPTIVE = {
    "ideas": {"title", "summary", "categories", "benefits", "risks"},
    "features": {"title", "summary", "acceptance_criteria"},
}


def capture_object(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError("invalid capture object fields")


def capture_enum(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ValueError("invalid capture enum")


def capture_id(value, pattern=r"(?:IDEA|FEAT)-[0-9]{6}"):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("invalid capture identifier")
    return value


def capture_text(value, limit=CAPTURE_MAX_TEXT):
    if (not isinstance(value, str) or not value.strip() or
            len(value.encode("utf-8")) > limit or "\x00" in value or
            "\r" in value.replace("\r\n", "\n") or value.startswith("\ufeff")):
        raise ValueError("invalid or oversized capture text")


def capture_list(value, pattern=None, nonempty=False):
    if not isinstance(value, list) or len(value) > CAPTURE_MAX_ITEMS or (nonempty and not value):
        raise ValueError("invalid capture list size")
    for entry in value:
        if pattern is None:
            capture_text(entry)
        else:
            capture_id(entry, pattern)
    if len(set(value)) != len(value):
        raise ValueError("duplicate capture list entry")


def capture_read(root, path, limit):
    # Unlike the catalog fingerprint, the proposal digest binds raw bytes.
    priority_path(root, path)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized capture input")
    text = raw.decode("utf-8", errors="strict")
    if text.startswith("\ufeff") or "\x00" in text or "\r" in text.replace("\r\n", "\n"):
        raise ValueError("invalid capture input text")
    return raw, text


def capture_validate_basis(value):
    if not isinstance(value, dict):
        raise ValueError("invalid capture basis")
    kind = value.get("target_kind")
    capture_enum(kind, {"git", "local"})
    fields = {"algorithm", "digest", "target_kind"}
    if kind == "git":
        fields |= {"repository", "branch", "source_sha"}
    capture_object(value, fields)
    if value["algorithm"] != PRIORITY_ALGORITHM:
        raise ValueError("invalid capture basis algorithm")
    capture_id(value["digest"], r"[0-9a-f]{64}")
    if kind == "git":
        capture_text(value["repository"])
        capture_text(value["branch"])
        capture_id(value["source_sha"], r"[0-9a-f]{40}")


def capture_validate_sources(sources):
    if not isinstance(sources, list) or len(sources) > CAPTURE_MAX_SOURCES:
        raise ValueError("invalid capture source count")
    seen = set()
    for row in sources:
        capture_object(row, {"id", "kind", "description", "locator", "attribution"})
        ident = capture_id(row["id"], r"S[0-9]{6}")
        if ident in seen:
            raise ValueError("duplicate capture source")
        seen.add(ident)
        capture_enum(row["kind"], {"conversation", "meeting_notes", "issue_discussion",
                                   "document", "repository", "other"})
        capture_enum(row["attribution"], {"human", "assistant", "joint", "unknown"})
        capture_text(row["description"])
        if row["locator"] is not None:
            capture_text(row["locator"])
    return seen


def capture_payload_text(value):
    # Supported canonical v1 proposal payloads contain only integer/string/list/object
    # values; reject unbounded nested lists, exotic numbers and invalid text.
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in node:
                capture_text(key)
            stack.extend(node.values())
        elif isinstance(node, list):
            if len(node) > CAPTURE_MAX_ITEMS:
                raise ValueError("oversized capture payload list")
            stack.extend(node)
        elif isinstance(node, str):
            capture_text(node)
        elif type(node) is not int:
            raise ValueError("unsupported capture payload value")


def capture_section(ident):
    return "ideas" if ident.startswith("IDEA-") else "features"


def capture_intrinsic_fields(fields, section):
    """Check fixed v1 descriptive payload shape before contextual selection.

    Host schema extensions are checked against the projected record later.
    The portable v1 payload contract does not change with catalog freshness.
    """
    for key, value in fields.items():
        if key in {"title", "summary"}:
            capture_text(value)
            if len(value) < (3 if key == "title" else 10):
                raise ValueError("capture descriptive text too short: " + key)
        elif key in {"categories", "benefits", "risks", "acceptance_criteria"}:
            if not isinstance(value, list):
                raise ValueError("expected capture descriptive list: " + key)
            if key in {"categories", "acceptance_criteria"} and not value:
                raise ValueError("empty capture descriptive list: " + key)
            for entry in value:
                capture_text(entry)
            if key == "categories" and len(set(value)) != len(value):
                raise ValueError("duplicate capture category")
        else:
            raise ValueError("unsupported capture descriptive field: " + key)


def capture_intrinsic_creation(record, section):
    capture_intrinsic_fields({k: record[k] for k in CAPTURE_DESCRIPTIVE[section]}, section)
    if section == "ideas":
        capture_enum(record["kind"], {"feature", "research", "architecture", "process", "product", "other"})
        origin = record["origin"]
        capture_object(origin, {"created_by", "source"})
        capture_enum(origin["created_by"], {"human", "assistant", "joint", "imported"})
        capture_text(origin["source"])
    else:
        capture_enum(record["kind"], {"capability", "integration", "workflow", "other"})
    # Creation links are part of the proposal itself and retain its limit.
    links = record["related_ideas" if section == "ideas" else "idea_ids"]
    capture_list(links, r"IDEA-[0-9]{6}")
    if record["id"] in links:
        raise ValueError("capture self relationship")
    raw = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError("oversized proposed capture record")


def capture_validate_items(items, sources):
    if not isinstance(items, list) or len(items) > CAPTURE_MAX_ITEMS:
        raise ValueError("invalid capture item count")
    seen, creations, mutations = set(), set(), set()
    for row in items:
        capture_object(row, {"id", "classification", "source_ids", "match_disposition",
                             "candidate_ids", "target_id", "summary", "rationale",
                             "uncertainties", "review_state", "operation", "payload"})
        ident = capture_id(row["id"], r"C[0-9]{6}")
        if ident in seen:
            raise ValueError("duplicate capture item")
        seen.add(ident)
        capture_enum(row["classification"], CAPTURE_CLASSES)
        capture_enum(row["match_disposition"], CAPTURE_OPS)
        allowed = CAPTURE_OPS[row["match_disposition"]]
        if row["classification"] == "out_of_scope":
            allowed = {"no_change"}
        capture_enum(row["operation"], allowed)
        capture_enum(row["review_state"], {"pending", "retain", "reject", "defer"})
        capture_list(row["source_ids"], r"S[0-9]{6}", nonempty=True)
        if not set(row["source_ids"]) <= sources:
            raise ValueError("unknown capture source reference")
        capture_list(row["candidate_ids"], r"(?:IDEA|FEAT)-[0-9]{6}")
        capture_list(row["uncertainties"])
        capture_text(row["summary"])
        capture_text(row["rationale"])
        target, op, payload = row["target_id"], row["operation"], row["payload"]
        if target is not None:
            capture_id(target)
        if op != "no_change" and target is None:
            raise ValueError("capture operation needs target")
        if row["classification"] == "out_of_scope" and op != "no_change":
            raise ValueError("out-of-scope capture operation")
        if row["classification"] in {"implementation_claim", "testing_claim", "decision", "rejected_approach"} and op not in {"no_change", "create_context", "append_context"}:
            raise ValueError("claim or decision requires contextual review only")
        if row["match_disposition"] == "unresolved" and not row["uncertainties"]:
            raise ValueError("unresolved capture needs uncertainty")
        if (row["classification"] != "out_of_scope" and
                row["match_disposition"] in {"same", "refinement", "conflict"} and
                (target is None or target not in row["candidate_ids"])):
            raise ValueError("existing match requires declared candidate target")
        if row["classification"] != "out_of_scope" and row["match_disposition"] == "related" and not row["candidate_ids"]:
            raise ValueError("related capture requires a candidate")
        if row["match_disposition"] == "new" and target in row["candidate_ids"]:
            raise ValueError("new capture cannot target an existing candidate")
        if op == "no_change":
            capture_object(payload, set())
            continue
        section = capture_section(target)
        if op in {"create_idea", "create_feature"}:
            if (op == "create_idea") != (section == "ideas"):
                raise ValueError("capture creation target type mismatch")
            if target in creations:
                raise ValueError("duplicate proposed creation")
            creations.add(target)
            capture_object(payload, {"record"})
            record = payload["record"]
            common = {"schema_version", "id", "title", "summary", "kind",
                      "lifecycle_status", "implementation_status", "testing", "evidence"}
            extra = ({"origin", "importance", "complexity", "categories", "benefits", "risks", "related_ideas"}
                     if section == "ideas" else {"idea_ids", "acceptance_criteria", "release_membership"})
            capture_object(record, common | extra)
            capture_payload_text(record)
            if (record["id"] != target or type(record["schema_version"]) is not int or
                    record["schema_version"] != 1 or
                    record["lifecycle_status"] != ("captured" if section == "ideas" else "proposed") or
                    record["implementation_status"] != "not_planned" or
                    record["testing"] != {"status": "untested"} or record["evidence"] != []):
                raise ValueError("nonconservative capture creation")
            if section == "ideas":
                if record["importance"] != "unknown" or record["complexity"] != "unknown":
                    raise ValueError("nonconservative capture ratings")
            elif record["release_membership"] != "NOT_ASSERTED":
                raise ValueError("capture release assertion forbidden")
            capture_intrinsic_creation(record, section)
        elif op == "refine_record":
            capture_object(payload, {"fields"})
            fields = payload["fields"]
            if not isinstance(fields, dict) or not fields or not set(fields) <= CAPTURE_DESCRIPTIVE[section]:
                raise ValueError("protected or empty capture refinement")
            capture_payload_text(fields)
            capture_intrinsic_fields(fields, section)
        elif op == "add_relationships":
            capture_object(payload, {"idea_ids"})
            capture_list(payload["idea_ids"], r"IDEA-[0-9]{6}", nonempty=True)
            if target in payload["idea_ids"]:
                raise ValueError("capture self relationship")
        else:
            capture_object(payload, {"body"})
            capture_text(payload["body"], CAPTURE_MAX_BODY)
        group = "context" if op in {"create_context", "append_context"} else op
        key = (target, group)
        if key in mutations:
            raise ValueError("competing capture operations")
        mutations.add(key)
    for target, op in mutations:
        if target in creations and op in {"refine_record", "add_relationships"}:
            raise ValueError("new record must contain its own fields and links")


def capture_load(root):
    path = root / "capture/proposal.json"
    if not priority_path(root, path, optional=True):
        return None, None
    raw, text = capture_read(root, path, CAPTURE_MAX_BYTES)
    doc = parse_json(text)
    if not within_depth(doc) or not valid_unicode(doc):
        raise ValueError("invalid capture JSON depth or Unicode")
    capture_object(doc, {"schema_version", "basis", "sources", "items"})
    if type(doc["schema_version"]) is not int or doc["schema_version"] != 1:
        raise ValueError("unsupported capture schema version")
    capture_validate_basis(doc["basis"])
    sources = capture_validate_sources(doc["sources"])
    capture_validate_items(doc["items"], sources)
    return doc, hashlib.sha256(raw).hexdigest()


def capture_preview_json(value, level=0):
    """Exact indented JSON preview, including already bounded Decimal tokens."""
    if isinstance(value, Decimal):
        token = str(value)
        parse_decimal(token)
        return token
    if isinstance(value, dict) and value:
        items = [json.dumps(key, ensure_ascii=False) + ": " +
                 capture_preview_json(child, level + 1) for key, child in value.items()]
        opening, closing = "{", "}"
    elif isinstance(value, list) and value:
        items = [capture_preview_json(child, level + 1) for child in value]
        opening, closing = "[", "]"
    else:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    return (opening + "\n" + ",\n".join("  " * (level + 1) + item for item in items) +
            "\n" + "  " * level + closing)


def capture_record_check(record, schema, section):
    errors = shape(record, schema, record["id"])
    kind = "idea" if section == "ideas" else "feature"
    errors.extend(canonical_text_issues(record, COMPARE_STANDARD[kind], record["id"]))
    if errors:
        raise ValueError("; ".join(errors))
    # Exact preview serialization, not a claim about arbitrary future formatting.
    raw = (capture_preview_json(record) + "\n").encode("utf-8")
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError("oversized projected capture record")
    links = record["related_ideas" if section == "ideas" else "idea_ids"]
    # Canonical projections are constrained by their schema and byte limit,
    # not by the per-proposal list cap. Existing links are not new inputs.
    if not isinstance(links, list):
        raise ValueError("invalid projected capture relationships")
    for link in links:
        capture_id(link, r"IDEA-[0-9]{6}")
    if len(set(links)) != len(links):
        raise ValueError("duplicate projected capture relationship")
    if record["id"] in links:
        raise ValueError("capture self relationship")
    return links


def capture_context_change(root, row, target):
    section = capture_section(target)
    path = root / "context" / section / (target + ".md")
    exists = priority_path(root, path, optional=True)
    op = row["operation"]
    if (op == "append_context") != exists:
        raise ValueError("capture dossier existence mismatch")
    body = row["payload"]["body"]
    if exists:
        raw, _ = capture_read(root, path, MAX_DOSSIER_BYTES)
        addition = ("\n\n" + body + "\n").encode("utf-8")
    else:
        raw = b""
        addition = (f"# {target} — Context\n\n[Canonical record](../../{section}/records/{target}.json)\n\n"
                    + body + "\n").encode("utf-8")
    if len(raw) + len(addition) > MAX_DOSSIER_BYTES:
        raise ValueError("oversized projected capture dossier")
    return {"path": path.relative_to(root).as_posix(),
            "original_bytes": len(raw), "original_digest": hashlib.sha256(raw).hexdigest() if exists else None,
            "addition": addition.decode("utf-8"), "projected_bytes": len(raw) + len(addition),
            "projected_digest": hashlib.sha256(raw + addition).hexdigest()}


def capture_selection(root, doc, ideas, features):
    existing = {**ideas, **features}
    existing_folded = {ident.casefold() for ident in existing}
    schemas = {}
    for section, singular in (("ideas", "idea"), ("features", "feature")):
        _, text = capture_read(root, root / section / "schema/v1" / (singular + ".schema.json"), MAX_RECORD_BYTES)
        schemas[section] = parse_json(text)
    items = sorted(doc["items"], key=lambda row: row["id"])
    all_new = {r["target_id"] for r in items if r["operation"] in {"create_idea", "create_feature"}}
    retained_new = {r["target_id"] for r in items if r["operation"] in {"create_idea", "create_feature"} and r["review_state"] == "retain"}
    results, diagnostics, retained_rows = [], [], {}
    for row in items:
        ident, target, op = row["id"], row["target_id"], row["operation"]
        problems, change = [], None
        retained = row["review_state"] == "retain"
        try:
            if not set(row["candidate_ids"]) <= existing.keys():
                raise ValueError("unknown canonical capture candidate")
            if target is not None and op == "no_change" and target not in existing and target not in all_new:
                raise ValueError("unknown no-change target")
            if op in {"create_idea", "create_feature"} and target.casefold() in existing_folded:
                raise ValueError("capture creation collision (case-insensitive)")
            if op not in {"create_idea", "create_feature", "no_change"}:
                if row["match_disposition"] == "new" and target not in all_new:
                    raise ValueError("new dossier requires a proposed creation")
                if target not in existing and target not in all_new:
                    raise ValueError("unknown capture target")
                if retained and target not in existing and target not in retained_new:
                    raise ValueError("capture target excluded from retained selection")
            if op in {"create_idea", "create_feature", "refine_record", "add_relationships"}:
                section = capture_section(target)
                if op in {"create_idea", "create_feature"}:
                    after = row["payload"]["record"]
                    before = None
                else:
                    original = existing[target]
                    after = dict(original)
                    if op == "refine_record":
                        fields = row["payload"]["fields"]
                        before = {k: original[k] for k in fields}
                        after.update(fields)
                    else:
                        key = "related_ideas" if section == "ideas" else "idea_ids"
                        additions = row["payload"]["idea_ids"]
                        before = {key: original[key]}
                        if set(additions) & set(original[key]):
                            raise ValueError("relationship already exists")
                        after[key] = original[key] + additions
                links = capture_record_check(after, schemas[section], section)
                known = set(ideas) | (retained_new if retained else all_new)
                if not set(links) <= known:
                    raise ValueError("capture relationship target missing or excluded")
                changed = after if before is None else {k: after[k] for k in before}
                change = {"before": before, "after": changed}
                if retained:
                    combined = retained_rows.setdefault(target, dict(existing.get(target, {})))
                    combined.update(changed)
            elif op in {"create_context", "append_context"}:
                change = capture_context_change(root, row, target)
        except (ValueError, OSError, RecursionError, UnicodeError, TypeError, KeyError) as exc:
            problems.append(str(exc))
            # Nonretained contextual proposals never block an otherwise valid retained batch.
            diagnostics.append({"item_id": ident, "message": str(exc), "blocking": retained})
        blockers = []
        if row["match_disposition"] in {"conflict", "unresolved"}:
            blockers.append("contextual reconciliation required")
        if row["classification"] in {"implementation_claim", "testing_claim"}:
            blockers.append("claim is not verified evidence")
        if row["review_state"] != "retain":
            blockers.append("not retained")
        results.append({"item": row, "proposed_change": change, "diagnostics": problems,
                        "review_blockers": blockers})
    # Validate the combined retained projection, not merely independent changes.
    for target, record in sorted(retained_rows.items()):
        try:
            section = capture_section(target)
            links = capture_record_check(record, schemas[section], section)
            if not set(links) <= set(ideas) | retained_new:
                raise ValueError("combined retained relationship target excluded")
        except (ValueError, TypeError, KeyError, UnicodeError) as exc:
            diagnostics.append({"target_id": target, "message": str(exc)})
    for section, rows in (("ideas", ideas), ("features", features)):
        # Existing record entries include the optional placeholder.
        folder = root / section / "records"
        count = len(priority_entries(root, folder))
        if count + sum(capture_section(x) == section for x in retained_new) > MAX_RECORD_FILES:
            diagnostics.append({"section": section, "message": "projected record count exceeds limit"})
        folder = root / "context" / section
        count = len(priority_entries(root, folder)) if priority_path(root, folder, directory=True, optional=True) else 0
        if count + sum(r["operation"] == "create_context" and r["review_state"] == "retain" and
                       capture_section(r["target_id"]) == section for r in items) > MAX_RECORD_FILES:
            diagnostics.append({"section": section, "message": "projected dossier count exceeds limit"})
    return results, diagnostics


def capture_report(root, basis, ideas, features, doc, digest):
    report = {"schema_version": 1, "current_basis": basis, "proposal_basis": None,
              "proposal_digest": digest, "freshness": "no_proposal", "sources": [],
              "items": [], "diagnostics": [], "summary": {},
              "target_binding": "operator must independently confirm repository, branch and revision",
              "authority": "advisory only; no permission to write or implement"}
    if doc is None:
        return report, 0
    report["proposal_basis"] = doc["basis"]
    report["sources"] = sorted(doc["sources"], key=lambda r: r["id"])
    report["summary"] = {field: {v: sum(r[field] == v for r in doc["items"])
                               for v in sorted({r[field] for r in doc["items"]})}
                         for field in ("operation", "review_state", "match_disposition")}
    if doc["basis"]["digest"] != basis["digest"]:
        report["freshness"] = "stale"
        report["items"] = [{"item": r, "proposed_change": None, "diagnostics": [],
                            "review_blockers": ["stale basis; reconcile first"]}
                           for r in sorted(doc["items"], key=lambda r: r["id"])]
        report["diagnostics"] = [{"message": "stale capture basis; no current-record preflight"}]
        return report, 1
    report["freshness"] = "current"
    report["items"], report["diagnostics"] = capture_selection(root, doc, ideas, features)
    return report, int(any(d.get("blocking", True) for d in report["diagnostics"]))


def capture_markdown(report):
    # Indented JSON blocks keep all untrusted prose inert and preserve details.
    lines = ["# Conversation capture (derived)", "", "Advisory only; no write or implementation authority.",
             "", "Freshness: " + report["freshness"], "", "## Basis and review summary", ""]
    header = {k: v for k, v in report.items() if k not in {"items", "sources"}}
    def block(value):
        lines.extend("    " + line for line in json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True).splitlines())
        lines.append("")
    block(header)
    global_findings = [d for d in report["diagnostics"] if "item_id" not in d]
    if global_findings:
        lines.extend(["## Global findings", ""])
        for finding in global_findings:
            lines.append("- " + search_plain(finding.get("message", "Unspecified diagnostic")))
        lines.append("")
    lines.extend(["## Sources", ""])
    block(report["sources"])
    lines.extend(["## Review overview", "",
                  "| Item | Classification | Match | Selection | Findings |",
                  "| --- | --- | --- | --- | --- |"])
    for row in report["items"]:
        item = row["item"]
        findings = len(row["diagnostics"]) + len(row["review_blockers"])
        lines.append(f"| {item['id']} | {cell(item['classification'])} | {item['match_disposition']} | {item['review_state']} | {findings} |")
    lines.append("")
    for row in report["items"]:
        item = row["item"]
        lines.extend(["## " + item["id"] + " — " + item["operation"], "",
                      "Summary:", ""])
        # Keep arbitrary source prose in inert indented blocks, not live Markdown.
        lines.extend("    " + line for line in ascii(item["summary"]).splitlines())
        lines.append("")
        block(row)
    return "\n".join(lines) + "\n"


def capture(root, output_format="markdown"):
    try:
        basis, ideas, features, _ = priority_catalog(root)
        doc, digest = capture_load(root)
        report, status = capture_report(root, basis, ideas, features, doc, digest)
        if output_format == "json":
            result = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
        elif output_format == "markdown":
            result = capture_markdown(report)
        else:
            raise ValueError("unknown capture report format")
        encoded = result.encode("utf-8")
    except (ValueError, OSError, RecursionError, UnicodeError, TypeError) as exc:
        print("FAIL:", ascii(str(exc)), file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return status



# Advanced catalog search v1: derived, read-only, no independent authority.
SEARCH_QUERY_ALGORITHM = "provenistem-search-query-sha256-v1"
SEARCH_FIELDS = ("id", "title", "summary", "categories", "benefits", "risks",
                 "decision_reason", "origin_source", "acceptance_criteria",
                 "evidence_claims", "context")
SEARCH_PRESENCE = {"present", "absent"}
SEARCH_FILTERS = {
    "record_type": {"idea", "feature"},
    "kind": {"feature", "research", "architecture", "process", "product", "other",
             "capability", "integration", "workflow"},
    "lifecycle_status": {"captured", "triaged", "exploring", "decision_ready",
                         "adopted", "parked", "rejected", "superseded", "duplicate",
                         "retired", "proposed", "planned", "in_progress",
                         "implemented", "verified", "deprecated"},
    "implementation_status": {"not_planned", "planned", "in_progress",
                              "implemented", "removed", "not_applicable"},
    "testing_status": {"untested", "planned", "in_progress", "tested"},
    "testing_outcome": {"pass", "fail", "mixed", "inconclusive", "missing"},
    "importance": {"critical", "high", "medium", "low", "unknown", "not_applicable"},
    "complexity": {"trivial", "low", "medium", "high", "very_high", "unknown", "not_applicable"},
    "category": None,
    "category_presence": SEARCH_PRESENCE | {"not_applicable"},
    "origin_created_by": {"human", "assistant", "joint", "imported", "not_applicable"},
    "decision_presence": SEARCH_PRESENCE | {"not_applicable"},
    "evidence_presence": SEARCH_PRESENCE,
    "context_presence": SEARCH_PRESENCE,
    "originating_idea": None,
    "associated_feature": None,
    "referenced_idea": None,
    "referencing_idea": None,
    "related_id": None,
    "associated_feature_presence": SEARCH_PRESENCE | {"not_applicable"},
}
SEARCH_RELATIONS = {"originating_idea": "originating_ideas",
                    "associated_feature": "associated_features",
                    "referenced_idea": "referenced_ideas",
                    "referencing_idea": "referencing_ideas"}
SEARCH_SORTS = {"relevance", "id", "title", "importance", "complexity"}
SEARCH_MAX_QUERY = 128 * 1024
SEARCH_MAX_OUTPUT = 4 * 1024 * 1024


def search_normalize(value):
    return " ".join(value.casefold().split())


def search_text(value):
    if not isinstance(value, str) or not value.strip() or not valid_unicode(value) or "\x00" in value:
        raise ValueError("search expression or filter value must be nonblank valid text")
    return value


def search_identifier(value, prefix="(?:IDEA|FEAT)"):
    if not isinstance(value, str) or not re.fullmatch(prefix + r"-[0-9]{6}", value):
        raise ValueError("invalid standard search record ID")
    return value


def search_digest(query):
    body = json.dumps(query, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256((SEARCH_QUERY_ALGORITHM + "\0" + body).encode("utf-8")).hexdigest()


def search_request(args):
    """Normalize only an explicit, finite request; no executable query language."""
    expressions = set()
    raw_terms = args.term or []
    raw_phrases = args.phrase or []
    if len(raw_terms) + len(raw_phrases) > 32:
        raise ValueError("at most 32 text expressions")
    for kind, values in (("term", raw_terms), ("phrase", raw_phrases)):
        for raw in values:
            value = search_normalize(search_text(raw))
            if len(raw.encode("utf-8")) > 1024 or len(value.encode("utf-8")) > 1024:
                raise ValueError("text expression exceeds 1 KiB")
            if kind == "term" and " " in value:
                raise ValueError("individual term must not contain whitespace; use --phrase")
            expressions.add((kind, value))
    fields = set(args.field or ("title", "summary"))
    if not fields <= set(SEARCH_FIELDS):
        raise ValueError("unsupported searchable field")
    if "context" in fields and not args.include_context:
        raise ValueError("context field requires --include-context")
    if args.include_context:
        fields.add("context")
    filters = {}
    clauses = args.filter or []
    if len(clauses) > 64:
        raise ValueError("at most 64 filter clauses")
    for clause in clauses:
        field, sep, value = clause.partition("=")
        if not sep or field not in SEARCH_FILTERS:
            raise ValueError("unsupported filter; use field=value")
        search_text(value)
        allowed = SEARCH_FILTERS[field]
        if allowed is not None and value not in allowed:
            raise ValueError("invalid filter value for " + field)
        if field in SEARCH_RELATIONS or field == "related_id":
            prefix = "FEAT" if field == "associated_feature" else (
                "(?:IDEA|FEAT)" if field == "related_id" else "IDEA")
            search_identifier(value, prefix)
        filters.setdefault(field, set()).add(value)
    if args.id is not None:
        search_identifier(args.id)
    sort = args.sort or ("relevance" if expressions else "id")
    direction = args.direction or "asc"
    if args.categories:
        if args.sort is not None or args.direction is not None or args.excerpt:
            raise ValueError("category discovery uses fixed label order and no excerpts")
        sort = "category"
    elif sort == "relevance" and args.direction is not None:
        raise ValueError("relevance has a fixed strongest-first order")
    limit = 100 if args.limit is None else args.limit
    offset = 0 if args.offset is None else args.offset
    if not 1 <= limit <= 500 or offset < 0:
        raise ValueError("limit must be 1–500 and offset nonnegative")
    if offset and (args.expect_basis is None or args.expect_query is None):
        raise ValueError("nonzero offset requires both expected digests")
    for value in (args.expect_basis, args.expect_query):
        if value is not None and not re.fullmatch(r"[a-f0-9]{64}", value):
            raise ValueError("expected digest must be 64 lowercase hexadecimal characters")
    if args.source_sha is not None and not re.fullmatch(r"[a-f0-9]{40}", args.source_sha):
        raise ValueError("source SHA must be 40 lowercase hexadecimal characters")
    query = {"id": args.id, "expressions": [{"kind": k, "value": v} for k, v in sorted(expressions)],
             "match": args.match or "all", "fields": sorted(fields),
             "include_context": bool(args.include_context),
             "filters": {k: sorted(v) for k, v in sorted(filters.items())},
             "sort": sort, "direction": direction, "mode": "categories" if args.categories else "records",
             "excerpt": bool(args.excerpt), "limit": limit, "source_sha": args.source_sha}
    if len(json.dumps(query, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")) > SEARCH_MAX_QUERY:
        raise ValueError("normalized search request exceeds 128 KiB")
    return query, offset


def search_standard(row, kind):
    """Require standard field semantics without rejecting compatible host extensions."""
    def string(value):
        return isinstance(value, str)
    def strings(value):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    def require(condition, field):
        if not condition:
            raise ValueError("unsupported custom search structure: " + field)
    search_identifier(row.get("id"), "IDEA" if kind == "idea" else "FEAT")
    require(type(row.get("schema_version")) is int and row["schema_version"] == 1, "schema_version")
    for field in ("title", "summary"):
        require(string(row.get(field)), field)
    idea = kind == "idea"
    kinds = ({"feature", "research", "architecture", "process", "product", "other"}
             if idea else {"capability", "integration", "workflow", "other"})
    states = ({"captured", "triaged", "exploring", "decision_ready"} | DECISION_STATES
              if idea else {"proposed", "planned", "in_progress", "implemented", "verified",
                            "deprecated", "retired"})
    for field, allowed in (("kind", kinds), ("lifecycle_status", states),
                           ("implementation_status", SEARCH_FILTERS["implementation_status"] -
                            (set() if idea else {"not_applicable"}))):
        require(string(row.get(field)) and row[field] in allowed, field)
    testing = row.get("testing")
    require(isinstance(testing, dict), "testing")
    require(string(testing.get("status")) and testing["status"] in SEARCH_FILTERS["testing_status"], "testing.status")
    if "outcome" in testing:
        require(string(testing["outcome"]) and testing["outcome"] in
                SEARCH_FILTERS["testing_outcome"] - {"missing"}, "testing.outcome")
    evidence = row.get("evidence")
    require(isinstance(evidence, list) and all(isinstance(e, dict) and string(e.get("claim"))
                                             for e in evidence), "evidence.claim")
    for field in (("categories", "benefits", "risks", "related_ideas") if idea
                  else ("acceptance_criteria", "idea_ids")):
        require(strings(row.get(field)), field)
    for field in (("categories", "related_ideas") if idea else ("idea_ids",)):
        require(len(set(row[field])) == len(row[field]), field + " uniqueness")
    if idea:
        for field in ("importance", "complexity"):
            require(string(row.get(field)) and row[field] in SEARCH_FILTERS[field] -
                    {"not_applicable"}, field)
        origin = row.get("origin")
        require(isinstance(origin, dict) and string(origin.get("source")) and
                string(origin.get("created_by")) and origin["created_by"] in
                SEARCH_FILTERS["origin_created_by"] - {"not_applicable"}, "origin")
        if "decision" in row:
            require(isinstance(row["decision"], dict) and string(row["decision"].get("reason")), "decision.reason")
    else:
        require(row.get("release_membership") == "NOT_ASSERTED", "release_membership")


def search_presence(value):
    return "present" if value else "absent"


def search_state(value, applicable=True):
    if not applicable:
        return {"state": "inapplicable", "value": None}
    if value is None:
        return {"state": "missing", "value": None}
    return {"state": "unknown" if value == "unknown" else "known", "value": value}


def search_preview(value, limit):
    return value[:limit], len(value) > limit


def search_lookups(ideas, features):
    if ideas.keys() & features.keys():
        raise ValueError("ambiguous search record identity")
    groups = {key: {v: [] for v in SEARCH_RELATIONS.values()} for key in list(ideas) + list(features)}
    for key, row in ideas.items():
        search_standard(row, "idea")
        for target in row["related_ideas"]:
            groups[key]["referenced_ideas"].append(target)
            groups[target]["referencing_ideas"].append(key)
    for key, row in features.items():
        search_standard(row, "feature")
        for target in row["idea_ids"]:
            groups[key]["originating_ideas"].append(target)
            groups[target]["associated_features"].append(key)
    return groups


def search_metadata(row, kind, groups, context_path):
    idea = kind == "idea"
    values = {"record_type": kind, "kind": row["kind"],
              "lifecycle_status": row["lifecycle_status"],
              "implementation_status": row["implementation_status"],
              "testing_status": row["testing"]["status"],
              "testing_outcome": row["testing"].get("outcome", "missing"),
              "importance": row["importance"] if idea else "not_applicable",
              "complexity": row["complexity"] if idea else "not_applicable",
              "category": row["categories"] if idea else [],
              "category_presence": search_presence(row["categories"]) if idea else "not_applicable",
              "origin_created_by": row["origin"]["created_by"] if idea else "not_applicable",
              "decision_presence": search_presence("decision" in row) if idea else "not_applicable",
              "evidence_presence": search_presence(row["evidence"]),
              "context_presence": search_presence(context_path),
              "associated_feature_presence": search_presence(groups["associated_features"]) if idea else "not_applicable"}
    for field, group in SEARCH_RELATIONS.items():
        values[field] = groups[group]
    values["related_id"] = [target for group in groups.values() for target in group]
    return values


def search_fields(root, row, selected, context_path):
    direct = {"id", "title", "summary", "categories", "benefits", "risks", "acceptance_criteria"}
    idea = row["id"].startswith("IDEA-")
    idea_only = {"categories", "benefits", "risks", "decision_reason", "origin_source"}
    for field in selected:
        if (not idea and field in idea_only) or (idea and field == "acceptance_criteria"):
            continue
        if field in direct:
            raw = row.get(field, [])
        elif field == "decision_reason":
            raw = row.get("decision", {}).get("reason", [])
        elif field == "origin_source":
            raw = row.get("origin", {}).get("source", [])
        elif field == "evidence_claims":
            raw = [e["claim"] for e in row["evidence"]]
        elif field == "context" and context_path:
            # Existing validation establishes exact heading and first nonblank backlink.
            lines = priority_bytes(root, root / context_path, MAX_DOSSIER_BYTES).decode("utf-8").split("\n")
            first = next(i for i in range(1, len(lines)) if lines[i].strip())
            raw = "\n".join(lines[first + 1:])
        else:
            raw = []
        for value in raw if isinstance(raw, list) else [raw]:
            yield field, search_normalize(value)


def search_text_matches(root, row, query, context_path):
    expressions = query["expressions"]
    if not expressions:
        return [], None, True
    matches = [{"kind": e["kind"], "expression": e["value"], "fields": [], "tier": 7}
               for e in expressions]
    excerpt = None
    excerpt_key = None
    for field, value in search_fields(root, row, query["fields"], context_path):
        for idx, item in enumerate(matches):
            needle = item["expression"]
            pos = value.find(needle)
            if pos < 0:
                continue
            tier = (1 if field == "id" and needle == value else
                    2 if field == "title" and needle == value else
                    3 if field == "title" else 4 if field == "summary" else
                    6 if field == "context" else 5)
            if field not in item["fields"]:
                item["fields"].append(field)
            item["tier"] = min(item["tier"], tier)
            if query["excerpt"]:
                key = (tier, idx, field, value, pos)
                if excerpt_key is None or key < excerpt_key:
                    excerpt_key = key
                    start = max(0, pos - 40)
                    end = min(len(value), start + 160)
                    excerpt = {"field": field, "expression": needle, "text": value[start:end],
                               "normalized": True, "start": start, "truncated_before": start > 0,
                               "truncated_after": end < len(value)}
    found = [m for m in matches if m["fields"]]
    passed = len(found) == len(expressions) if query["match"] == "all" else bool(found)
    return found, excerpt, passed


def search_filter_matches(values, filters):
    matched = {}
    for key, wanted in filters.items():
        value = values[key]
        actual = set(value if isinstance(value, list) else [value])
        selected = sorted(actual.intersection(wanted))
        if not selected:
            return None
        matched[key] = selected
    return matched


def search_distributions(ids, features):
    result = {"count": len(ids)}
    for key in ("lifecycle_status", "implementation_status", "testing_status", "testing_outcome"):
        counts = {}
        for ident in ids:
            row = features[ident]
            value = (row["testing"]["status"] if key == "testing_status" else
                     row["testing"].get("outcome", "missing") if key == "testing_outcome" else row[key])
            counts[value] = counts.get(value, 0) + 1
        result[key] = counts
    return result


def search_record(row, kind, values, groups, context_path, found, matched, excerpt, features, exact_id_match):
    title, title_cut = search_preview(row["title"], 200)
    summary, summary_cut = search_preview(row["summary"], 240)
    idea = kind == "idea"
    return {"id": row["id"], "record_type": kind, "kind": row["kind"],
            "path": f"{kind}s/records/{row['id']}.json",
            "title": title, "title_truncated": title_cut,
            "summary": summary, "summary_truncated": summary_cut,
            "lifecycle_status": row["lifecycle_status"],
            "implementation_status": row["implementation_status"],
            "testing_status": row["testing"]["status"],
            "testing_outcome": search_state(row["testing"].get("outcome")),
            "importance": search_state(row.get("importance"), idea),
            "complexity": search_state(row.get("complexity"), idea),
            "origin_created_by": search_state(row["origin"]["created_by"] if idea else None, idea),
            **{k: values[k] for k in ("category_presence", "decision_presence", "evidence_presence",
                                      "context_presence", "associated_feature_presence")},
            "context_path": context_path, "exact_id_match": exact_id_match,
            "text_matches": found, "filter_matches": matched,
            "relationship_counts": {k: len(v) for k, v in groups.items()},
            "associated_feature_facts": search_distributions(groups["associated_features"], features) if idea else None,
            "excerpt": excerpt}


def search_report(root, basis, ideas, features, refs, query, offset):
    """Compute all matching IDs, then materialize only the selected result page."""
    groups = search_lookups(ideas, features)
    rows = {**ideas, **features}
    for field in list(SEARCH_RELATIONS) + ["related_id"]:
        for ident in query["filters"].get(field, []):
            if ident not in rows:
                raise ValueError("unknown relationship filter target: " + ident)
    candidates = []
    category_counts = {}
    category_absent = category_inapplicable = 0
    for ident, row in rows.items():
        if query["id"] is not None and ident != query["id"]:
            continue
        kind = "idea" if ident in ideas else "feature"
        path = f"context/{kind}s/{ident}.md"
        context_path = path if path in refs else None
        values = search_metadata(row, kind, groups[ident], context_path)
        matched = search_filter_matches(values, query["filters"])
        if matched is None:
            continue
        found, _, passed = search_text_matches(root, row, dict(query, excerpt=False), context_path)
        if not passed:
            continue
        tiers = [m["tier"] for m in found]
        candidates.append((ident, (-len(tiers), *(-tiers.count(i) for i in range(1, 7)))))
        if query["mode"] == "categories":
            if kind == "feature":
                category_inapplicable += 1
            elif not row["categories"]:
                category_absent += 1
            else:
                for label in set(row["categories"]):
                    category_counts[label] = category_counts.get(label, 0) + 1
    category_summary = None
    if query["mode"] == "categories":
        labels = sorted(category_counts)
        count = len(labels)
        results = [{"category": label, "idea_count": category_counts[label]}
                   for label in labels[offset:offset + query["limit"]]]
        category_summary = {"total_categories": count, "matching_records": len(candidates),
                            "absent": category_absent, "inapplicable": category_inapplicable}
    else:
        candidates.sort(key=lambda item: item[0])
        sort = query["sort"]
        reverse = query["direction"] == "desc"
        if sort == "relevance":
            candidates.sort(key=lambda item: item[1])
        elif sort == "id":
            candidates.sort(key=lambda item: item[0], reverse=reverse)
        elif sort == "title":
            candidates.sort(key=lambda item: search_normalize(rows[item[0]]["title"]), reverse=reverse)
        else:
            order = (["critical", "high", "medium", "low"] if sort == "importance" else
                     ["trivial", "low", "medium", "high", "very_high"])
            if reverse:
                order.reverse()
            order += ["unknown", "not_applicable"]
            candidates.sort(key=lambda item: order.index(rows[item[0]].get(sort, "not_applicable")
                                                        if item[0] in ideas else "not_applicable"))
        count = len(candidates)
        results = []
        for ident, _ in candidates[offset:offset + query["limit"]]:
            row = rows[ident]
            kind = "idea" if ident in ideas else "feature"
            path = f"context/{kind}s/{ident}.md"
            context_path = path if path in refs else None
            values = search_metadata(row, kind, groups[ident], context_path)
            matched = search_filter_matches(values, query["filters"])
            found, excerpt, passed = search_text_matches(root, row, query, context_path)
            if not passed or matched is None:
                raise ValueError("catalog changed during search; retry on stable snapshot")
            results.append(search_record(row, kind, values, groups[ident], context_path,
                                         found, matched, excerpt, features, query["id"] is not None))
    more = offset + len(results) < count
    return {"schema_version": 1, "basis": basis, "query": query,
            "query_digest": {"algorithm": SEARCH_QUERY_ALGORITHM, "digest": search_digest(query)},
            "mode": query["mode"], "source_sha": query["source_sha"],
            "catalog_counts": {"ideas": len(ideas), "features": len(features)},
            "pagination": {"total_matches": count, "returned": len(results), "offset": offset,
                           "limit": query["limit"], "has_more": more,
                           "next_offset": offset + len(results) if more else None},
            "results": results, "category_summary": category_summary, "diagnostics": [],
            "authority": "Read-only recorded facts; no evidence authentication, source SHA verification, "
                         "fulfillment, approval, implementation or release authority."}


def search_plain(value):
    # Encode punctuation that can form GFM autolinks; escape controls before table rendering.
    value = "".join(ch if not _markdown_control(ch)
                    else "\\u%04x" % ord(ch) for ch in str(value))
    return legacy_cell(value).replace(":", "&#58;").replace("@", "&#64;").replace(".", "&#46;").replace("/", "&#47;")


def excerpt_text(excerpt):
    return (("… " if excerpt["truncated_before"] else "") +
            search_plain(excerpt["text"]) +
            (" …" if excerpt["truncated_after"] else ""))


def dossier_excerpt_lines(row):
    dossier = row.get("dossier") or {}
    return ["- " + side + " dossier excerpt: " + excerpt_text(item)
            for side, item in dossier.get("excerpts", {}).items() if item is not None]


def search_markdown(report):
    page = report["pagination"]
    out = ["# Catalog search (derived)", "", "> " + report["authority"],
           "> Links resolve from the catalog root; retain only with authorization.", "",
           f"Matches: {page['total_matches']}; returned: {page['returned']}; offset: {page['offset']}; limit: {page['limit']}.",
           f"Catalog basis: {report['basis']['digest']}",
           f"Query digest: {report['query_digest']['digest']}", ""]
    if report["mode"] == "categories":
        out += ["| Category | Matching ideas |", "| --- | ---: |"]
        for row in report["results"]:
            out.append(f"| {search_plain(row['category'])} | {row['idea_count']} |")
    else:
        out += ["| ID | Title preview | Lifecycle | Implementation | Testing |",
                "| --- | --- | --- | --- | --- |"]
        for row in report["results"]:
            ident = row["id"]
            out.append(f"| [{ident}]({row['path']}) | {search_plain(row['title'])} | "
                       f"{search_plain(row['lifecycle_status'])} | {search_plain(row['implementation_status'])} | "
                       f"{search_plain(row['testing_status'])} |")
        for row in report["results"]:
            out += ["", "### " + row["id"], "", "Summary: " + search_plain(row["summary"])]
            if row["context_path"]:
                out.append(f" [Context dossier]({row['context_path']})")
            if row["exact_id_match"]:
                out.append("- Exact canonical ID matched.")
            for match in row["text_matches"]:
                out.append(f"- {search_plain(match['expression'])}: {search_plain(', '.join(match['fields']))}; tier {match['tier']}")
            for field, values in row["filter_matches"].items():
                out.append(f"- {search_plain(field)}: {search_plain(', '.join(values))}")
            if row["excerpt"] is not None:
                out.append("- Excerpt: " + excerpt_text(row["excerpt"]))
    out += ["", "No matching results." if not report["results"] else "Complete structured report (inert data):", ""]
    out += ["    " + line for line in json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True).splitlines()]
    return "\n".join(out) + "\n"


def search(root, args, parser):
    try:
        query, offset = search_request(args)
    except (ValueError, UnicodeError) as exc:
        parser.error(ascii(str(exc)))
    try:
        try:
            basis, ideas, features, refs = priority_catalog(root)
        except AttributeError as exc:
            # Host-customized schemas may permit incompatible types before
            # the legacy semantic validator reaches our standard-field checks.
            raise ValueError("unsupported custom catalog structure; search requires standard v1 field semantics") from exc
        if args.expect_basis is not None and args.expect_basis != basis["digest"]:
            raise ValueError("catalog basis changed; restart search")
        if args.expect_query is not None and args.expect_query != search_digest(query):
            raise ValueError("query digest changed; restart search")
        report = search_report(root, basis, ideas, features, refs, query, offset)
        result = (json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
                  if args.format == "json" else search_markdown(report))
        encoded = result.encode("utf-8")
        if len(encoded) > SEARCH_MAX_OUTPUT:
            raise ValueError("search response exceeds 4 MiB; use smaller page or narrower query")
    except (ValueError, OSError, RecursionError, UnicodeError, TypeError, KeyError) as exc:
        print("FAIL:", ascii(str(exc)), file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return 0



# Catalog comparison v1: two explicit, validated, stable catalog snapshots.
COMPARE_REQUEST_ALGORITHM = "provenistem-comparison-request-sha256-v1"
COMPARE_VALUE_ALGORITHM = "provenistem-comparison-value-sha256-v1"
COMPARE_CLASSES = ("added", "removed", "modified", "representation_only", "unchanged")
COMPARE_DOMAINS = ("existence", "identity", "description", "origin", "lifecycle",
                   "implementation", "testing", "importance", "complexity", "categories",
                   "benefits", "risks", "decision", "relationships", "acceptance_criteria",
                   "evidence", "context", "release_membership", "extensions", "representation")
COMPARE_FIELDS = {"schema_version": "identity", "id": "identity", "kind": "identity",
                  "title": "description", "summary": "description", "origin": "origin",
                  "lifecycle_status": "lifecycle", "implementation_status": "implementation",
                  "testing": "testing", "importance": "importance", "complexity": "complexity",
                  "categories": "categories", "benefits": "benefits", "risks": "risks",
                  "decision": "decision", "related_ideas": "relationships",
                  "idea_ids": "relationships", "acceptance_criteria": "acceptance_criteria",
                  "evidence": "evidence", "release_membership": "release_membership"}
COMPARE_MEMBERSHIP = {"categories", "related_ideas", "idea_ids"}
COMPARE_MAX_OUTPUT = 4 * 1024 * 1024
# Frozen from the standard v1 schemas, not loaded from either host.
COMPARE_STANDARD = json.loads("{\"idea\":{\"$schema\":\"https://json-schema.org/draft/2020-12/schema\",\"title\":\"Portable Idea Record v1\",\"type\":\"object\",\"required\":[\"schema_version\",\"id\",\"title\",\"summary\",\"kind\",\"origin\",\"lifecycle_status\",\"implementation_status\",\"testing\",\"importance\",\"complexity\",\"categories\",\"benefits\",\"risks\",\"related_ideas\",\"evidence\"],\"properties\":{\"schema_version\":{\"type\":\"integer\",\"const\":1},\"id\":{\"type\":\"string\",\"pattern\":\"^IDEA-[0-9]{6}$\"},\"title\":{\"type\":\"string\",\"minLength\":3},\"summary\":{\"type\":\"string\",\"minLength\":10},\"kind\":{\"type\":\"string\",\"enum\":[\"feature\",\"research\",\"architecture\",\"process\",\"product\",\"other\"]},\"origin\":{\"type\":\"object\",\"required\":[\"created_by\",\"source\"],\"properties\":{\"created_by\":{\"type\":\"string\",\"enum\":[\"human\",\"assistant\",\"joint\",\"imported\"]},\"source\":{\"type\":\"string\",\"minLength\":1}},\"additionalProperties\":false},\"lifecycle_status\":{\"type\":\"string\",\"enum\":[\"captured\",\"triaged\",\"exploring\",\"decision_ready\",\"adopted\",\"parked\",\"rejected\",\"superseded\",\"duplicate\",\"retired\"]},\"implementation_status\":{\"type\":\"string\",\"enum\":[\"not_planned\",\"planned\",\"in_progress\",\"implemented\",\"removed\",\"not_applicable\"]},\"testing\":{\"type\":\"object\",\"required\":[\"status\"],\"properties\":{\"status\":{\"type\":\"string\",\"enum\":[\"untested\",\"planned\",\"in_progress\",\"tested\"]},\"outcome\":{\"type\":\"string\",\"enum\":[\"pass\",\"fail\",\"mixed\",\"inconclusive\"]},\"refs\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"minLength\":1},\"minItems\":1,\"uniqueItems\":false}},\"additionalProperties\":false},\"importance\":{\"type\":\"string\",\"enum\":[\"critical\",\"high\",\"medium\",\"low\",\"unknown\"]},\"complexity\":{\"type\":\"string\",\"enum\":[\"trivial\",\"low\",\"medium\",\"high\",\"very_high\",\"unknown\"]},\"categories\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"minLength\":1},\"minItems\":1,\"uniqueItems\":true},\"benefits\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"minLength\":1},\"minItems\":0,\"uniqueItems\":false},\"risks\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"minLength\":1},\"minItems\":0,\"uniqueItems\":false},\"related_ideas\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"pattern\":\"^IDEA-[0-9]{6}$\"},\"minItems\":0,\"uniqueItems\":true},\"evidence\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"required\":[\"relation\",\"claim\",\"repository\",\"commit\",\"path\"],\"properties\":{\"relation\":{\"type\":\"string\",\"enum\":[\"supports\",\"contradicts\",\"context\",\"derived_from\"]},\"claim\":{\"type\":\"string\",\"minLength\":1},\"repository\":{\"type\":\"string\",\"minLength\":1},\"commit\":{\"type\":\"string\",\"pattern\":\"^[a-f0-9]{40}$\"},\"path\":{\"type\":\"string\",\"minLength\":1}},\"additionalProperties\":false},\"minItems\":0,\"uniqueItems\":false},\"decision\":{\"type\":\"object\",\"required\":[\"decided_by\",\"decided_at\",\"reason\"],\"properties\":{\"decided_by\":{\"type\":\"string\",\"enum\":[\"owner\",\"maintainer\",\"authorized_human\"]},\"decided_at\":{\"type\":\"string\",\"pattern\":\"^\\\\d{4}-\\\\d{2}-\\\\d{2}T\\\\d{2}:\\\\d{2}:\\\\d{2}Z$\"},\"reason\":{\"type\":\"string\",\"minLength\":1}},\"additionalProperties\":false}},\"additionalProperties\":false},\"feature\":{\"$schema\":\"https://json-schema.org/draft/2020-12/schema\",\"title\":\"Portable Feature Record v1\",\"type\":\"object\",\"required\":[\"schema_version\",\"id\",\"title\",\"summary\",\"kind\",\"lifecycle_status\",\"implementation_status\",\"idea_ids\",\"acceptance_criteria\",\"testing\",\"evidence\",\"release_membership\"],\"properties\":{\"schema_version\":{\"type\":\"integer\",\"const\":1},\"id\":{\"type\":\"string\",\"pattern\":\"^FEAT-[0-9]{6}$\"},\"title\":{\"type\":\"string\",\"minLength\":3},\"summary\":{\"type\":\"string\",\"minLength\":10},\"kind\":{\"type\":\"string\",\"enum\":[\"capability\",\"integration\",\"workflow\",\"other\"]},\"lifecycle_status\":{\"type\":\"string\",\"enum\":[\"proposed\",\"planned\",\"in_progress\",\"implemented\",\"verified\",\"deprecated\",\"retired\"]},\"implementation_status\":{\"type\":\"string\",\"enum\":[\"not_planned\",\"planned\",\"in_progress\",\"implemented\",\"removed\"]},\"idea_ids\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"pattern\":\"^IDEA-[0-9]{6}$\"},\"minItems\":0,\"uniqueItems\":true},\"acceptance_criteria\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"minLength\":1},\"minItems\":1,\"uniqueItems\":false},\"testing\":{\"type\":\"object\",\"required\":[\"status\"],\"properties\":{\"status\":{\"type\":\"string\",\"enum\":[\"untested\",\"planned\",\"in_progress\",\"tested\"]},\"outcome\":{\"type\":\"string\",\"enum\":[\"pass\",\"fail\",\"mixed\",\"inconclusive\"]},\"refs\":{\"type\":\"array\",\"items\":{\"type\":\"string\",\"minLength\":1},\"minItems\":1,\"uniqueItems\":false}},\"additionalProperties\":false},\"evidence\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"required\":[\"kind\",\"claim\",\"source_sha\",\"source_path\",\"receipt\"],\"properties\":{\"kind\":{\"type\":\"string\",\"enum\":[\"implementation\",\"test\",\"audit\",\"other\"]},\"claim\":{\"type\":\"string\",\"minLength\":1},\"source_sha\":{\"type\":\"string\",\"pattern\":\"^[a-f0-9]{40}$\"},\"source_path\":{\"type\":\"string\",\"minLength\":1},\"receipt\":{\"type\":\"string\",\"minLength\":1}},\"additionalProperties\":false},\"minItems\":0,\"uniqueItems\":false},\"release_membership\":{\"type\":\"string\",\"const\":\"NOT_ASSERTED\"}},\"additionalProperties\":false}}")


def compare_digest(algorithm, data):
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256((algorithm + "\0" + encoded).encode("utf-8")).hexdigest()


def compare_typed(value):
    """Exact tagged JSON values; do not expand decimal exponents or round."""
    if value is None:
        return ["null"]
    if isinstance(value, bool):
        return ["boolean", value]
    if isinstance(value, (int, Decimal)):
        sign, digits, exponent = Decimal(value).as_tuple()
        if not any(digits):
            return ["number", 0, "0", 0]
        digits = list(digits)
        while digits[-1] == 0:
            digits.pop()
            exponent += 1
        return ["number", sign, "".join(str(x) for x in digits), exponent]
    if isinstance(value, str):
        return ["string", value]
    if isinstance(value, list):
        return ["array", [compare_typed(x) for x in value]]
    if isinstance(value, dict):
        return ["object", [[k, compare_typed(v)] for k, v in sorted(value.items())]]
    raise ValueError("unsupported comparison value")


def compare_value_digest(value):
    return compare_digest(COMPARE_VALUE_ALGORITHM, compare_typed(value))


def compare_schema_projection(spec, annotations=False):
    """Normalize supported schema syntax only, not arbitrary values inside enum/const."""
    if not isinstance(spec, dict):
        raise ValueError("invalid schema node")
    result = {}
    for key, value in spec.items():
        if key == "title" and not annotations:
            continue
        if key == "properties":
            result[key] = {k: compare_schema_projection(v, annotations) for k, v in value.items()}
        elif key == "items":
            result[key] = compare_schema_projection(value, annotations)
        elif key in ("required", "enum"):
            unique = {json_identity(v): v for v in value}
            result[key] = sorted(unique.values(), key=lambda v: compare_value_digest(v))
        elif key == "const":
            # Existing shape() requires the same concrete type for const.
            # Numerical JSON equality alone would hide integer/Decimal drift.
            result[key] = [type(value).__name__, compare_typed(value)]
        else:
            result[key] = value
    return result


def compare_schema_annotations(spec, parts=()):
    result = {}
    if "title" in spec:
        result[compare_pointer(*parts, "title")] = spec["title"]
    for key, child in spec.get("properties", {}).items():
        result.update(compare_schema_annotations(child, parts + ("properties", key)))
    if "items" in spec:
        result.update(compare_schema_annotations(spec["items"], parts + ("items",)))
    return result


def compare_schema_check(spec, kind):
    if not valid_unicode(spec) or not within_depth(spec) or schema_issues(spec, kind):
        raise ValueError("unsupported comparison schema")
    standard = COMPARE_STANDARD[kind]
    props = spec.get("properties", {})
    if not set(standard["properties"]) <= props.keys():
        raise ValueError("incompatible standard v1 properties")
    required = set(spec.get("required", []))
    # Required standard fields must match exactly; only declared host-owned
    # extension fields may introduce additional required properties.
    if required & standard["properties"].keys() != set(standard["required"]) or not required <= props.keys():
        raise ValueError("incompatible required properties")
    projected = dict(spec)
    projected["properties"] = {k: props[k] for k in standard["properties"]}
    projected["required"] = standard["required"]
    if json_identity(compare_schema_projection(projected)) != json_identity(compare_schema_projection(standard)):
        raise ValueError("incompatible standard v1 schema")
    return set(props) - set(standard["properties"])


def compare_schema_report(before, after, allow):
    result = {}
    for kind in ("idea", "feature"):
        a, b = before["schemas"][kind], after["schemas"][kind]
        same = json_identity(compare_schema_projection(a)) == json_identity(compare_schema_projection(b))
        annotations = json_identity(compare_schema_annotations(a)) != json_identity(compare_schema_annotations(b))
        path = f"{kind}s/schema/v1/{kind}.schema.json"
        left, right = before["files"][path], after["files"][path]
        if not same and not allow:
            raise ValueError("compatible schema drift requires --allow-schema-drift: " + kind)
        result[kind] = {"classification": "compatible_drift" if not same else
                        "identical" if left == right else "representation_only",
                        "validation_structure_changed": not same,
                        "annotations_changed": annotations,
                        "annotation_only_changed": same and annotations,
                        "before": {"path": path, "digest": left, "side": "before"},
                        "after": {"path": path, "digest": right, "side": "after"}}
    return result


def compare_dossier_body(raw):
    lines = raw.decode("utf-8").split("\n")
    first = next(i for i in range(1, len(lines)) if lines[i].strip())
    # Exclude administrative blank separators; preserve later body whitespace.
    start = next(i for i in range(first + 1, len(lines)) if lines[i].strip())
    return "\n".join(lines[start:])


def compare_load(root, side, claimed_sha):
    """Reconcile the exact normalized comparison inputs with the existing basis."""
    try:
        basis, ideas, features, refs = priority_catalog(root)
        # A row introduced between inventory enumeration and validation must
        # not appear in a successful report without a fingerprinted file.
        listed = ({f"ideas/records/{ident}.json" for ident in ideas} |
                  {f"features/records/{ident}.json" for ident in features})
        fingerprinted = {path for path in refs if path.startswith(
            ("ideas/records/", "features/records/"))}
        if listed != fingerprinted:
            raise ValueError("catalog record membership changed during comparison read; retry on stable snapshot")
        schemas, files, dossiers = {}, {}, {}
        digest = hashlib.sha256()
        digest.update(PRIORITY_ALGORITHM.encode("ascii") + b"\0")
        rows = {**ideas, **features}
        for path in sorted(refs):
            raw = priority_bytes(root, root / path, MAX_DOSSIER_BYTES if path.startswith("context/") else MAX_RECORD_BYTES)
            _update_catalog_digest(digest, path, raw)
            files[path] = hashlib.sha256(raw).hexdigest()
            if path.startswith("context/"):
                ident = Path(path).stem
                body = compare_dossier_body(raw)
                dossiers[ident] = {"path": path, "digest": files[path],
                                   "body_digest": hashlib.sha256(body.encode("utf-8")).hexdigest()}
            elif "/schema/" in path:
                kind = "idea" if path.startswith("ideas/") else "feature"
                spec = parse_json(raw.decode("utf-8"))
                compare_schema_check(spec, kind)
                schemas[kind] = spec
            else:
                ident = Path(path).stem
                if json_identity(parse_json(raw.decode("utf-8"))) != json_identity(rows[ident]):
                    raise ValueError("record changed during comparison read")
        if digest.hexdigest() != basis["digest"]:
            raise ValueError("catalog changed during comparison read")
        for kind, records in (("idea", ideas), ("feature", features)):
            for row in records.values():
                search_standard(row, kind)
                if shape(row, COMPARE_STANDARD[kind] | {
                        "properties": COMPARE_STANDARD[kind]["properties"],
                        "additionalProperties": True}, "standard v1"):
                    raise ValueError("incompatible standard record")
        if ideas.keys() & features.keys():
            raise ValueError("ambiguous canonical record identity")
        return {"root": root, "basis": basis, "source_sha": claimed_sha, "ideas": ideas, "features": features,
                "rows": rows, "groups": search_lookups(ideas, features), "schemas": schemas,
                "files": files, "dossiers": dossiers}
    except (ValueError, OSError, UnicodeError, RecursionError, AttributeError, TypeError, KeyError,
            StopIteration, OverflowError) as exc:
        raise ValueError(side + " catalog: " + str(exc)) from exc


def compare_request(args):
    if args.before_root is None or args.after_root is None:
        raise ValueError("compare requires both explicit roots")
    if args.context_excerpts and not args.details:
        raise ValueError("--context-excerpts requires --details")
    if args.id is not None:
        search_identifier(args.id)
    filters = {}
    supplied = 0
    for key, allowed in (("record_type", {"idea", "feature"}), ("change", set(COMPARE_CLASSES)),
                         ("domain", set(COMPARE_DOMAINS))):
        values = getattr(args, key) or []
        supplied += len(values)
        if not set(values) <= allowed:
            raise ValueError("invalid comparison filter: " + key)
        filters[key] = sorted(set(values))
    if supplied > 64:
        raise ValueError("at most 64 comparison filter clauses")
    limit = 100 if args.limit is None else args.limit
    offset = 0 if args.offset is None else args.offset
    if not 1 <= limit <= 500 or offset < 0:
        raise ValueError("limit must be 1–500 and offset nonnegative")
    bindings = (args.expect_before_basis, args.expect_after_basis, args.expect_comparison)
    if offset and any(v is None for v in bindings):
        raise ValueError("nonzero offset requires all three expected digests")
    for v in bindings:
        if v is not None and not re.fullmatch(r"[0-9a-f]{64}", v):
            raise ValueError("expected digest must be 64 lowercase hex characters")
    for v in (args.before_sha, args.after_sha):
        if v is not None and not re.fullmatch(r"[0-9a-f]{40}", v):
            raise ValueError("claimed SHA must be 40 lowercase hex characters")
    query = {"id": args.id, "filters": filters, "include_unchanged": bool(args.include_unchanged),
             "details": bool(args.details), "context_excerpts": bool(args.context_excerpts),
             "allow_schema_drift": bool(args.allow_schema_drift), "limit": limit,
             "before_sha": args.before_sha, "after_sha": args.after_sha}
    if len(json.dumps(query, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")) > 128 * 1024:
        raise ValueError("comparison request exceeds 128 KiB")
    return query, offset


def compare_pointer(*parts):
    return "/" + "/".join(p.replace("~", "~0").replace("/", "~1") for p in parts)


def compare_kind(ident):
    return "idea" if ident.startswith("IDEA-") else "feature"


def compare_field_domain(kind, key):
    return COMPARE_FIELDS.get(key, "extensions") if key in COMPARE_STANDARD[kind]["properties"] else "extensions"


def compare_semantic(row, kind):
    if row is None:
        return None
    return {k: sorted(v) if k in COMPARE_MEMBERSHIP and k in COMPARE_STANDARD[kind]["properties"] else v
            for k, v in row.items()}


def compare_occurrences(a, b, details=False, membership=False):
    """Multiset accounting, deterministic original occurrence order; no inferred pairing."""
    counts_a, counts_b = {}, {}
    for seq, counts in ((a, counts_a), (b, counts_b)):
        for value in seq:
            key = json_identity(value)
            counts[key] = counts.get(key, 0) + 1
    common = sum(min(n, counts_b.get(k, 0)) for k, n in counts_a.items())
    added, removed = len(b) - common, len(a) - common
    ordered_equal = json_identity(a) == json_identity(b)
    # Compare the stable earliest-occurrence projections of shared values;
    # duplicate values have no independent identity, so no replacement pairing.
    def common_order(sequence, other_counts):
        remaining = dict(other_counts)
        result = []
        for value in sequence:
            key = json_identity(value)
            if remaining.get(key, 0):
                remaining[key] -= 1
                result.append(key)
        return result
    order_changed = common_order(a, counts_b) != common_order(b, counts_a)
    sequence = ("unchanged" if ordered_equal else "reordered" if not added and not removed else
                "mixed" if (added and removed) or order_changed else "additions" if added else "removals")
    result = {"before_count": len(a), "after_count": len(b), "added_count": added,
              "removed_count": removed, "unchanged_count": common,
              "sequence": sequence, "common_order_changed": order_changed,
              "membership_only": membership}
    if details:
        for label, source, other, count in (("added", b, counts_a, added), ("removed", a, counts_b, removed)):
            remainder = dict(other)
            items = []
            for value in source:
                key = json_identity(value)
                if remainder.get(key, 0):
                    remainder[key] -= 1
                elif len(items) < 20:
                    items.append(compare_descriptor(value, True, True))
            result[label] = {"entries": items, "truncated": count > len(items)}
    return result


def compare_descriptor(value, present, details=False, applicable=True, record_present=True,
                       unknown=False, limit=160):
    if not record_present:
        return {"state": "record_absent"}
    if not applicable:
        return {"state": "inapplicable"}
    if not present:
        return {"state": "missing"}
    tagged = compare_typed(value)
    state = ("null" if value is None else "unknown" if unknown and value == "unknown" else
             "empty" if isinstance(value, (str, list, dict)) and not value else "known")
    result = {"state": state, "type": tagged[0], "digest": compare_value_digest(value)}
    if isinstance(value, (str, list, dict)):
        result["length"] = len(value)
    if details:
        preview = value if isinstance(value, str) else json.dumps(tagged, ensure_ascii=True, separators=(",", ":"))
        result["preview"] = preview[:limit]
        result["truncated"] = len(preview) > limit
        result["preview_encoding"] = "text" if isinstance(value, str) else "tagged-json"
    return result


def compare_field_changes(a, b, kind, details):
    out = []
    a_fields, b_fields = a or {}, b or {}
    standard = COMPARE_STANDARD[kind]["properties"]
    for key in sorted(a_fields.keys() | b_fields.keys()):
        x, y = a_fields.get(key), b_fields.get(key)
        p, q = key in a_fields, key in b_fields
        membership = key in COMPARE_MEMBERSHIP and key in standard
        equal = p == q and json_identity(x) == json_identity(y)
        if equal:
            continue
        domain = compare_field_domain(kind, key)
        semantic = not (membership and p and q and set(x) == set(y))
        limit = 200 if key == "title" else 240 if key == "summary" else 160
        unknown = key in ("importance", "complexity") and key in standard
        row = {"path": compare_pointer(key), "domain": domain, "semantic": semantic,
               "before": compare_descriptor(x, p, details, record_present=a is not None, unknown=unknown, limit=limit),
               "after": compare_descriptor(y, q, details, record_present=b is not None, unknown=unknown, limit=limit)}
        if (p or q) and (not p or isinstance(x, list)) and (not q or isinstance(y, list)):
            row["collection"] = compare_occurrences(x if p else [], y if q else [], details, membership)
        if key in ("testing", "decision", "origin") and key in standard:
            left, right = x or {}, y or {}
            row["fields"] = []
            for child in sorted(left.keys() | right.keys()):
                if child in left and child in right and json_identity(left[child]) == json_identity(right[child]):
                    continue
                nested = {"path": compare_pointer(key, child),
                          "before": compare_descriptor(left.get(child), child in left, details, record_present=a is not None),
                          "after": compare_descriptor(right.get(child), child in right, details, record_present=b is not None)}
                if key == "testing" and child == "refs":
                    nested["collection"] = compare_occurrences(left.get(child, []), right.get(child, []), details)
                row["fields"].append(nested)
        out.append(row)
    return out


def compare_dossier_text(snapshot, item, side):
    if item is None:
        return ""
    try:
        raw = priority_bytes(snapshot["root"], snapshot["root"] / item["path"], MAX_DOSSIER_BYTES)
        if hashlib.sha256(raw).hexdigest() != item["digest"]:
            raise ValueError("dossier changed during comparison")
        return compare_dossier_body(raw)
    except (ValueError, OSError, UnicodeError, StopIteration) as exc:
        raise ValueError(side + " catalog dossier: " + str(exc)) from exc


def compare_dossier(a, b, excerpts, before, after):
    classification = ("absent" if a is None and b is None else "added" if a is None else
                      "removed" if b is None else "unchanged" if a["digest"] == b["digest"] else "modified")
    result = {"classification": classification,
              "body_changed": (a or {}).get("body_digest") != (b or {}).get("body_digest")}
    for side, item in (("before", a), ("after", b)):
        result[side] = None if item is None else {k: item[k] for k in ("path", "digest", "body_digest")} | {"side": side}
    if excerpts and result["body_changed"]:
        left = compare_dossier_text(before, a, "before")
        right = compare_dossier_text(after, b, "after")
        prefix = 0
        while prefix < min(len(left), len(right)) and left[prefix] == right[prefix]:
            prefix += 1
        suffix = 0
        while suffix < min(len(left), len(right)) - prefix and left[-1-suffix] == right[-1-suffix]:
            suffix += 1
        result["excerpts"] = {}
        for side, item, body in (("before", a, left), ("after", b, right)):
            start = max(0, prefix - 40)
            end = min(len(body), start + 160)
            result["excerpts"][side] = None if item is None else {
                "text": body[start:end], "offset": start, "change_start": prefix,
                "change_end": len(body) - suffix, "truncated_before": start > 0,
                "truncated_after": end < len(body)}
    return result


def compare_relations(before, after, ident, details):
    result = {}
    for group in SEARCH_RELATIONS.values():
        left = set(before["groups"].get(ident, {}).get(group, []))
        right = set(after["groups"].get(ident, {}).get(group, []))
        add, remove = sorted(right - left), sorted(left - right)
        item = {"before_count": len(left), "after_count": len(right),
                "added_count": len(add), "removed_count": len(remove),
                "derived": group in ("associated_features", "referencing_ideas")}
        if details:
            item["added"] = {"ids": add[:20], "truncated": len(add) > 20}
            item["removed"] = {"ids": remove[:20], "truncated": len(remove) > 20}
        result[group] = item
    return result


def compare_associated(snapshot, ident):
    if ident not in snapshot["ideas"]:
        return None
    return search_distributions(snapshot["groups"][ident]["associated_features"], snapshot["features"])


def compare_record(before, after, ident, details=False, excerpts=False, materialize=True):
    kind = compare_kind(ident)
    a, b = before["rows"].get(ident), after["rows"].get(ident)
    path = f"{kind}s/records/{ident}.json"
    da, db = before["files"].get(path), after["files"].get(path)
    semantic = json_identity(compare_semantic(a, kind)) == json_identity(compare_semantic(b, kind))
    classification = ("added" if a is None else "removed" if b is None else
                      "modified" if not semantic else "representation_only" if da != db else "unchanged")
    # Full paths/values are materialized only for a returned page. Domain discovery
    # still inspects every field of every canonical record.
    domains = set()
    for key in (a or {}).keys() | (b or {}).keys():
        x, y = (a or {}).get(key), (b or {}).get(key)
        if (key in (a or {})) == (key in (b or {})) and json_identity(x) == json_identity(y):
            continue
        domain = compare_field_domain(kind, key)
        if key in COMPARE_MEMBERSHIP and domain != "extensions" and isinstance(x, list) and isinstance(y, list) and set(x) == set(y):
            domains.add("representation")
        else:
            domains.add(domain)
    if classification in ("added", "removed"):
        domains.add("existence")
    if classification == "representation_only":
        domains.add("representation")
    dossier = compare_dossier(before["dossiers"].get(ident), after["dossiers"].get(ident), excerpts,
                               before, after)
    if dossier["classification"] not in ("unchanged", "absent"):
        domains.add("context")
    relations = compare_relations(before, after, ident, details)
    edge_affected = any(v["added_count"] or v["removed_count"] for v in relations.values())
    assoc_a, assoc_b = compare_associated(before, ident), compare_associated(after, ident)
    derived_affected = any(v["derived"] and (v["added_count"] or v["removed_count"]) for v in relations.values())
    if kind == "idea" and a is not None and b is not None and assoc_a != assoc_b:
        derived_affected = True
    if edge_affected or derived_affected:
        domains.add("relationships")
    result = {"id": ident, "record_type": kind, "classification": classification,
              "domains": sorted(domains), "affected": classification != "unchanged" or bool(domains),
              "derived_relationship_affected": derived_affected, "dossier": dossier,
              "relationships": relations}
    if not materialize:
        return result
    for side, row, digest in (("before", a, da), ("after", b, db)):
        if row is None:
            result[side] = {"present": False, "state": "record_absent", "side": side}
        else:
            result[side] = {"present": True, "side": side, "path": path, "digest": digest,
                            "title": row["title"][:200], "title_truncated": len(row["title"]) > 200,
                            "summary": row["summary"][:240], "summary_truncated": len(row["summary"]) > 240,
                            "importance": compare_descriptor(row.get("importance"), "importance" in row, details, kind == "idea", unknown=True),
                            "complexity": compare_descriptor(row.get("complexity"), "complexity" in row, details, kind == "idea", unknown=True),
                            "testing_outcome": compare_descriptor(row["testing"].get("outcome"), "outcome" in row["testing"], details)}
    result["field_changes"] = compare_field_changes(a, b, kind, details)
    if kind == "idea":
        result["associated_feature_facts"] = {"before": assoc_a, "after": assoc_b, "derived": True}
        left, right = (a or {}).get("decision"), (b or {}).get("decision")
        result["decision"] = {"classification": "absent" if left is None and right is None else
                              "added" if left is None else "removed" if right is None else
                              "unchanged" if json_identity(left) == json_identity(right) else "modified",
                              "before_lifecycle": (a or {}).get("lifecycle_status"),
                              "after_lifecycle": (b or {}).get("lifecycle_status")}
    return result


def compare_progress(before, after):
    result = {}
    for kind in ("idea", "feature"):
        a, b = before[kind+"s"], after[kind+"s"]
        result[kind] = {}
        for field in ("lifecycle_status", "implementation_status", "testing_status", "testing_outcome",
                      "importance", "complexity"):
            if kind == "feature" and field in ("importance", "complexity"):
                result[kind][field] = {"state": "inapplicable"}
                continue
            def value(row):
                if field == "testing_status":
                    return row["testing"]["status"]
                if field == "testing_outcome":
                    return row["testing"].get("outcome", "missing")
                return row[field]
            counts = []
            for rows in (a, b):
                dist = {}
                for row in rows.values():
                    key = value(row)
                    dist[key] = dist.get(key, 0) + 1
                counts.append(dist)
            transitions = {}
            for ident in a.keys() & b.keys():
                x, y = value(a[ident]), value(b[ident])
                if x != y:
                    transitions[x, y] = transitions.get((x, y), 0) + 1
            result[kind][field] = {"before": counts[0], "after": counts[1],
                                  "delta": {k: counts[1].get(k, 0)-counts[0].get(k, 0)
                                            for k in sorted(counts[0].keys() | counts[1].keys())},
                                  "transitions": [{"before": x, "after": y, "count": n}
                                                  for (x, y), n in sorted(transitions.items())]}
    combined = {}
    for field in result["idea"]:
        counts = [{}, {}]
        transitions = {}
        for kind in ("idea", "feature"):
            item = result[kind][field]
            if item.get("state") == "inapplicable":
                for i, snapshot in enumerate((before, after)):
                    counts[i]["inapplicable"] = len(snapshot["features"])
                continue
            for i, side in enumerate(("before", "after")):
                for key, count in item[side].items():
                    counts[i][key] = counts[i].get(key, 0) + count
            for transition in item["transitions"]:
                key = (transition["before"], transition["after"])
                transitions[key] = transitions.get(key, 0) + transition["count"]
        combined[field] = {"before": counts[0], "after": counts[1],
                           "delta": {k: counts[1].get(k, 0) - counts[0].get(k, 0)
                                     for k in sorted(counts[0].keys() | counts[1].keys())},
                           "transitions": [{"before": a, "after": b, "count": n}
                                           for (a, b), n in sorted(transitions.items())]}
    result["combined"] = combined
    return result


def compare_report(before, after, query, offset):
    schema = compare_schema_report(before, after, query["allow_schema_drift"])
    summary = {kind: {"before": 0, "after": 0, "classifications": dict.fromkeys(COMPARE_CLASSES, 0),
                      "dossiers": dict.fromkeys(("added", "removed", "modified", "unchanged", "absent"), 0),
                      "domains": dict.fromkeys(COMPARE_DOMAINS, 0), "affected": 0,
                      "derived_relationship_affected": 0, "dossier_affected": 0,
                      "canonical_edges": {"added": 0, "removed": 0, "before": 0, "after": 0}}
               for kind in ("idea", "feature", "combined")}
    matched = []
    for ident in sorted(before["rows"].keys() | after["rows"].keys()):
        row = compare_record(before, after, ident, materialize=False)
        for kind in (row["record_type"], "combined"):
            total = summary[kind]
            total["before"] += ident in before["rows"]
            total["after"] += ident in after["rows"]
            total["classifications"][row["classification"]] += 1
            total["dossiers"][row["dossier"]["classification"]] += 1
            total["affected"] += row["affected"]
            total["derived_relationship_affected"] += row["derived_relationship_affected"]
            total["dossier_affected"] += row["dossier"]["classification"] in ("added", "removed", "modified")
            for domain in row["domains"]:
                total["domains"][domain] += 1
            for group, relation in row["relationships"].items():
                if not relation["derived"]:
                    for key in ("added", "removed", "before", "after"):
                        total["canonical_edges"][key] += relation[key+"_count"]
        f = query["filters"]
        if query["id"] is not None and ident != query["id"]:
            continue
        if f["record_type"] and row["record_type"] not in f["record_type"]:
            continue
        if f["change"] and row["classification"] not in f["change"]:
            continue
        if f["domain"] and not set(row["domains"]) & set(f["domain"]):
            continue
        if not (row["affected"] or query["include_unchanged"] or query["id"] or "unchanged" in f["change"]):
            continue
        matched.append(ident)
    limit = query["limit"]
    page = matched[offset:offset+limit]
    end = offset + len(page)
    progress = compare_progress(before, after)
    def source(snapshot, side):
        return {"side": side, "basis": snapshot["basis"], "source_sha": snapshot["source_sha"],
                "counts": {"ideas": len(snapshot["ideas"]), "features": len(snapshot["features"])}}
    return {"schema_version": 1, "before": source(before, "before"), "after": source(after, "after"),
            "request": query, "request_digest": {"algorithm": COMPARE_REQUEST_ALGORITHM,
                "digest": compare_digest(COMPARE_REQUEST_ALGORITHM, query)},
            "schema_comparison": schema, "summary": summary, "progress": progress,
            "relationships": {"canonical_edges": summary["combined"]["canonical_edges"],
                              "derived_affected_records": summary["combined"]["derived_relationship_affected"]},
            "pagination": {"total_matches": len(matched), "returned": len(page), "offset": offset,
                           "limit": limit, "has_more": end < len(matched),
                           "next_offset": end if end < len(matched) else None},
            "results": [compare_record(before, after, ident, query["details"], query["context_excerpts"])
                        for ident in page],
            "diagnostics": ["Stable trusted inputs required; not atomic filesystem isolation.",
                            "Directory enumeration may be eager; pagination does not bound total memory.",
                            "Caller establishes corresponding project states; no semantic or historical inference.",
                            "Schema comparison is limited to supported standard-v1 semantics.",
                            "Output is not secret-scanned; retain only with authorization."],
            "authority": "Recorded differences only; no evidence authentication, source SHA verification, decision authorization, fulfillment or release claim."}


def compare_markdown(report):
    totals = report["summary"]["combined"]
    out = ["# Catalog revision comparison (derived)", "", "> " + report["authority"],
           "> Paths are side-qualified data, not links to authenticated revisions.", "",
           f"Before: {totals['before']}; after: {totals['after']}.",
           "Before basis: " + report["before"]["basis"]["digest"],
           "After basis: " + report["after"]["basis"]["digest"],
           "Request digest: " + report["request_digest"]["digest"], "",
           "| Classification | Global count |", "| --- | ---: |"]
    for key, n in totals["classifications"].items():
        out.append(f"| {key} | {n} |")
    out += ["", "## Schema and relationship summary", "",
            "| Schema | Classification | Validation structure changed | Annotations changed |",
            "| --- | --- | --- | --- |"]
    for kind, schema in report["schema_comparison"].items():
        out.append(f"| {kind} | {schema['classification']} | {schema['validation_structure_changed']} | {schema['annotations_changed']} |")
    edges = report["relationships"]["canonical_edges"]
    out += ["", f"Stored edges: {edges['before']} before, {edges['after']} after; "
            f"{edges['added']} added, {edges['removed']} removed.", "",
            "## Recorded status changes", "",
            "| Field | Before | After | Count |", "| --- | --- | --- | ---: |"]
    for field, item in report["progress"]["combined"].items():
        for transition in item["transitions"]:
            out.append(f"| {field} | {search_plain(transition['before'])} | "
                       f"{search_plain(transition['after'])} | {transition['count']} |")
    out += ["", "## Selected records", "",
            "| ID | Classification | Before title | After title | Domains |", "| --- | --- | --- | --- | --- |"]
    for row in report["results"]:
        out.append(f"| {row['id']} | {row['classification']} | " +
                   search_plain(row["before"].get("title", "(absent)")) + " | " +
                   search_plain(row["after"].get("title", "(absent)")) + " | " +
                   search_plain(", ".join(row["domains"])) + " |")
    for row in report["results"]:
        out += ["", "### " + row["id"], ""]
        for side in ("before", "after"):
            out.append(f"- {side}: " + search_plain(row[side].get("path", "(absent)")))
        for field in row["field_changes"]:
            out.append("- " + search_plain(field["path"]) + ": " +
                       search_plain(field["before"]["state"]) + " → " + search_plain(field["after"]["state"]))
            if report["request"]["details"]:
                for side in ("before", "after"):
                    value = field[side]
                    if "preview" in value:
                        out.append("  - " + side + " preview: " + search_plain(value["preview"]) +
                                   (" (truncated)" if value["truncated"] else ""))
            if "collection" in field:
                item = field["collection"]
                out.append(f"  - Occurrences: {item['added_count']} added, {item['removed_count']} removed; {item['sequence']}.")
        for group, relation in row["relationships"].items():
            if relation["added_count"] or relation["removed_count"]:
                out.append(f"- {group} ({'derived' if relation['derived'] else 'stored'}): "
                           f"{relation['added_count']} added, {relation['removed_count']} removed.")
        out.append("- Dossier: " + row["dossier"]["classification"])
        out.extend(dossier_excerpt_lines(row))
    out += ["", "Complete structured report (inert data):", ""]
    out += ["    " + line for line in json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True).splitlines()]
    return "\n".join(out) + "\n"


def compare(args, parser):
    try:
        query, offset = compare_request(args)
    except (ValueError, UnicodeError) as exc:
        parser.error(ascii(str(exc)))
    try:
        before = compare_load(args.before_root.absolute(), "before", query["before_sha"])
        after = compare_load(args.after_root.absolute(), "after", query["after_sha"])
        for expected, actual, label in ((args.expect_before_basis, before["basis"]["digest"], "before basis"),
                                        (args.expect_after_basis, after["basis"]["digest"], "after basis"),
                                        (args.expect_comparison, compare_digest(COMPARE_REQUEST_ALGORITHM, query), "comparison request")):
            if expected is not None and expected != actual:
                raise ValueError(label + " changed; restart comparison")
        report = compare_report(before, after, query, offset)
        text = (json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
                if args.format == "json" else compare_markdown(report))
        encoded = text.encode("utf-8")
        if len(encoded) > COMPARE_MAX_OUTPUT:
            raise ValueError("comparison report exceeds 4 MiB; use a smaller page or narrower disclosure")
    except (ValueError, OSError, UnicodeError, RecursionError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        print("FAIL:", ascii(str(exc))[:4096], file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(text)
    return 0



# Optional historical observation intelligence (v1).
HISTORY_SEQUENCE = "provenistem-history-sequence-sha256-v1"
HISTORY_REQUEST = "provenistem-history-request-sha256-v1"
HISTORY_MAX_RECORDS = 100000
HISTORY_MAX_BYTES = 256 * 1024 * 1024
HISTORY_MAX_EDGES = 1000000
HISTORY_MAX_RECURRENCE = 250000
HISTORY_MAX_OUTPUT = 4 * 1024 * 1024
HISTORY_DIMENSIONS = ("existence", "description", "decision", "lifecycle", "implementation",
                      "testing", "rationale", "evidence", "contradiction_reference", "context",
                      "relationships", "associated_features", "recurrence", "representation",
                      "gap", "timestamp_difference")


def history_parser():
    parser = argparse.ArgumentParser(description="Read-only historical idea observations",
                                     allow_abbrev=False)
    parser.add_argument("--snapshot", action="append", required=True)
    parser.add_argument("--id")
    parser.add_argument("--from-observation", type=int)
    parser.add_argument("--to-observation", type=int)
    parser.add_argument("--change", action="append", choices=COMPARE_CLASSES)
    parser.add_argument("--domain", action="append", choices=COMPARE_DOMAINS)
    parser.add_argument("--history-dimension", action="append", choices=HISTORY_DIMENSIONS)
    for name in ("include-initial", "include-unchanged", "allow-schema-drift", "details",
                 "context-excerpts"):
        parser.add_argument("--" + name, action="store_true")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--expect-sequence")
    parser.add_argument("--expect-history")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    return parser


def history_request(args):
    if not 2 <= len(args.snapshot) <= 32:
        raise ValueError("history requires 2–32 observations")
    descriptors = []
    allowed = {"root", "label", "source_sha", "source_time", "source_ref", "gap_before"}
    for ordinal, raw in enumerate(args.snapshot, 1):
        if len(raw.encode("utf-8")) > 8192:
            raise ValueError("snapshot descriptor exceeds 8 KiB")
        value = parse_json(raw)
        if not isinstance(value, dict) or not value.keys() <= allowed or "root" not in value:
            raise ValueError("invalid snapshot descriptor fields")
        if not valid_unicode(value):
            raise ValueError("invalid snapshot descriptor Unicode")
        item = {"ordinal": ordinal, "label": None, "source_sha": None,
                "source_time": None, "source_ref": None, "gap_before": False}
        for key in ("root", "label", "source_sha", "source_time", "source_ref"):
            if key not in value:
                continue
            v = value[key]
            if not isinstance(v, str) or not v.strip() or any(ord(c) < 32 or ord(c) == 127 for c in v):
                raise ValueError("invalid snapshot " + key)
            if len(v.encode("utf-8")) > {"root": 8192, "label": 256, "source_sha": 40,
                                         "source_time": 20, "source_ref": 1024}[key]:
                raise ValueError("oversized snapshot " + key)
            item[key] = v
        if item["source_sha"] is not None and not re.fullmatch("[0-9a-f]{40}", item["source_sha"]):
            raise ValueError("invalid claimed source SHA")
        if item["source_time"] is not None and not priority_review_timestamp(item["source_time"]):
            raise ValueError("invalid claimed source timestamp")
        if "gap_before" in value:
            if type(value["gap_before"]) is not bool or (ordinal == 1 and value["gap_before"]):
                raise ValueError("invalid gap_before")
            item["gap_before"] = value["gap_before"]
        descriptors.append(item)
    if args.id is not None and not re.fullmatch(r"IDEA-[0-9]{6}", args.id):
        raise ValueError("history requires an exact idea ID")
    start = 1 if args.from_observation is None else args.from_observation
    end = len(descriptors) if args.to_observation is None else args.to_observation
    if not 1 <= start <= end <= len(descriptors):
        raise ValueError("invalid observation range")
    if not 1 <= args.limit <= 500 or args.offset < 0:
        raise ValueError("invalid page size or offset")
    if args.context_excerpts and not args.details:
        raise ValueError("--context-excerpts requires --details")
    if args.offset and (args.expect_sequence is None or args.expect_history is None):
        raise ValueError("continuation requires both expected digests")
    for digest in (args.expect_sequence, args.expect_history):
        if digest is not None and not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("invalid expected digest")
    if sum(len(v or []) for v in (args.change, args.domain, args.history_dimension)) > 64:
        raise ValueError("too many filter clauses")
    query = {"id": args.id, "from_observation": start, "to_observation": end,
             "change": sorted(set(args.change or [])), "domain": sorted(set(args.domain or [])),
             "history_dimension": sorted(set(args.history_dimension or [])), "limit": args.limit,
             "include_initial": args.include_initial, "include_unchanged": args.include_unchanged,
             "allow_schema_drift": args.allow_schema_drift, "details": args.details,
             "context_excerpts": args.context_excerpts}
    if len(json.dumps([descriptors, query], ensure_ascii=True, separators=(",", ":")).encode("utf-8")) > 128 * 1024:
        raise ValueError("normalized history request exceeds 128 KiB")
    return descriptors, query


def history_count_inputs(snapshot, totals):
    totals["records"] += len(snapshot["rows"])
    totals["edges"] += sum(len(r["related_ideas"]) for r in snapshot["ideas"].values())
    totals["edges"] += sum(len(r["idea_ids"]) for r in snapshot["features"].values())
    if totals["records"] > HISTORY_MAX_RECORDS or totals["edges"] > HISTORY_MAX_EDGES:
        raise ValueError("aggregate historical records or relationships exceed limit")
    for path, digest in snapshot["files"].items():
        raw = priority_bytes(snapshot["root"], snapshot["root"] / path,
                             MAX_DOSSIER_BYTES if path.startswith("context/") else MAX_RECORD_BYTES)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("historical file changed during input accounting")
        totals["bytes"] += len(raw)
        if totals["bytes"] > HISTORY_MAX_BYTES:
            raise ValueError("aggregate normalized historical input exceeds limit")


def history_projections(snapshot, ident):
    row = snapshot["ideas"][ident]
    path = f"ideas/records/{ident}.json"
    values = {"semantic_record": compare_value_digest(compare_semantic(row, "idea")),
              "record_representation": snapshot["files"][path],
              "title": compare_value_digest(row["title"]),
              "summary": compare_value_digest(row["summary"]),
              "origin_source": compare_value_digest(row["origin"]["source"]),
              "evidence": compare_value_digest(row["evidence"])}
    if "decision" in row:
        values["decision"] = compare_value_digest(row["decision"])
        values["decision_reason"] = compare_value_digest(row["decision"]["reason"])
    dossier = snapshot["dossiers"].get(ident)
    if dossier is not None:
        values["dossier_full"] = dossier["digest"]
        values["dossier_body"] = dossier["body_digest"]
    return values


def history_recurrence(snapshot, ident, ordinal, seen, last):
    result = []
    for projection, digest in sorted(history_projections(snapshot, ident).items()):
        key = (ident, projection, digest)
        track = (ident, projection)
        prior, absent = last.get(track, (0, 0))
        if prior and prior < ordinal - 1:
            absent = ordinal - 1
        old = seen.get(key)
        if old is None:
            if len(seen) >= HISTORY_MAX_RECURRENCE:
                raise ValueError("historical recurrence entry limit exceeded")
            seen[key] = [ordinal, ordinal, 1]
        else:
            first, recent, count = old
            if recent < ordinal - 1:
                path = (f"context/ideas/{ident}.md" if projection.startswith("dossier_")
                        else f"ideas/records/{ident}.json")
                result.append({"projection": projection, "digest": digest, "path": path,
                               "observation": ordinal, "first_matching_observation": first,
                               "last_matching_observation": recent, "earlier_matches": count,
                               "separated_by_absence": absent > recent})
            old[1] = ordinal
            old[2] += 1
        last[track] = (ordinal, absent)
    return result


def history_status(row):
    if row is None:
        return None
    return {"lifecycle_status": row["lifecycle_status"],
            "implementation_status": row["implementation_status"],
            "testing_status": row["testing"]["status"],
            "testing_outcome": row["testing"].get("outcome")}


def history_associated(before, after, ident, details):
    left = set(before["groups"].get(ident, {}).get("associated_features", []))
    right = set(after["groups"].get(ident, {}).get("associated_features", []))
    count, changes = 0, []
    for feature in sorted(left & right):
        a = history_status(before["features"][feature])
        b = history_status(after["features"][feature])
        if a != b:
            count += 1
            if details and len(changes) < 20:
                path = f"features/records/{feature}.json"
                changes.append({"id": feature, "before": a, "after": b, "path": path,
                                "before_digest": before["files"][path],
                                "after_digest": after["files"][path]})
    return {"changed_count": count, "changes": changes, "truncated": details and count > len(changes),
            "details_included": details, "derived": True,
            "membership_changed": left != right}


def history_state(snapshot, ident, ordinal, details):
    row = snapshot["ideas"].get(ident)
    if row is None:
        return {"observation": ordinal, "present": False, "state": "record_absent"}
    path = f"ideas/records/{ident}.json"
    decision = row.get("decision")
    dossier = snapshot["dossiers"].get(ident)
    return {"observation": ordinal, "present": True, "path": path,
            "digest": snapshot["files"][path], "title": row["title"][:200],
            "title_truncated": len(row["title"]) > 200,
            "summary": row["summary"][:240], "summary_truncated": len(row["summary"]) > 240,
            "status": history_status(row), "origin_created_by": row["origin"]["created_by"],
            "origin_source": compare_descriptor(row["origin"]["source"], True, details),
            "decision": {"state": "missing"} if decision is None else {
                "state": "known", "decided_by": decision["decided_by"],
                "decided_at": decision["decided_at"],
                "reason": compare_descriptor(decision["reason"], True, details)},
            "dossier": None if dossier is None else dict(dossier, observation=ordinal),
            "evidence_count": len(row["evidence"]),
            "contradiction_reference_count": sum(e["relation"] == "contradicts" for e in row["evidence"])}


def history_qualify(value, before, after):
    """Qualify inherited side-relative references without mutating old reports."""
    if isinstance(value, dict):
        if value.get("side") in ("before", "after"):
            value["observation"] = before if value["side"] == "before" else after
        for child in value.values():
            history_qualify(child, before, after)
    elif isinstance(value, list):
        for child in value:
            history_qualify(child, before, after)


def history_dimensions(before, after, ident, comparison, recurrence, gap):
    a, b = before["ideas"].get(ident), after["ideas"].get(ident)
    domains = set(comparison["domains"])
    dims = domains & set(HISTORY_DIMENSIONS)
    x, y = a or {}, b or {}
    # Keep description broader than the rationale-bearing fields only where the
    # existing comparison domain records that fact.
    rationale_a = [x.get(k) for k in ("title", "summary", "benefits", "risks")] + [
        x.get("origin", {}).get("source"), x.get("decision", {}).get("reason")]
    rationale_b = [y.get(k) for k in ("title", "summary", "benefits", "risks")] + [
        y.get("origin", {}).get("source"), y.get("decision", {}).get("reason")]
    if json_identity(rationale_a) != json_identity(rationale_b) or comparison["dossier"]["body_changed"]:
        dims.add("rationale")
    ca = [e for e in x.get("evidence", []) if e["relation"] == "contradicts"]
    cb = [e for e in y.get("evidence", []) if e["relation"] == "contradicts"]
    contradictions = compare_occurrences(ca, cb)
    if contradictions["sequence"] != "unchanged":
        dims.add("contradiction_reference")
    da, db = x.get("decision"), y.get("decision")
    if da is not None and db is not None and da["decided_at"] == db["decided_at"] and json_identity(da) != json_identity(db):
        dims.add("timestamp_difference")
    associated = history_associated(before, after, ident, False)
    if associated["membership_changed"] or associated["changed_count"]:
        dims.update(("associated_features", "relationships"))
    if recurrence:
        dims.add("recurrence")
    if gap:
        dims.add("gap")
    return sorted(dims), associated, ca, cb


def history_match(query, ordinal, ident, classification, domains, dimensions, affected):
    if not query["from_observation"] <= ordinal <= query["to_observation"]:
        return False
    if query["id"] is not None and query["id"] != ident:
        return False
    filtered = any(query[k] for k in ("change", "domain", "history_dimension"))
    if classification is None:
        return query["include_initial"] and not filtered
    return ((not query["change"] or classification in query["change"]) and
            (not query["domain"] or bool(set(query["domain"]) & set(domains))) and
            (not query["history_dimension"] or bool(set(query["history_dimension"]) & set(dimensions))) and
            (filtered or affected or query["include_unchanged"] or query["id"] is not None))


def history_report(descriptors, query, offset, expect_sequence=None, expect_history=None):
    sequence, pairs, results = [], [], []
    seen, last, known, claims = {}, {}, set(), {}
    presence = []
    totals = {"records": 0, "edges": 0, "bytes": 0}
    summary = {"observations": len(descriptors), "pairs": len(descriptors) - 1,
               "unique_ideas": 0, "declared_gaps": 0, "initial_presence": 0,
               "classifications": dict.fromkeys(COMPARE_CLASSES, 0),
               "dimensions": dict.fromkeys(HISTORY_DIMENSIONS, 0),
               "affected_transitions": 0, "appearances": 0, "disappearances": 0,
               "reappearances": 0, "recurrence_groups": 0, "recurring_projections": 0}
    matched, retained_bytes = 0, 0
    previous = None
    request_digest = {"algorithm": HISTORY_REQUEST, "digest": compare_digest(HISTORY_REQUEST, query)}
    if expect_history is not None and expect_history != request_digest["digest"]:
        raise ValueError("history request changed; restart history")
    def add(row):
        nonlocal retained_bytes
        retained_bytes += len(json.dumps(row, ensure_ascii=True, sort_keys=True).encode("utf-8"))
        if retained_bytes > HISTORY_MAX_OUTPUT:
            raise ValueError("history report exceeds 4 MiB; use a smaller page")
        results.append(row)
    for descriptor in descriptors:
        ordinal = descriptor["ordinal"]
        current = compare_load(Path(descriptor["root"]).absolute(), f"observation {ordinal}",
                               descriptor["source_sha"])
        history_count_inputs(current, totals)
        basis = current["basis"]
        claim = descriptor["source_sha"]
        if claim is not None:
            if claim in claims and claims[claim] != basis["digest"]:
                raise ValueError("inconsistent claimed source SHA and catalog basis")
            claims[claim] = basis["digest"]
        sequence.append({k: v for k, v in descriptor.items() if k != "root"} |
                        {"basis": basis, "idea_count": len(current["ideas"]),
                         "feature_count": len(current["features"])})
        if query["id"] is not None:
            presence.append(query["id"] in current["ideas"])
        gap = descriptor["gap_before"]
        if previous is None:
            summary["initial_presence"] = len(current["ideas"])
            for ident in sorted(current["ideas"]):
                history_recurrence(current, ident, ordinal, seen, last)
                if history_match(query, ordinal, ident, None, [], [], False):
                    if offset <= matched < offset + query["limit"]:
                        add({"id": ident, "row_type": "initial", "observation": ordinal,
                             "classification": None, "presence": "initial_presence",
                             "domains": [], "dimensions": [],
                             "after": history_state(current, ident, ordinal, query["details"])})
                    matched += 1
        else:
            schemas = compare_schema_report(previous, current, query["allow_schema_drift"])
            history_qualify(schemas, ordinal - 1, ordinal)
            pair = {"before": ordinal - 1, "after": ordinal,
                    "coverage": "declared_gap" if gap else "continuity_unestablished",
                    "schema_comparison": schemas, "before_ideas": len(previous["ideas"]),
                    "after_ideas": len(current["ideas"]), "classifications": dict.fromkeys(COMPARE_CLASSES, 0),
                    "affected_transitions": 0}
            summary["declared_gaps"] += int(gap)
            for ident in sorted(previous["ideas"].keys() | current["ideas"].keys()):
                a, b = ident in previous["ideas"], ident in current["ideas"]
                recurrence = history_recurrence(current, ident, ordinal, seen, last) if b else []
                state = ("continued_presence" if a and b else "disappearance" if a else
                         "reappearance" if ident in known else "appearance")
                if state in ("appearance", "reappearance"):
                    summary["appearances"] += 1
                if state == "reappearance":
                    summary["reappearances"] += 1
                if state == "disappearance":
                    summary["disappearances"] += 1
                comparison = compare_record(previous, current, ident, materialize=False)
                dims, assoc, ca, cb = history_dimensions(previous, current, ident, comparison, recurrence, gap)
                domains = set(comparison["domains"])
                if assoc["changed_count"]:
                    domains.add("relationships")
                domains = sorted(domains)
                affected = comparison["affected"] or bool(recurrence) or bool(assoc["changed_count"])
                classification = comparison["classification"]
                summary["classifications"][classification] += 1
                pair["classifications"][classification] += 1
                summary["affected_transitions"] += int(affected)
                pair["affected_transitions"] += int(affected)
                for dim in dims:
                    summary["dimensions"][dim] += 1
                summary["recurrence_groups"] += int(bool(recurrence))
                summary["recurring_projections"] += len(recurrence)
                if history_match(query, ordinal, ident, classification, domains, dims, affected):
                    if offset <= matched < offset + query["limit"]:
                        row = compare_record(previous, current, ident, query["details"], query["context_excerpts"])
                        history_qualify(row, ordinal - 1, ordinal)
                        row.update({"row_type": "transition", "observation": ordinal,
                                    "before_observation": ordinal - 1, "presence": state,
                                    "dimensions": dims, "domains": domains, "affected": affected,
                                    "recurrence": recurrence, "coverage": pair["coverage"],
                                    "before_state": history_state(previous, ident, ordinal - 1, query["details"]),
                                    "after_state": history_state(current, ident, ordinal, query["details"]),
                                    "associated_status_changes": history_associated(previous, current, ident, query["details"]),
                                    "contradiction_references": compare_occurrences(ca, cb, query["details"]),
                                    "evidence_occurrences": compare_occurrences(
                                        previous["ideas"].get(ident, {}).get("evidence", []),
                                        current["ideas"].get(ident, {}).get("evidence", []), query["details"])})
                        if assoc["changed_count"]:
                            row["derived_relationship_affected"] = True
                        add(row)
                    matched += 1
            pairs.append(pair)
        known.update(current["ideas"])
        previous = current
    summary["unique_ideas"] = len(known)
    summary["input_usage"] = totals
    # Bind only normalized descriptors and bases, never absolute local roots.
    binding = [{k: v for k, v in item.items() if k not in ("idea_count", "feature_count")}
               for item in sequence]
    sequence_digest = {"algorithm": HISTORY_SEQUENCE, "digest": compare_digest(HISTORY_SEQUENCE, binding)}
    if expect_sequence is not None and expect_sequence != sequence_digest["digest"]:
        raise ValueError("history sequence changed; restart history")
    selection = None
    if query["id"] is not None:
        selection = {"id": query["id"], "found": query["id"] in known,
                     "presence": [{"observation": i, "present": v,
                                   "state": ("initial_presence" if v else "record_absent") if i == 1 else
                                   ("continued_presence" if presence[i-2] and v else
                                    "disappearance" if presence[i-2] else
                                    "reappearance" if v and any(presence[:i-1]) else
                                    "appearance" if v else "continued_absence")}
                                  for i, v in enumerate(presence, 1)]}
    more = offset + len(results) < matched
    return {"schema_version": 1, "sequence": sequence, "sequence_digest": sequence_digest,
            "adjacent_pairs": pairs, "request": query, "request_digest": request_digest,
            "summary": summary, "selection": selection,
            "pagination": {"total": matched, "returned": len(results), "offset": offset,
                           "limit": query["limit"], "has_more": more,
                           "next_offset": offset + len(results) if more else None},
            "results": results,
            "diagnostics": ["Supplied order only; intervening history is not established.",
                            "Same-project lineage and claimed source metadata are not authenticated.",
                            "Stable trusted inputs assumed; digests are not atomic isolation.",
                            "Recurrence uses SHA-256 collision resistance; no inferred intent.",
                            "Bounded logical resources, not a strict peak memory or confidentiality guarantee."],
            "authority": "Recorded observations only; no independent evidence, actor, decision or approval authentication."}


def history_markdown(report):
    summary = report["summary"]
    out = ["# Historical idea observations (derived)", "", "> " + report["authority"], "",
           f"Observations: {summary['observations']}; unique ideas: {summary['unique_ideas']}; "
           f"affected transitions: {summary['affected_transitions']}; declared gaps: {summary['declared_gaps']}.",
           "Sequence digest: " + report["sequence_digest"]["digest"],
           "Request digest: " + report["request_digest"]["digest"], "",
           "## Observations", "", "| Ordinal | Label | Catalog basis |", "| ---: | --- | --- |"]
    for item in report["sequence"]:
        out.append(f"| {item['ordinal']} | {search_plain(item['label'] or '(unlabelled)')} | {item['basis']['digest']} |")
    out += ["", "## Selected history", "", "| Observation | Idea | Presence | Classification | Dimensions |",
            "| ---: | --- | --- | --- | --- |"]
    for row in report["results"]:
        out.append(f"| {row['observation']} | {row['id']} | {row['presence']} | "
                   f"{row['classification'] or 'baseline'} | {search_plain(', '.join(row['dimensions']))} |")
    for row in report["results"]:
        out += ["", f"### Observation {row['observation']}: {row['id']}"]
        state = row.get("after_state", row.get("after", {}))
        out.append("- Title: " + search_plain(state.get("title", "(absent)")))
        for field in row.get("field_changes", []):
            out.append("- " + search_plain(field["path"]) + ": " +
                       field["before"]["state"] + " → " + field["after"]["state"])
            for side in ("before", "after"):
                val = field[side]
                if "preview" in val:
                    out.append("  - " + side + ": " + search_plain(val["preview"]) +
                               (" (truncated)" if val["truncated"] else ""))
        out.extend(dossier_excerpt_lines(row))
        for rec in row.get("recurrence", []):
            out.append(f"- Recurring {rec['projection']}: previously observed at {rec['last_matching_observation']}; not inferred restoration.")
    out += ["", "Complete structured report (inert data):", ""]
    out += ["    " + line for line in json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True).splitlines()]
    return "\n".join(out) + "\n"


def history(argv):
    parser = history_parser()
    args = parser.parse_args(argv)
    try:
        descriptors, query = history_request(args)
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError) as exc:
        parser.error(ascii(str(exc))[:4096])
    try:
        report = history_report(descriptors, query, args.offset, args.expect_sequence, args.expect_history)
        text = (json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
                if args.format == "json" else history_markdown(report))
        encoded = text.encode("utf-8")
        if len(encoded) > HISTORY_MAX_OUTPUT:
            raise ValueError("history report exceeds 4 MiB; use a smaller page or narrower disclosure")
    except (ValueError, OSError, UnicodeError, RecursionError, TypeError, KeyError,
            AttributeError, OverflowError, StopIteration) as exc:
        print("FAIL:", ascii(str(exc))[:4096], file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(text)
    return 0



# Feature traceability v1: deterministic, read-only derived matrix.
TRACEABILITY_REQUEST_ALGORITHM = "provenistem-traceability-request-sha256-v1"
TRACEABILITY_MAX_QUERY = 128 * 1024
TRACEABILITY_MAX_OUTPUT = 4 * 1024 * 1024
TRACEABILITY_GAPS = (
    "no_originating_idea", "implementation_not_planned", "implementation_incomplete",
    "no_recorded_evidence", "no_implementation_evidence", "testing_incomplete",
    "testing_nonpass",
)
TRACEABILITY_FILTERS = {
    "lifecycle_status": {"proposed", "planned", "in_progress", "implemented",
                         "verified", "deprecated", "retired"},
    "implementation_status": {"not_planned", "planned", "in_progress", "implemented", "removed"},
    "testing_status": {"untested", "planned", "in_progress", "tested"},
    "testing_outcome": {"pass", "fail", "mixed", "inconclusive"},
    "originating_idea": None,
    "evidence_kind": {"implementation", "test", "audit", "other"},
    "has_originating_idea": {"true", "false"},
    "has_evidence": {"true", "false"},
}


def traceability_digest(query):
    body = json.dumps(query, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256((TRACEABILITY_REQUEST_ALGORITHM + "\0" + body).encode("utf-8")).hexdigest()


def traceability_parser():
    parser = argparse.ArgumentParser(description="Read-only feature traceability matrix",
                                     allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=None,
                        help="Existing catalog root; no files are written")
    parser.add_argument("--id", help="Exact feature ID or originating idea ID")
    parser.add_argument("--filter", action="append",
                        help="Finite field=value filter; repeat for OR within a field and AND across fields")
    parser.add_argument("--gap", action="append", choices=TRACEABILITY_GAPS,
                        help="Select features with an approved record-level observation")
    parser.add_argument("--details", action="store_true",
                        help="Include complete ordered acceptance criteria, evidence and testing references")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--expect-basis")
    parser.add_argument("--expect-query")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    return parser


def traceability_request(args):
    if args.id is not None:
        search_identifier(args.id)
    clauses = args.filter or []
    gaps = args.gap or []
    if len(clauses) + len(gaps) > 64:
        raise ValueError("at most 64 supplied filter and gap clauses")
    filters = {}
    for clause in clauses:
        field, sep, value = clause.partition("=")
        if not sep or field not in TRACEABILITY_FILTERS:
            raise ValueError("unsupported traceability filter; use field=value")
        search_text(value)
        allowed = TRACEABILITY_FILTERS[field]
        if allowed is not None and value not in allowed:
            raise ValueError("invalid filter value for " + field)
        if field == "originating_idea":
            search_identifier(value, "IDEA")
        filters.setdefault(field, set()).add(value)
    if not 1 <= args.limit <= 500 or args.offset < 0:
        raise ValueError("limit must be 1–500 and offset nonnegative")
    if args.offset and (args.expect_basis is None or args.expect_query is None):
        raise ValueError("nonzero offset requires both expected digests")
    for value in (args.expect_basis, args.expect_query):
        if value is not None and not re.fullmatch(r"[a-f0-9]{64}", value):
            raise ValueError("expected digest must be 64 lowercase hexadecimal characters")
    query = {
        "id": args.id,
        "filters": {key: sorted(values) for key, values in sorted(filters.items())},
        "gaps": sorted(set(gaps)),
        "details": bool(args.details),
        "limit": args.limit,
    }
    encoded = json.dumps(query, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    if len(encoded) > TRACEABILITY_MAX_QUERY:
        raise ValueError("normalized traceability request exceeds 128 KiB")
    return query, args.offset


def traceability_observations(row):
    observations = []
    if not row["idea_ids"]:
        observations.append("no_originating_idea")
    implementation = row["implementation_status"]
    if implementation == "not_planned":
        observations.append("implementation_not_planned")
    if implementation in ("planned", "in_progress"):
        observations.append("implementation_incomplete")
    evidence = row["evidence"]
    if not evidence:
        observations.append("no_recorded_evidence")
    if implementation == "implemented" and not any(
            item["kind"] == "implementation" for item in evidence):
        observations.append("no_implementation_evidence")
    testing = row["testing"]
    if testing["status"] in ("untested", "planned", "in_progress"):
        observations.append("testing_incomplete")
    if testing["status"] == "tested" and testing.get("outcome") in (
            "fail", "mixed", "inconclusive"):
        observations.append("testing_nonpass")
    return observations


def traceability_filter_matches(row, filters):
    testing = row["testing"]
    values = {
        "lifecycle_status": row["lifecycle_status"],
        "implementation_status": row["implementation_status"],
        "testing_status": testing["status"],
        "testing_outcome": testing.get("outcome"),
        "originating_idea": row["idea_ids"],
        "evidence_kind": [item["kind"] for item in row["evidence"]],
        "has_originating_idea": "true" if row["idea_ids"] else "false",
        "has_evidence": "true" if row["evidence"] else "false",
    }
    return search_filter_matches(values, filters) is not None


def traceability_feature(row, ideas, observations, details):
    testing = row["testing"]
    refs = testing.get("refs")
    reference_summary = {
        "state": "present" if refs else "absent",
        "count": len(refs or []),
    }
    if details:
        reference_summary["items"] = list(refs or [])
    originating = []
    for ident in row["idea_ids"]:
        idea = ideas[ident]
        idea_testing = idea["testing"]
        originating.append({
            "id": ident,
            "title": idea["title"],
            "path": f"ideas/records/{ident}.json",
            "recorded_status": {
                "lifecycle": idea["lifecycle_status"],
                "implementation": idea["implementation_status"],
                "testing": {
                    "status": idea_testing["status"],
                    "outcome": search_state(idea_testing.get("outcome")),
                },
            },
        })
    criteria = {"count": len(row["acceptance_criteria"])}
    if details:
        criteria["items"] = list(row["acceptance_criteria"])
    kinds = ("implementation", "test", "audit", "other")
    evidence_summary = {
        "total": len(row["evidence"]),
        "by_kind": {kind: sum(1 for item in row["evidence"] if item["kind"] == kind)
                    for kind in kinds},
    }
    if details:
        evidence_summary["items"] = [dict(item) for item in row["evidence"]]
    return {
        "id": row["id"],
        "title": row["title"],
        "kind": row["kind"],
        "path": f"features/records/{row['id']}.json",
        "originating_ideas": originating,
        "recorded_status": {
            "lifecycle": row["lifecycle_status"],
            "implementation": row["implementation_status"],
            "testing": {
                "status": testing["status"],
                "outcome": search_state(testing.get("outcome")),
                "references": reference_summary,
            },
        },
        "acceptance_criteria": criteria,
        "evidence_summary": evidence_summary,
        "observations": list(observations),
        "release_membership": row["release_membership"],
    }


def traceability_report(snapshot, query, offset):
    ideas = snapshot["ideas"]
    features = snapshot["features"]
    groups = snapshot["groups"]
    if query["id"] is not None and query["id"] not in ideas and query["id"] not in features:
        raise ValueError("unknown canonical record ID: " + query["id"])
    for ident in query["filters"].get("originating_idea", []):
        if ident not in ideas:
            raise ValueError("unknown originating idea filter target: " + ident)
    if query["id"] is not None and query["id"] in features:
        candidates = [query["id"]]
    elif query["id"] is not None:
        candidates = sorted(groups[query["id"]]["associated_features"])
    else:
        candidates = sorted(features)
    matched = []
    observation_counts = {name: 0 for name in TRACEABILITY_GAPS}
    for ident in candidates:
        row = features[ident]
        observations = traceability_observations(row)
        if query["gaps"] and not set(observations).intersection(query["gaps"]):
            continue
        if not traceability_filter_matches(row, query["filters"]):
            continue
        matched.append((ident, row, observations))
        for observation in observations:
            observation_counts[observation] += 1
    total = len(matched)
    page = matched[offset:offset + query["limit"]]
    return {
        "report_schema_version": 1,
        "scope": {
            "relationships": "direct_declared_only",
            "evidence": "recorded_references_not_authenticated",
            "acceptance_criteria": "recorded_not_fulfillment",
            "release_membership": "NOT_ASSERTED",
            "persistence": "read_only_no_files_written",
            "authority": "Derived traceability of validated standard-v1 records; no evidence authentication, "
                         "criterion fulfillment, approval or release authority.",
        },
        "basis": snapshot["basis"],
        "query": query,
        "query_digest": {
            "algorithm": TRACEABILITY_REQUEST_ALGORITHM,
            "digest": traceability_digest(query),
        },
        "summary": {
            "catalog_counts": {"ideas": len(ideas), "features": len(features)},
            "total_features": len(features),
            "matching_features": total,
            "returned_features": len(page),
            "observation_counts": observation_counts,
        },
        "pagination": {
            "total_matches": total,
            "returned": len(page),
            "offset": offset,
            "limit": query["limit"],
            "has_more": offset + len(page) < total,
            "next_offset": offset + len(page) if offset + len(page) < total else None,
        },
        "features": [traceability_feature(row, ideas, observations, query["details"])
                     for _, row, observations in page],
    }


def traceability_markdown(report):
    page = report["pagination"]
    out = [
        "# Feature traceability matrix (derived)",
        "",
        "> " + report["scope"]["authority"],
        "> Feature and idea records remain authoritative; this report is not persisted.",
        "",
        f"Matching features: {page['total_matches']}; returned: {page['returned']}; "
        f"offset: {page['offset']}; limit: {page['limit']}.",
        "Catalog basis: " + report["basis"]["digest"],
        "Request digest: " + report["query_digest"]["digest"],
        "",
        "| Feature | Title | Originating ideas | Lifecycle | Implementation | Testing | Evidence | Observations |",
        "| --- | --- | --- | --- | --- | --- | ---: | --- |",
    ]
    if not report["features"]:
        out += ["", "No matching features." if page["total_matches"] == 0 else "No features on this page."]
    for row in report["features"]:
        ident = row["id"]
        ideas = ", ".join(f"{item['id']} — {item['title']}" for item in row["originating_ideas"])
        testing = row["recorded_status"]["testing"]
        outcome = testing["outcome"]
        outcome_text = outcome["value"] if outcome["state"] == "known" else "not recorded"
        test_text = testing["status"] + " / " + outcome_text
        observations = ", ".join(row["observations"]) if row["observations"] else "none recorded"
        out.append(
            f"| [{ident}]({row['path']}) | {search_plain(row['title'])} | "
            f"{search_plain(ideas) if ideas else 'none recorded'} | "
            f"{search_plain(row['recorded_status']['lifecycle'])} | "
            f"{search_plain(row['recorded_status']['implementation'])} | "
            f"{search_plain(test_text)} | {row['evidence_summary']['total']} | "
            f"{search_plain(observations)} |"
        )
    if report["query"]["details"]:
        for row in report["features"]:
            out += ["", "## " + row["id"], "", "Title: " + search_plain(row["title"]),
                    "Lifecycle: " + search_plain(row["recorded_status"]["lifecycle"]),
                    "Implementation: " + search_plain(row["recorded_status"]["implementation"]),
                    "Testing: " + search_plain(row["recorded_status"]["testing"]["status"]),
                    "Testing outcome: " + search_plain(
                        row["recorded_status"]["testing"]["outcome"]["value"]
                        if row["recorded_status"]["testing"]["outcome"]["state"] == "known"
                        else "not recorded"),
                    "Release membership: " + search_plain(row["release_membership"]),
                    "", "### Direct originating ideas", ""]
            if row["originating_ideas"]:
                for idea in row["originating_ideas"]:
                    out.append(f"- [{idea['id']}]({idea['path']}) — {search_plain(idea['title'])}; "
                               f"lifecycle {search_plain(idea['recorded_status']['lifecycle'])}; "
                               f"implementation {search_plain(idea['recorded_status']['implementation'])}; "
                               f"testing {search_plain(idea['recorded_status']['testing']['status'])}.")
            else:
                out.append("- None recorded.")
            out += ["", "### Acceptance criteria", ""]
            criteria = row["acceptance_criteria"].get("items", [])
            if criteria:
                out.extend("- " + search_plain(item) for item in criteria)
            else:
                out.append("- None recorded.")
            refs = row["recorded_status"]["testing"]["references"].get("items", [])
            out += ["", "### Testing references", ""]
            out.extend("- " + search_plain(item) for item in refs) if refs else out.append("- None recorded.")
            out += ["", "### Evidence occurrences", ""]
            evidence = row["evidence_summary"].get("items", [])
            if evidence:
                for ordinal, item in enumerate(evidence, 1):
                    out.append(
                        f"- Occurrence {ordinal}: kind {search_plain(item['kind'])}; "
                        f"claim {search_plain(item['claim'])}; source SHA {search_plain(item['source_sha'])}; "
                        f"source path {search_plain(item['source_path'])}; receipt {search_plain(item['receipt'])}."
                    )
            else:
                out.append("- No evidence occurrences recorded.")
            out += ["", "### Observations", ""]
            out.extend("- " + search_plain(item) for item in row["observations"])
            if not row["observations"]:
                out.append("- None.")
    out += ["", "Complete structured report (inert data):", ""]
    out += ["    " + line for line in json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True).splitlines()]
    return "\n".join(out) + "\n"


def traceability(argv):
    parser = traceability_parser()
    args = parser.parse_args(argv)
    if args.root is None:
        args.root = implicit_catalog_root(parser)
    try:
        query, offset = traceability_request(args)
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError) as exc:
        parser.error(ascii(str(exc))[:4096])
    try:
        snapshot = compare_load(args.root.absolute(), "traceability", None)
        digest = traceability_digest(query)
        if args.expect_basis is not None and args.expect_basis != snapshot["basis"]["digest"]:
            raise ValueError("catalog basis changed; restart traceability")
        if args.expect_query is not None and args.expect_query != digest:
            raise ValueError("query digest changed; restart traceability")
        report = traceability_report(snapshot, query, offset)
        result = (json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
                  if args.format == "json" else traceability_markdown(report))
        encoded = result.encode("utf-8")
        if len(encoded) > TRACEABILITY_MAX_OUTPUT:
            raise ValueError("traceability report exceeds 4 MiB; use a smaller page or narrower selection")
    except (ValueError, OSError, UnicodeError, RecursionError, TypeError, KeyError,
            AttributeError, OverflowError, StopIteration) as exc:
        print("FAIL:", ascii(str(exc))[:4096], file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return 0


# Human-readable record pages: Markdown-only, derived from one validated record.
RECORD_PAGE_MAX_OUTPUT = 4 * 1024 * 1024


def record_page_text(value):
    """Render record prose as data, not Markdown syntax or active destinations."""
    parts = []
    for ch in str(value):
        if ch == "\\":
            parts.append("&#92;&#92;")
        elif not ch.isprintable():
            codepoint = ord(ch)
            parts.append("&#92;u%04x" % codepoint if codepoint <= 0xffff
                         else "&#92;U%08x" % codepoint)
        elif ch.isascii() and not (ch.isalnum() or ch == " "):
            parts.append("&#%d;" % ord(ch))
        else:
            parts.append(ch)
    return "".join(parts)


def record_page_markdown(snapshot, ident):
    row = snapshot["rows"][ident]
    idea = ident.startswith("IDEA-")
    kind = "idea" if idea else "feature"
    section = kind + "s"
    path = f"{section}/records/{ident}.json"
    text = record_page_text
    lines = [
        f"# {ident} — {text(row['title'])}", "",
        "> Derived record page v1. Canonical JSON remains authoritative.",
        "> Recorded decisions, testing, criteria and evidence are not independent verification or authorization.",
        "> Links assume the conventional retained page location; no file is written.",
        "> Record-controlled punctuation is escaped; nonprinting characters are shown as visible escapes.",
        "", "## Identity and summary", "",
    ]

    def field(label, value):
        lines.append(f"- **{label}:** {text(value)}")

    def heading(label):
        lines.extend(["", "## " + label, ""])

    def collection(label, values):
        heading(label)
        if not values:
            lines.append("None recorded.")
        else:
            lines.extend(f"{i}. {text(value)}" for i, value in enumerate(values, 1))

    def relations(label, targets):
        heading(label)
        if not targets:
            lines.append("None recorded.")
        for target in targets:
            target_section = "ideas" if target.startswith("IDEA-") else "features"
            relative = "../records/" if section == target_section else f"../../{target_section}/records/"
            lines.append(f"- [{target}]({relative}{target}.json) — "
                         f"{text(snapshot['rows'][target]['title'])}")

    field("Schema version", row["schema_version"])
    field("Record ID", ident)
    field("Record type", kind)
    field("Kind", row["kind"])
    lines.extend(["", "Summary: " + text(row["summary"])])
    heading("Recorded status")
    field("Lifecycle", row["lifecycle_status"])
    field("Implementation", row["implementation_status"])
    if row["implementation_status"] == "not_applicable":
        lines.append("- Implementation is recorded as inapplicable.")
    if idea:
        heading("Origin and assessment")
        field("Created by", row["origin"]["created_by"])
        field("Source", row["origin"]["source"])
        field("Importance", row["importance"])
        field("Complexity", row["complexity"])
        collection("Categories", row["categories"])
        collection("Benefits", row["benefits"])
        collection("Risks", row["risks"])
        heading("Recorded decision")
        decision = row.get("decision")
        if decision is None:
            lines.append("Not recorded.")
        else:
            field("Decided by", decision["decided_by"])
            field("Decided at", decision["decided_at"])
            field("Reason", decision["reason"])
        groups = snapshot["groups"][ident]
        relations("Directly referenced ideas", groups["referenced_ideas"])
        relations("Directly referencing ideas", sorted(groups["referencing_ideas"]))
        relations("Directly associated features", sorted(groups["associated_features"]))
    else:
        relations("Direct originating ideas", row["idea_ids"])
        collection("Recorded acceptance criteria (not fulfillment)", row["acceptance_criteria"])
    heading("Recorded testing")
    testing = row["testing"]
    field("Status", testing["status"])
    outcome = search_state(testing.get("outcome"))
    field("Outcome", outcome["value"] if outcome["state"] != "missing" else "Not recorded")
    collection("Testing references", testing.get("refs", []))
    heading("Recorded evidence occurrences")
    if not row["evidence"]:
        lines.append("None recorded.")
    evidence_fields = (("relation", "Relation"), ("claim", "Claim"), ("repository", "Repository"),
                       ("commit", "Commit"), ("path", "Path")) if idea else (
                       ("kind", "Kind"), ("claim", "Claim"), ("source_sha", "Source SHA"),
                       ("source_path", "Source path"), ("receipt", "Receipt"))
    for ordinal, item in enumerate(row["evidence"], 1):
        lines.extend(["", f"### Occurrence {ordinal}", ""])
        for key, label in evidence_fields:
            field(label, item[key])
    if not idea:
        heading("Release membership")
        field("Recorded value", row["release_membership"])
    heading("Context")
    dossier = snapshot["dossiers"].get(ident)
    if dossier is None:
        lines.append("No contextual dossier recorded.")
    else:
        lines.append(f"Available: [Contextual dossier](../../{dossier['path']}). Body not included.")
    heading("Source and freshness")
    lines.extend([
        f"- [Canonical JSON](../records/{ident}.json)",
        f"- Canonical catalog-relative path: {path}",
        f"- Conventional retained page: {section}/pages/{ident}.md",
        f"- Catalog fingerprint algorithm: {snapshot['basis']['algorithm']}",
        f"- Catalog fingerprint: {snapshot['basis']['digest']}",
        f"- Normalized record SHA-256: {snapshot['files'][path]}",
        "- Page format version: 1",
        "- Only fields applicable to this record type are presented.",
    ])
    omitted = len(set(row) - set(COMPARE_STANDARD[kind]["properties"]))
    if omitted:
        lines.append(f"- {omitted} host-specific extension field(s) omitted; inspect canonical JSON.")
    else:
        lines.append("- No host-specific extension fields omitted.")
    return "\n".join(lines) + "\n"


def record_page(argv):
    parser = argparse.ArgumentParser(description="Render one derived canonical record page",
                                     allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--id", required=True)
    parser.add_argument("--expect-basis")
    args = parser.parse_args(argv)
    if args.root is None:
        args.root = implicit_catalog_root(parser)
    try:
        search_identifier(args.id)
        if args.expect_basis is not None and not re.fullmatch(r"[a-f0-9]{64}", args.expect_basis):
            raise ValueError("expected catalog fingerprint must be 64 lowercase hexadecimal characters")
    except ValueError as exc:
        parser.error(str(exc))
    try:
        snapshot = compare_load(args.root.absolute(), "record page", None)
        if args.expect_basis is not None and args.expect_basis != snapshot["basis"]["digest"]:
            raise ValueError("catalog fingerprint changed; regenerate from reviewed inputs")
        if args.id not in snapshot["rows"]:
            raise ValueError("unknown canonical record ID: " + args.id)
        result = record_page_markdown(snapshot, args.id)
        encoded = result.encode("utf-8")
        if len(encoded) > RECORD_PAGE_MAX_OUTPUT:
            raise ValueError("record page exceeds 4 MiB; no partial page emitted")
    except (ValueError, OSError, UnicodeError, RecursionError, TypeError, KeyError,
            AttributeError, OverflowError, StopIteration) as exc:
        print("FAIL:", ascii(str(exc))[:4096], file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return 0


# Category navigation is an additive, unfiltered mode of existing search.
def category_navigation_request(args):
    if not args.categories:
        raise ValueError("--navigation requires --categories")
    if (any(getattr(args, name) is not None for name in
            ("id", "term", "phrase", "match", "field", "filter", "sort", "direction", "source_sha"))
            or args.include_context or args.excerpt):
        raise ValueError("category navigation accepts only root, format, limit, offset and expected digests")
    query, offset = search_request(args)
    # Do not add any fields or defaults to the legacy search request.
    query["mode"] = "category_navigation"
    return query, offset


def category_navigation_report(snapshot, query, offset):
    ideas, features = snapshot["ideas"], snapshot["features"]
    memberships = {}
    for ident, row in ideas.items():
        for label in row["categories"]:
            memberships.setdefault(label, []).append(ident)
    total = sum(map(len, memberships.values()))
    limit = query["limit"]
    results = []
    position = 0
    for label in sorted(memberships):
        ids = memberships[label]
        count = len(ids)
        if position + count <= offset:
            position += count
            continue
        if len(results) == limit:
            break
        start = max(0, offset - position)
        for ident in sorted(ids)[start:start + limit - len(results)]:
            row = ideas[ident]
            results.append({
                "category": label, "category_idea_count": count, "idea_id": ident,
                "title": row["title"], "path": f"ideas/records/{ident}.json",
                "lifecycle_status": row["lifecycle_status"],
                "implementation_status": row["implementation_status"],
                "associated_feature_count": len(snapshot["groups"][ident]["associated_features"]),
            })
        position += count
    more = offset + len(results) < total
    return {
        "schema_version": 1, "mode": query["mode"], "basis": snapshot["basis"],
        "query": query,
        "query_digest": {"algorithm": SEARCH_QUERY_ALGORITHM, "digest": search_digest(query)},
        "catalog_counts": {"ideas": len(ideas), "features": len(features)},
        "category_summary": {"unique_categorized_ideas": len(ideas),
                             "total_categories": len(memberships),
                             "total_memberships": total, "absent": 0,
                             "inapplicable": len(features)},
        "pagination": {"total_matches": total, "returned": len(results), "offset": offset,
                       "limit": limit, "has_more": more,
                       "next_offset": offset + len(results) if more else None},
        "results": results, "diagnostics": [],
        "authority": "Derived read-only navigation; canonical Idea categories are authoritative. "
                     "Feature counts are direct relationship context, not category membership or completion.",
    }


def category_navigation_markdown(report):
    page = report["pagination"]
    summary = report["category_summary"]
    counts = report["catalog_counts"]
    out = ["# Category navigation (derived)", "", "> " + report["authority"],
           "> Links resolve from the catalog root; retain only with authorization.",
           "> Category labels are displayed as quoted JSON strings; exact data is in the structured report.",
           "",
           f"Ideas: {counts['ideas']}; Features: {counts['features']}.",
           f"Categorized Ideas: {summary['unique_categorized_ideas']}; "
           f"categories: {summary['total_categories']}; memberships: {summary['total_memberships']}.",
           f"Applicable but absent: {summary['absent']}; Features (not applicable): {summary['inapplicable']}.",
           "Invalid missing or empty Idea categories fail catalog validation.",
           f"Memberships: {page['total_matches']}; returned: {page['returned']}; "
           f"offset: {page['offset']}; limit: {page['limit']}.",
           f"Next offset: {page['next_offset'] if page['has_more'] else 'None'}.",
           f"Catalog basis: {report['basis']['digest']}",
           f"Query digest: {report['query_digest']['digest']}", ""]
    previous = None
    for row in report["results"]:
        label = row["category"]
        if label != previous:
            # Quoted, reversible representation distinguishes whitespace and controls.
            # Encode punctuation before Markdown parsing; visible escapes for all spaces
            # avoid HTML collapsing distinct category labels into identical headings.
            display = json.dumps(label, ensure_ascii=True).replace(" ", r"\u0020")
            out.extend(["", "## Category: " + record_page_text(display).replace("&#92;&#92;", "&#92;"),
                        f"{row['category_idea_count']} Ideas in this category (complete catalog).", "",
                        "| Idea | Title | Lifecycle | Implementation | Associated Features |",
                        "| --- | --- | --- | --- | ---: |"])
            previous = label
        ident = row["idea_id"]
        out.append(f"| [{ident}]({row['path']}) | {record_page_text(row['title'])} | "
                   f"{record_page_text(row['lifecycle_status'])} | "
                   f"{record_page_text(row['implementation_status'])} | {row['associated_feature_count']} |")
    if not report["results"]:
        out.extend(["", "No matching memberships."])
    out.extend(["", "Complete structured report (inert data):", ""])
    out.extend("    " + line for line in json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True).splitlines())
    return "\n".join(out) + "\n"


def category_navigation(root, args, parser):
    try:
        query, offset = category_navigation_request(args)
    except (ValueError, UnicodeError) as exc:
        parser.error(ascii(str(exc)))
    try:
        snapshot = compare_load(root, "category navigation", None)
        if args.expect_basis is not None and args.expect_basis != snapshot["basis"]["digest"]:
            raise ValueError("catalog basis changed; restart category navigation")
        if args.expect_query is not None and args.expect_query != search_digest(query):
            raise ValueError("query digest changed; restart category navigation")
        report = category_navigation_report(snapshot, query, offset)
        result = (json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
                  if args.format == "json" else category_navigation_markdown(report))
        encoded = result.encode("utf-8")
        if len(encoded) > SEARCH_MAX_OUTPUT:
            raise ValueError("category navigation response exceeds 4 MiB; use smaller page")
    except (ValueError, OSError, UnicodeError, RecursionError, TypeError, KeyError,
            AttributeError, OverflowError, StopIteration) as exc:
        print("FAIL:", ascii(str(exc))[:4096], file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return 0


# Offline Project Map v1: a complete, read-only projection of one catalog.
PROJECT_MAP_MAX_OUTPUT = 16 * 1024 * 1024


class ProjectMapBudget:
    """Count required encoded bytes before retaining a derived contribution."""

    def __init__(self, limit):
        self.remaining = limit

    def charge(self, count):
        if count > self.remaining:
            raise ValueError("complete project map exceeds 16 MiB; no partial map emitted")
        self.remaining -= count


class ProjectMapOutput:
    """Bounded UTF-8 accumulation; no successful output until complete."""

    def __init__(self, limit):
        self.budget = ProjectMapBudget(limit)
        self.data = bytearray()

    def write(self, fragment):
        encoded = fragment.encode("utf-8")
        self.budget.charge(len(encoded))
        self.data.extend(encoded)

    def append(self, fragment):
        self.write(fragment + "\n")

    def extend(self, fragments):
        for fragment in fragments:
            self.append(fragment)

    def finish(self):
        return self.data.decode("utf-8")


def project_map_json(report, limit=None):
    if limit is None:
        limit = PROJECT_MAP_MAX_OUTPUT
    out = ProjectMapOutput(limit)
    encoder = json.JSONEncoder(ensure_ascii=True, indent=2, sort_keys=True)
    for fragment in encoder.iterencode(report):
        out.write(fragment)
    out.write("\n")
    return out.finish()


def project_map_report(snapshot, limit=None, fmt="html"):
    if limit is None:
        limit = PROJECT_MAP_MAX_OUTPUT
    budget = ProjectMapBudget(limit)
    # Every charged contribution is a distinct required substring in the
    # selected output. Omitted markup, indentation and other fields only
    # increase its size; this is a lower bound, not an estimated memory cap.
    title_sizes = {}

    def title_size(ident):
        if ident not in title_sizes:
            title = snapshot["rows"][ident]["title"]
            title_sizes[ident] = len(project_map_text(title).encode("utf-8"))
        return title_sizes[ident]

    def label_size(label):
        encoded = json.dumps(label, ensure_ascii=True)
        return len((project_map_escape(encoded) if fmt == "html" else encoded).encode("utf-8"))

    def identifier_size(ident):
        # JSON includes the quoted identifier; HTML includes both anchor
        # destination and visible identifier in each navigation reference.
        return len(ident) + 2 if fmt == "json" else 2 * len(ident)

    def reference_size(ident):
        return identifier_size(ident) + (title_size(ident) if fmt == "html" else 0)

    records, edges, categories, contexts = [], [], {}, {}
    no_origin = []
    incident = set()
    for ident, row in sorted(snapshot["rows"].items()):
        idea = ident.startswith("IDEA-")
        kind = "idea" if idea else "feature"
        path = f"{kind}s/records/{ident}.json"
        groups = snapshot["groups"][ident]
        dossier = snapshot["dossiers"].get(ident)
        # The record detail contains its identifier, title and summary.
        budget.charge(len(ident) + sum(len((project_map_text(row[key]) if fmt == "html"
                                          else json.dumps(row[key], ensure_ascii=True)).encode("utf-8"))
                                        for key in ("title", "summary")))
        record = {
            "id": ident, "record_type": kind, "kind": row["kind"],
            "title": row["title"], "summary": row["summary"],
            "lifecycle_status": row["lifecycle_status"],
            "implementation_status": row["implementation_status"],
            "testing_status": row["testing"]["status"],
            "testing_outcome": search_state(row["testing"].get("outcome")),
            "path": path, "record_digest": snapshot["files"][path],
            "dossier": {"available": dossier is not None,
                        "path": dossier["path"] if dossier else None},
        }
        if idea:
            record.update(categories=list(row["categories"]),
                          referenced_ideas=list(groups["referenced_ideas"]),
                          referencing_ideas=sorted(groups["referencing_ideas"]),
                          associated_features=sorted(groups["associated_features"]))
            for label in row["categories"]:
                if label not in categories:
                    budget.charge(label_size(label))
                budget.charge(reference_size(ident))
                categories.setdefault(label, []).append(ident)
            targets, edge_type = row["related_ideas"], "related_idea"
        else:
            record.update(originating_ideas=list(row["idea_ids"]),
                          category_presence="inapplicable",
                          release_membership=row["release_membership"])
            targets, edge_type = row["idea_ids"], "originating_idea"
            if not targets:
                no_origin.append(ident)
            for target in targets:
                for label in snapshot["ideas"][target]["categories"]:
                    # Charge distinct required origin-context output before
                    # materializing the category, Feature or origin reference.
                    if label not in contexts:
                        budget.charge(label_size(label))
                    group = contexts.setdefault(label, {})
                    if ident not in group:
                        budget.charge(reference_size(ident))
                    budget.charge(reference_size(target))
                    group.setdefault(ident, []).append(target)
        for target in targets:
            budget.charge(identifier_size(ident) + identifier_size(target) + len(edge_type))
            edges.append({"source": ident, "type": edge_type, "target": target})
            incident.update((ident, target))
        records.append(record)
    edges.sort(key=lambda edge: (edge["source"], edge["type"], edge["target"]))
    isolated = sorted(set(snapshot["rows"]) - incident)
    return {
        "schema_version": 1,
        "authority": "Derived read-only snapshot; canonical JSON is authoritative. "
                     "Recorded states are not verified fulfillment, approval or release authority.",
        "basis": snapshot["basis"],
        "counts": {
            "ideas": len(snapshot["ideas"]), "features": len(snapshot["features"]),
            "records": len(records), "related_idea_edges": sum(e["type"] == "related_idea" for e in edges),
            "originating_idea_edges": sum(e["type"] == "originating_idea" for e in edges),
            "edges": len(edges), "connected_records": len(incident),
            "disconnected_records": len(isolated), "categories": len(categories),
            "idea_category_memberships": sum(map(len, categories.values())),
        },
        "records": records, "edges": edges,
        "categories": [{"label": label, "idea_ids": sorted(categories[label])}
                       for label in sorted(categories)],
        "feature_origin_context": {
            "groups": [{"label": label, "features": [
                {"feature_id": ident, "idea_ids": sorted(origins)}
                for ident, origins in sorted(contexts[label].items())]}
                for label in sorted(contexts)],
            "without_origins": sorted(no_origin),
        },
        "disconnected_records": isolated,
        "diagnostics": [
            "Feature category metadata is not applicable; origin context is derived, not membership.",
            "Dossier bodies, evidence bodies, acceptance criteria, decisions and host extensions are excluded.",
            "Review confidential material before retaining or sharing; no secret scanning or evidence authentication.",
        ],
    }


def project_map_escape(value):
    """Escape all five HTML-sensitive characters using the allowed runtime primitives."""
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#x27;"))


def project_map_text(value):
    """HTML text only; preserve visible distinctions for controls and backslashes."""
    parts = []
    for ch in str(value):
        if ch == "\\":
            parts.append("\\\\")
        elif not ch.isprintable() and ch != " ":
            codepoint = ord(ch)
            parts.append("\\u%04x" % codepoint if codepoint <= 0xffff
                         else "\\U%08x" % codepoint)
        else:
            parts.append(ch)
    return project_map_escape("".join(parts))


def project_map_html(report, limit=None):
    """Fixed script-free document. Untrusted text never controls attributes."""
    if limit is None:
        limit = PROJECT_MAP_MAX_OUTPUT
    text = project_map_text
    records = {record["id"]: record for record in report["records"]}
    out = ProjectMapOutput(limit)
    out.append("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; connect-src 'none'; img-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'">
<title>Provenistem — Offline Project Map</title>
<style>
*{box-sizing:border-box}
:root{color-scheme:light;--paper:#f5f7fa;--ink:#172638;--muted:#46596c;--line:#c7d1db;--blue:#124e80}
body{margin:0;background:var(--paper);color:var(--ink);font:1rem/1.6 system-ui,sans-serif;overflow-wrap:anywhere}
header,main,footer{max-width:76rem;margin:auto;padding:clamp(1rem,3vw,2rem)}
header{border-bottom:1px solid var(--line)} h1,h2,h3,h4{line-height:1.3}
h1{font-size:clamp(1.8rem,4vw,3rem)} h2{font-size:1.45rem;margin-top:0}
a{color:var(--blue);text-underline-offset:.18em} a:focus-visible,summary:focus-visible{outline:3px solid #175b96;outline-offset:3px}
nav ul{display:flex;flex-wrap:wrap;gap:.5rem 1.2rem;padding:0;list-style:none}
section,article{min-width:0;background:white;border:1px solid var(--line);border-radius:.65rem;margin:0 0 1rem;padding:clamp(.8rem,2vw,1.4rem)}
article{border-left:4px solid var(--blue)}
:target{outline:3px solid #175b96;outline-offset:2px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));gap:.8rem}
dl{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,2fr);gap:.25rem .75rem;margin:.5rem 0}
dt{font-weight:650}dd{margin:0;min-width:0}ul{padding-inline-start:1.5rem}
code,pre{font-family:ui-monospace,monospace;overflow-wrap:anywhere;white-space:pre-wrap}
.value{white-space:pre-wrap;overflow-wrap:anywhere}.muted{color:var(--muted)}
summary{cursor:pointer;font-weight:650}.skip{display:inline-block;margin-bottom:.5rem}
@media(max-width:38rem){dl{grid-template-columns:1fr}dd{margin-bottom:.35rem}}
</style>
</head>
<body>
<header id="top">
<a class="skip" href="#overview">Skip to overview</a>
<p class="muted">Provenistem / Derived snapshot</p>
<h1>Offline Project Map</h1>
<nav aria-label="Map sections"><ul>
<li><a href="#overview">Overview</a></li><li><a href="#ideas">Ideas</a></li>
<li><a href="#categories">Idea categories</a></li><li><a href="#features">Features</a></li>
<li><a href="#origins">Feature origin context</a></li><li><a href="#disconnected">Disconnected records</a></li>
<li><a href="#relationships">Directed edges</a></li><li><a href="#records">Record details</a></li>
</ul></nav></header><main>""")

    def field(label, value):
        out.append(f'<dt>{text(label)}</dt><dd class="value">{text(value)}</dd>')

    def links(ids):
        if not ids:
            out.append("<p>None recorded.</p>")
            return
        out.append("<ul>")
        for ident in ids:
            out.append(f'<li><a href="#{ident}">{ident}</a> — '
                       f'<span class="value">{text(records[ident]["title"])}</span></li>')
        out.append("</ul>")

    def category_label(label):
        # Quoted escaped JSON representation preserves exact whitespace and code points.
        return project_map_escape(json.dumps(label, ensure_ascii=True))

    out.extend(['<section id="overview"><h2>Overview</h2>',
                f'<p>{text(report["authority"])}</p>', '<div class="grid"><dl>'])
    count_labels = {
        "ideas": "Ideas", "features": "Features", "records": "Total records",
        "related_idea_edges": "Idea → Idea edges", "originating_idea_edges": "Feature → Idea edges",
        "edges": "Total directed edges", "connected_records": "Connected records",
        "disconnected_records": "Disconnected records", "categories": "Exact category labels",
        "idea_category_memberships": "Declared Idea category memberships",
    }
    for key, label in count_labels.items():
        field(label, report["counts"][key])
    out.append("</dl><dl>")
    field("Map format version", report["schema_version"])
    field("Catalog fingerprint algorithm", report["basis"]["algorithm"])
    field("Catalog fingerprint", report["basis"]["digest"])
    out.append("</dl></div>")
    for diagnostic in report["diagnostics"]:
        out.append(f"<p>{text(diagnostic)}</p>")
    out.append("</section>")
    out.append('<section id="ideas"><h2>Ideas Library</h2>')
    links([r["id"] for r in report["records"] if r["record_type"] == "idea"])
    out.append("</section>")
    out.append('<section id="categories"><h2>Declared Idea categories</h2>')
    if not report["categories"]:
        out.append("<p>No category memberships.</p>")
    for group in report["categories"]:
        out.append(f'<h3 class="value">{category_label(group["label"])}</h3>')
        links(group["idea_ids"])
    out.append("</section>")
    out.append('<section id="features"><h2>Features Library</h2><p>Category metadata: not applicable.</p>')
    links([r["id"] for r in report["records"] if r["record_type"] == "feature"])
    out.append("</section>")
    out.append('<section id="origins"><h2>Feature origin context</h2>'
               '<p>Categories of directly originating Ideas only. No Feature category membership is assigned.</p>')
    if not report["feature_origin_context"]["groups"]:
        out.append("<p>No category-associated origin context.</p>")
    for group in report["feature_origin_context"]["groups"]:
        out.append(f'<h3 class="value">{category_label(group["label"])}</h3><ul>')
        for item in group["features"]:
            ident = item["feature_id"]
            out.append(f'<li><a href="#{ident}">{ident}</a> — '
                       f'<span class="value">{text(records[ident]["title"])}</span>'
                       '<p>Direct originating Ideas in this context:</p>')
            links(item["idea_ids"])
            out.append("</li>")
        out.append("</ul>")
    out.append("<h3>Features without originating Ideas</h3>")
    links(report["feature_origin_context"]["without_origins"])
    out.append("</section>")
    out.append('<section id="disconnected"><h2>Disconnected records</h2>'
               '<p>No incoming or outgoing canonical edge.</p>')
    links(report["disconnected_records"])
    out.append("</section>")
    out.append('<section id="relationships"><h2>Directed canonical edges</h2>'
               '<p>Source → target. Reverse navigation and category references do not add edges.</p>')
    if report["edges"]:
        out.append("<ul>")
        for edge in report["edges"]:
            source, target = edge["source"], edge["target"]
            out.append(f'<li><a href="#{source}">{source}</a> → '
                       f'<a href="#{target}">{target}</a> — {text(edge["type"])}</li>')
        out.append("</ul>")
    else:
        out.append("<p>No canonical edges.</p>")
    out.append("</section>")
    out.append('<section id="records"><h2>Record details</h2>')
    if not report["records"]:
        out.append("<p>No canonical records.</p>")
    for record in report["records"]:
        ident = record["id"]
        out.append(f'<article id="{ident}"><h3>{ident} — '
                   f'<span class="value">{text(record["title"])}</span></h3>'
                   f'<p class="value">{text(record["summary"])}</p><dl>')
        for key, label in (("record_type", "Record type"), ("kind", "Kind"),
                           ("lifecycle_status", "Lifecycle"), ("implementation_status", "Implementation"),
                           ("testing_status", "Testing status")):
            field(label, record[key])
        outcome = record["testing_outcome"]
        field("Testing outcome state", outcome["state"])
        field("Testing outcome", outcome["value"] if outcome["value"] is not None else "Not recorded")
        field("Canonical source path", record["path"])
        field("Normalized record SHA-256", record["record_digest"])
        field("Dossier availability", "Available" if record["dossier"]["available"] else "Not recorded")
        if record["dossier"]["available"]:
            field("Dossier source path", record["dossier"]["path"])
        if record["record_type"] == "feature":
            field("Category metadata", "Not applicable")
            field("Recorded release membership", record["release_membership"])
        out.append("</dl>")
        if record["record_type"] == "idea":
            out.append("<h4>Declared categories</h4><ul>")
            for label in record["categories"]:
                out.append(f'<li class="value">{category_label(label)}</li>')
            out.append("</ul>")
            for key, label in (("referenced_ideas", "Directly referenced Ideas (outgoing)"),
                               ("referencing_ideas", "Directly referencing Ideas (incoming)"),
                               ("associated_features", "Directly associated Features (incoming)")):
                out.append(f"<h4>{label}</h4>")
                links(record[key])
        else:
            out.append("<h4>Directly originating Ideas (outgoing)</h4>")
            links(record["originating_ideas"])
        out.append('<p><a href="#top">Return to map navigation</a></p></article>')
    out.extend(["</section>", "</main>",
                '<footer><p>Snapshot only. Regenerate after source changes; retain or share only with authorization.</p></footer>',
                "</body>", "</html>"])
    return out.finish()


def project_map(argv):
    parser = argparse.ArgumentParser(description="Render a complete offline project map",
                                     allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--format", choices=("html", "json"), default="html")
    parser.add_argument("--expect-basis")
    args = parser.parse_args(argv)
    if args.root is None:
        args.root = implicit_catalog_root(parser)
    if args.expect_basis is not None and not re.fullmatch(r"[a-f0-9]{64}", args.expect_basis):
        parser.error("expected catalog fingerprint must be 64 lowercase hexadecimal characters")
    try:
        snapshot = compare_load(args.root.absolute(), "project map", None)
        if args.expect_basis is not None and args.expect_basis != snapshot["basis"]["digest"]:
            raise ValueError("catalog basis changed; regenerate from reviewed inputs")
        report = project_map_report(snapshot, PROJECT_MAP_MAX_OUTPUT, args.format)
        result = (project_map_json(report, PROJECT_MAP_MAX_OUTPUT) if args.format == "json"
                  else project_map_html(report, PROJECT_MAP_MAX_OUTPUT))
        encoded = result.encode("utf-8")
        if len(encoded) > PROJECT_MAP_MAX_OUTPUT:
            raise ValueError("complete project map exceeds 16 MiB; no partial map emitted")
    except (ValueError, OSError, UnicodeError, RecursionError, TypeError, KeyError,
            AttributeError, OverflowError, StopIteration) as exc:
        print("FAIL:", ascii(str(exc))[:4096], file=sys.stderr)
        return 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(encoded)
    else:
        sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    special = {"project-map": project_map, "record-page": record_page,
               "traceability": traceability, "history": history}
    argv = sys.argv[1:]
    if argv and argv[0] in special:
        raise SystemExit(special[argv[0]](argv[1:]))
    # Accept the same explicit root-before-action spelling as core commands.
    # Do not scan arbitrary option values for command names.
    root_prefix = 2 if len(argv) >= 2 and argv[0] == "--root" else (
        1 if argv and argv[0].startswith("--root=") else 0)
    if root_prefix and len(argv) > root_prefix and argv[root_prefix] in special:
        raise SystemExit(special[argv[root_prefix]](argv[:root_prefix] + argv[root_prefix+1:]))
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="From the library root: check validates records and indexes; build "
               "regenerates derived indexes only (authorized writes). "
               "Find records: reconcile --title EXAMPLE or search --term EXAMPLE. "
               "Browse: relationships, traceability, record-page, project-map. "
               "Review: prioritize, capture (proposal only), compare, history. "
               "All other actions are read-only. See LIBRARY-AGENT-GUIDE.md for "
               "action examples and docs/ADOPTION.md for recovery.")
    parser.add_argument("action", choices=["check", "build", "reconcile", "relationships", "prioritize", "capture", "search", "compare", *special])
    parser.add_argument("--root", type=Path, default=None,
                        help="Existing host-local library root (default: installed library)")
    parser.add_argument("--expect-empty", action="store_true",
                        help="Check that a starter has zero canonical records")
    parser.add_argument("--title", help="Literal candidate query for reconcile only")
    parser.add_argument("--id", help="Exact record ID for relationships, search or compare")
    parser.add_argument("--format", choices=["markdown", "json"],
                        help="Relationship, prioritization, capture, search or comparison format (default: markdown)")
    parser.add_argument("--context", action="store_true",
                        help="Opt in to read-only dossier validation with check")
    parser.add_argument("--basis", action="store_true", help="Current prioritization catalog fingerprint")
    parser.add_argument("--term", action="append", help="Literal search term (repeatable)")
    parser.add_argument("--phrase", action="append")
    parser.add_argument("--match", choices=["all", "any"])
    parser.add_argument("--field", action="append", choices=SEARCH_FIELDS)
    parser.add_argument("--include-context", action="store_true")
    parser.add_argument("--filter", action="append")
    parser.add_argument("--sort", choices=sorted(SEARCH_SORTS))
    parser.add_argument("--direction", choices=["asc", "desc"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--offset", type=int)
    parser.add_argument("--categories", action="store_true")
    parser.add_argument("--navigation", action="store_true", help="Category navigation with search --categories")
    parser.add_argument("--excerpt", action="store_true")
    parser.add_argument("--source-sha")
    parser.add_argument("--expect-basis")
    parser.add_argument("--expect-query")

    parser.add_argument("--before-root", type=Path)
    parser.add_argument("--after-root", type=Path)
    parser.add_argument("--before-sha")
    parser.add_argument("--after-sha")
    parser.add_argument("--allow-schema-drift", action="store_true")
    parser.add_argument("--record-type", action="append", choices=("idea", "feature"))
    parser.add_argument("--change", action="append", choices=COMPARE_CLASSES)
    parser.add_argument("--domain", action="append", choices=COMPARE_DOMAINS)
    parser.add_argument("--include-unchanged", action="store_true")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--context-excerpts", action="store_true")
    parser.add_argument("--expect-before-basis")
    parser.add_argument("--expect-after-basis")
    parser.add_argument("--expect-comparison")
    args = parser.parse_args()
    if args.expect_empty and args.action != "check":
        parser.error("--expect-empty requires check")
    if args.navigation and args.action != "search":
        parser.error("--navigation requires search --categories")
    if args.action == "compare":
        if (args.root is not None or args.context or args.title is not None or args.expect_empty or args.basis or
                any(getattr(args, name) is not None for name in ("term", "phrase", "match", "field", "filter",
                    "sort", "direction", "source_sha", "expect_basis", "expect_query")) or
                args.include_context or args.categories or args.excerpt):
            parser.error("compare does not accept legacy or search-only arguments")
        raise SystemExit(compare(args, parser))
    if (any(getattr(args, name) is not None for name in ("before_root", "after_root", "before_sha", "after_sha",
            "record_type", "change", "domain", "expect_before_basis", "expect_after_basis", "expect_comparison")) or
            args.allow_schema_drift or args.include_unchanged or args.details or args.context_excerpts):
        parser.error("comparison arguments require compare")
    if args.root is None:
        args.root = implicit_catalog_root(parser)
    if args.action == "search":
        if args.context or args.title is not None or args.expect_empty or args.basis:
            parser.error("search does not accept --context, --title, --expect-empty or --basis")
        if args.navigation:
            raise SystemExit(category_navigation(args.root.absolute(), args, parser))
        raise SystemExit(search(args.root.absolute(), args, parser))
    if (any(getattr(args, name) is not None for name in
            ("term", "phrase", "match", "field", "filter", "sort", "direction", "limit",
             "offset", "source_sha", "expect_basis", "expect_query")) or
            args.include_context or args.categories or args.excerpt):
        parser.error("search arguments require search")
    if args.action == "capture":
        if args.context or args.title is not None or args.id is not None or args.expect_empty or args.basis:
            parser.error("capture accepts only --root and --format")
        raise SystemExit(capture(args.root.absolute(), args.format or "markdown"))
    if args.action == "prioritize":
        if args.context or args.title is not None or args.id is not None or args.expect_empty or (args.basis and args.format is not None):
            parser.error("prioritize accepts --root and either --basis or --format")
        raise SystemExit(prioritize(args.root.absolute(), args.basis, args.format or "markdown"))
    if args.basis:
        parser.error("--basis requires prioritize")
    if args.context and args.action != "check":
        parser.error("--context requires check")
    if args.action == "relationships":
        if args.title is not None or args.expect_empty:
            parser.error("relationships does not accept --title or --expect-empty")
        raise SystemExit(relationships(args.root.absolute(), args.id, args.format or "markdown"))
    if args.id is not None or args.format is not None:
        parser.error("--id and --format require relationships")
    if args.action == "reconcile":
        if args.title is None or args.expect_empty:
            parser.error("reconcile requires --title and does not accept --expect-empty")
        raise SystemExit(reconcile(args.root.absolute(), args.title))
    if args.title is not None:
        parser.error("--title requires reconcile")
    root = args.root.absolute()
    if args.expect_empty or args.context:
        raise SystemExit(_check_options(root, expect_empty=args.expect_empty,
                                        context=args.context))
    raise SystemExit(run(root, args.action))
