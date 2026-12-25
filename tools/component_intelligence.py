"""Bounded static component intelligence (CS-CTI-003 r1).

Derives from existing pinned inventory, scanner, discovery and goals.
No target execution, network, resolver, or independent ownership model.
"""
from collections import defaultdict
from pathlib import PurePosixPath
import re

from discovery import safe_path, CATEGORIES
from scan import regular, component_root, manifest_kind, BROWSER_TOOLS
from language_profiles import ROLES

MAX_COMPONENTS = 2048
MAX_ASSOCIATIONS = 16384
MAX_DIAGNOSTICS = 2048
CLASSES = {"observed", "declared", "inferred"}
ECOSYSTEM_ROLES = {"python", "javascript", "native", "go", "jvm", "dotnet", "swift", "ruby", "php"}
LIMITATIONS = [
    "Static source and declared goals only; no runtime dependency, communication, compatibility or actual use verified.",
    "Inherited component ownership is a path convention, not a verified architectural boundary; goal roots may influence ownership.",
    "Shared identities and containment are static associations, not dependency edges.",
    "Unknown or unsupported responsibilities remain unresolved; partial coverage is not evidence of absence.",
    "New output omits unsafe paths and arbitrary goal text; inspect the inherited goal record for its requirement.",
    "Limits: 2048 profiles, 16384 architecture association units (including evidence and index memberships), 2048 diagnostics.",
]


def normalized(path):
    return (safe_path(path) and PurePosixPath(path).as_posix() == path
            and not any(part in {".", ".."} for part in PurePosixPath(path).parts))


def role_kind(role):
    return "ecosystem" if role in ECOSYSTEM_ROLES else "unresolved" if role == "unknown" else "functional"


class Mapping:
    def __init__(self, revision, groups, entries, components, discovery, goals):
        self.revision, self.entries = revision, entries
        self.excluded = set(groups["generated"]) | set(groups["vendored"])
        self.roots = {row["path"] for row in components}
        self.components, self.relationships = {}, []
        self.shared = defaultdict(list)
        self.diagnostics = set()
        self.limited = False
        self.units = 0
        self.discovery = discovery
        self.goals = goals

    def diag(self, code, path=None, role=None):
        item = (code, path if normalized(path) else "", role if role in ROLES else "")
        if item not in self.diagnostics:
            # Reserve the last slot for an explicit limit signal.
            if len(self.diagnostics) >= max(0, MAX_DIAGNOSTICS - 1):
                self.limited = True
            else:
                self.diagnostics.add(item)

    def take(self, count=1):
        if self.units + count > MAX_ASSOCIATIONS:
            self.limited = True
            return False
        self.units += count
        return True

    def evidence(self, path, classification, locator):
        if (not normalized(path) or path in self.excluded or not regular(self.entries.get(path))
                or classification not in CLASSES or not isinstance(locator, str)
                or len(locator) > 192 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", locator)):
            self.diag("invalid-or-unsafe-evidence", path)
            return None
        return {"source_commit": self.revision, "path": path, "blob": self.entries[path][2],
                "classification": classification, "locator": locator}

    def profile(self, path):
        if not normalized(path):
            self.diag("unsafe-component-path")
            return None
        if path not in self.components:
            if len(self.components) >= MAX_COMPONENTS:
                self.limited = True
                return None
            self.components[path] = {
                "path": path, "inherited_component": path in self.roots,
                "root_fallback": False,
                "boundary_basis": [], "status": "unresolved", "roles": [],
                "technologies": [], "runtime_verified": False,
            }
        return self.components[path]

    def boundary(self, profile, kind, evidence=None, goal=None):
        if profile is None:
            return
        item = {"kind": kind, "evidence": evidence, "goal": goal}
        if self.take(1 + int(evidence is not None)):
            profile["boundary_basis"].append(item)

    def role(self, profile, role, classification, evidence=None, goal=None):
        if profile is None:
            return
        item = {"role": role, "kind": role_kind(role), "classification": classification,
                "evidence": evidence, "goal": goal}
        if self.take(1 + int(evidence is not None)):
            profile["roles"].append(item)

    def owned(self, path, root):
        return normalized(path) and component_root(path, self.roots) == root

    def add_components(self, components):
        goal_keys = {(g["component"], g["role"]) for g in self.goals}
        for row in sorted(components, key=lambda c: c["path"]):
            root = row["path"]
            p = self.profile(root)
            if p is None:
                continue
            for manifest in sorted(row["manifests"], key=lambda m: m["path"]):
                path = manifest["path"]
                ev = self.evidence(path, "observed", "inherited-manifest")
                if ev is not None and self.owned(path, root) and manifest_kind(PurePosixPath(path).name):
                    self.boundary(p, "manifest-backed", ev)
            for path in sorted(row["language_samples"].values()):
                ev = self.evidence(path, "observed", "inherited-language-sample")
                if ev is not None and self.owned(path, root):
                    self.boundary(p, "source-backed", ev)
            for role, paths in sorted(row["roles"].items()):
                if role not in ROLES:
                    self.diag("unknown-role", root)
                    continue
                for path in sorted(paths):
                    ev = self.evidence(path, "observed", "inherited-role-signal")
                    if ev is not None and self.owned(path, root):
                        self.role(p, role, "unresolved" if role == "unknown" else "inferred", ev)
                if role == "unknown":
                    self.diag("unresolved-role", root, role)
                elif not paths and (root, role) not in goal_keys:
                    self.diag("unresolved-role-signal", root, role)
        for goal in sorted(self.goals, key=lambda g: (g["component"], g["role"])):
            root, role = goal["component"], goal["role"]
            if role not in ROLES or role == "unknown":
                self.diag("invalid-goal", root)
                continue
            p = self.profile(root)
            # Reference existing registry goals by their unique component/role key.
            ref = {"component": root, "role": role}
            self.boundary(p, "goal", goal=ref)
            self.role(p, role, "planned", goal=ref)

    def add_technologies(self):
        # Index role evidence once. Never cross-product technologies and roles.
        role_signals = {(p["path"], item["role"], item["evidence"]["path"])
                        for p in self.components.values() for item in p["roles"]
                        if item["evidence"] is not None and item["classification"] == "inferred"}
        roles_by_path = defaultdict(set)
        for root, role, path in role_signals:
            roles_by_path[(root, path)].add(role)
        seen = set()
        for row in self.discovery["technologies"]:
            root, identity, scope = row["component"], row["technology_id"], row["dependency_scope"]
            key = (root, identity, scope)
            if key in seen:
                self.diag("duplicate-technology-association", root)
                continue
            seen.add(key)
            p = self.profile(root)
            if p is None:
                continue
            category = row["category"]
            if category is not None and category not in CATEGORIES:
                self.diag("invalid-category", root)
                continue
            if not isinstance(identity, str) or len(identity) > 1024 or not re.fullmatch(r"[A-Za-z0-9_.@:/+#~-]+", identity):
                self.diag("unsafe-technology-identity", root)
                continue
            if scope is not None and (not isinstance(scope, str) or len(scope) > 256 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", scope)):
                self.diag("unsafe-dependency-scope", root)
                continue
            evidence = []
            # Reserve one association plus the corresponding relationship and index membership.
            if not self.take(3):
                continue
            for original in row["evidence"]:
                path = original["path"]
                ev = self.evidence(path, original["classification"], original["locator"])
                if (ev is None or not self.owned(path, root) or original["source_commit"] != self.revision
                        or original["blob"] != ev["blob"]):
                    self.diag("invalid-technology-binding", root)
                    continue
                if not self.take():
                    break
                # Constraint remains in original discovery row; reference its exact evidence index by values.
                ev["declared_constraint"] = original["declared_constraint"]
                evidence.append(ev)
            if not evidence:
                self.diag("unresolved-technology-evidence", root)
                continue
            responsibility = {"programming_language": "source-language", "runtime": "runtime-constraint",
                              "framework": "framework-declaration", "library": "library-declaration",
                              "data_format": "data-format", "build_system": "build-signal",
                              "development_tooling": "development-signal",
                              "deployment_technology": "deployment-signal",
                              "application_engine": "engine-signal"}.get(category, "unresolved")
            if category is None:
                self.diag("unknown-technology-category", root)
            if scope == "development":
                responsibility = "development-declaration"
            elif scope == "build":
                responsibility = "build-declaration"
            association = {"technology_id": identity, "dependency_scope": scope, "category": category,
                           "responsibility": responsibility, "evidence": evidence, "runtime_verified": False}
            p["technologies"].append(association)
            ref = {"component": root, "technology_id": identity, "dependency_scope": scope}
            self.relationships.append({"kind": "technology-association", "association": ref})
            self.shared[identity].append(ref)
            # Explicit conservative rules with both the technology and inherited role signal at the same path.
            for ev in evidence:
                role = rule = None
                if (identity.startswith("npm:") and identity[4:] in BROWSER_TOOLS
                        and scope in {"production", "development"} and ev["classification"] == "declared"):
                    role, rule = "browser", "browser-package-signal"
                elif identity == "engine:blender" and ev["locator"] == "inherited-blender-role":
                    role, rule = "blender-worker", "blender-role-signal"
                if role and (root, role, ev["path"]) in role_signals and self.take(2):
                    self.relationships.append({"kind": "role-association", "association": ref,
                                               "role": role, "rule": rule, "classification": "inferred",
                                               "evidence": ev})
                if category == "programming_language" and ev["locator"] == "inherited-languages":
                    for source_role in sorted(roles_by_path[(root, ev["path"])]):
                        if row["name"] in ROLES[source_role][1] and self.take(2):
                            self.relationships.append({"kind": "role-association", "association": ref,
                                                       "role": source_role, "rule": "source-language-role-signal",
                                                       "classification": "inferred", "evidence": ev})

    def result(self):
        # Derive status only from retained evidence; goals never supply observed evidence.
        observed = set()
        for root, p in sorted(self.components.items()):
            # IA-003-002: the inherited first sample may be unsafe. Recover a
            # boundary only from already validated and retained language evidence.
            if not any(x["kind"] == "source-backed" for x in p["boundary_basis"]):
                sample = next((ev for t in p["technologies"]
                               if t["category"] == "programming_language"
                               for ev in t["evidence"]
                               if ev["classification"] == "observed"
                               and ev["locator"] == "inherited-languages"), None)
                if sample is not None:
                    self.boundary(p, "source-backed", sample)
            source = any(x["evidence"] is not None for x in p["boundary_basis"]) or bool(p["technologies"]) or any(x["evidence"] is not None for x in p["roles"])
            planned = any(x["kind"] == "goal" for x in p["boundary_basis"])
            if source:
                observed.add(root)
            p["status"] = "mixed" if source and planned else "observed" if source else "planned-only" if planned else "unresolved"
            # IA-003-001: a planned or unresolved root is not observed ownership.
            p["root_fallback"] = (root == "." and source
                                  and not any(x["kind"] == "manifest-backed" for x in p["boundary_basis"]))
            if not any(x["kind"] == "functional" and x["classification"] == "inferred" for x in p["roles"]):
                self.diag("unresolved-functional-responsibility", root)
        # Nearest observed ancestor, not a prefix match or all-pairs expansion.
        for root in sorted(observed - {"."}):
            parent = next((x.as_posix() for x in PurePosixPath(root).parents if x.as_posix() in observed), None)
            if parent is not None and self.take():
                self.relationships.append({"kind": "path-containment", "parent": parent, "child": root,
                                           "classification": "observed"})
        shared = [{"technology_id": identity, "associations": refs}
                  for identity, refs in sorted(self.shared.items())
                  if len({r["component"] for r in refs}) > 1]
        for d in self.discovery["diagnostics"]:
            self.diag("discovery-" + d["code"], d["path"])
        diag = [{"code": c, "path": p or None, "role": r or None} for c, p, r in sorted(self.diagnostics)]
        if self.limited and MAX_DIAGNOSTICS:
            diag.append({"code": "architecture-output-limit", "path": None, "role": None})
        partial = self.limited or bool(diag) or any(c["status"] != "supported" for c in self.discovery["coverage"])
        return {"schema_version": 1, "components": [self.components[k] for k in sorted(self.components)],
                "relationships": self.relationships, "shared_technologies": shared, "diagnostics": diag,
                "coverage": {"status": "partial" if partial else "supported", "limited": self.limited,
                             "association_units": self.units, "discovery": self.discovery["coverage"]},
                "limitations": list(LIMITATIONS)}


def map_components(revision, groups, entries, components, discovery, goals):
    mapping = Mapping(revision, groups, entries, components, discovery, goals)
    mapping.add_components(components)
    mapping.add_technologies()
    return mapping.result()


def architecture_evidence(section):
    """Yield all retained path/blob evidence, including boundary and role signals."""
    for profile in section["components"]:
        for item in profile["boundary_basis"] + profile["roles"]:
            if item["evidence"] is not None:
                yield item["evidence"]
        for association in profile["technologies"]:
            yield from association["evidence"]


def render_architecture(section, safe):
    """Render the retained static assertions and their exact evidence as readable text."""
    def display(value):
        return safe("not specified" if value is None else value)

    def evidence_text(ev):
        if ev is None:
            return "no source evidence"
        result = (display(ev["classification"]) + " · " + display(ev["path"]) +
                  " · " + display(ev["locator"]) + " · blob " + display(ev["blob"]) +
                  " · source " + display(ev["source_commit"]))
        if ev.get("declared_constraint") is not None:
            result += " · constraint " + display(ev["declared_constraint"])
        return result

    def goal_text(goal):
        return "goal " + display(goal["component"]) + " / " + display(goal["role"])

    def association_text(a):
        return (display(a["component"]) + " · " + display(a["technology_id"]) +
                " · scope " + display(a["dependency_scope"]))

    lines = ["", "## Component intelligence", "",
             "Static architecture only; runtime connections unresolved.", "",
             "Coverage: " + display(section["coverage"]["status"]), ""]
    for profile in section["components"]:
        lines.extend(["### Component " + display(profile["path"]), "",
                      "- Status: " + display(profile["status"]) + "; root fallback: " + display(profile["root_fallback"]),
                      "- Inherited component: " + display(profile["inherited_component"]),
                      "- Runtime verified: " + display(profile["runtime_verified"])])
        for item in profile["boundary_basis"]:
            lines.append("- Boundary: " + display(item["kind"]) + " · " +
                         (goal_text(item["goal"]) if item["goal"] else evidence_text(item["evidence"])))
        for item in profile["roles"]:
            lines.append("- Role: " + display(item["role"]) + " · " + display(item["kind"]) +
                         " · " + display(item["classification"]) + " · " +
                         (goal_text(item["goal"]) if item["goal"] else evidence_text(item["evidence"])))
        for item in profile["technologies"]:
            lines.append("- Technology: " + display(item["technology_id"]) + " · scope " +
                         display(item["dependency_scope"]) + " · category " + display(item["category"]) +
                         " · " + display(item["responsibility"]) + " · runtime verified " +
                         display(item["runtime_verified"]))
            lines.extend("  - Evidence: " + evidence_text(ev) for ev in item["evidence"])
        lines.append("")
    lines.extend(["### Static relationships", ""])
    for relation in section["relationships"]:
        line = "- " + display(relation["kind"]) + ": "
        if relation["kind"] == "path-containment":
            line += display(relation["parent"]) + " contains " + display(relation["child"]) + " · " + display(relation["classification"])
        else:
            line += association_text(relation["association"])
            if relation["kind"] == "role-association":
                line += " · " + display(relation["role"]) + " · " + display(relation["classification"]) + " · " + display(relation["rule"]) + " · " + evidence_text(relation["evidence"])
        lines.append(line)
    if not section["relationships"]:
        lines.append("- None within retained scope.")
    lines.extend(["", "### Shared technologies", ""])
    for record in section["shared_technologies"]:
        lines.append("- " + display(record["technology_id"]))
        lines.extend("  - " + association_text(a) for a in record["associations"])
    if not section["shared_technologies"]:
        lines.append("- None within retained scope.")
    lines.extend(["", "### Architecture diagnostics", ""])
    for d in section["diagnostics"]:
        lines.append("- " + display(d["code"]) + " · " + display(d["path"]) + " · " + display(d["role"]))
    if not section["diagnostics"]:
        lines.append("- None within retained scope.")
    lines.extend(["", "### Architecture coverage and limitations", "",
                  "- Limited: " + display(section["coverage"]["limited"]),
                  "- Association units: " + display(section["coverage"]["association_units"])])
    lines.extend("- " + display(c["category"]) + " · " + display(c["status"]) +
                 " · " + display(", ".join(c["detectors"]) or "no detector") for c in section["coverage"]["discovery"])
    lines.extend("- " + display(item) for item in section["limitations"])
    return lines
