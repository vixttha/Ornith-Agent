"""Bounded additive technology observations from the same pinned Git tree.

No resolver, target execution, network lookup, or runtime validation.
The inherited scanner remains authoritative for ownership and components.
"""
import json
from pathlib import PurePosixPath
import re
import tomllib

from scan import blob_size, blob_bytes
from scan import BUILD_TOOLS, MAX_MANIFEST_BYTES, component_root, regular

CATEGORIES = (
    "programming_language", "framework", "runtime", "library", "database",
    "application_engine", "data_format", "build_system", "communication_protocol",
    "development_tooling", "deployment_technology",
)
RESERVED = {"database", "communication_protocol"}
DETECTORS = {
    "programming_language": ["inventory"],
    "framework": ["python", "javascript", "rust", "go"],
    "runtime": ["python", "javascript", "rust", "go"],
    "library": ["python", "javascript", "rust", "go"],
    "database": [],
    "application_engine": ["godot", "unity", "blender"],
    "data_format": ["inventory"],
    "build_system": ["manifest", "python", "javascript", "rust", "go", "tooling"],
    "communication_protocol": [],
    "development_tooling": ["python", "javascript", "rust", "go", "ci", "tooling"],
    "deployment_technology": ["tooling"],
}
MAX_DEPTH = 32
MAX_NODES = 16384
MAX_MANIFESTS = 2048
MAX_OBSERVATIONS = 16384
MAX_DIAGNOSTICS = 2048
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
NPM = re.compile(r"(?:@[a-z0-9][a-z0-9_.-]{0,63}/)?[a-z0-9][a-z0-9_.-]{0,127}")
GO = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,127}(?:/[A-Za-z0-9][A-Za-z0-9_.~+-]{0,127})+")
PY_VERSION = re.compile(r"(?:===|==|!=|~=|<=|>=|<|>)\s*[0-9][0-9A-Za-z.*+!-]{0,63}(?:\s*,\s*(?:===|==|!=|~=|<=|>=|<|>)\s*[0-9][0-9A-Za-z.*+!-]{0,63})*")
# Bounded numeric/version range subset: no tag aliases, paths, URL or arbitrary tokens.
SEMVER = re.compile(r"(?:[~^<>=]{0,2}\s*)?(?:[vV]?[0-9]+(?:\.(?:[0-9]+|[xX*])){0,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?|[xX*])")
GO_VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
PY_REQUIREMENT = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]{0,127})(?:\[[A-Za-z0-9_.-]+(?:\s*,\s*[A-Za-z0-9_.-]+)*\])?\s*(.*)")
KNOWN = {
    "pypi": {"fastapi":"framework", "django":"framework", "flask":"framework",
             "requests":"library", "numpy":"library", "pandas":"library", "pytest":"development_tooling"},
    "npm": {"react":"framework", "vue":"framework", "svelte":"framework", "next":"framework",
            "@angular/core":"framework", "express":"framework", "lodash":"library",
            "typescript":"development_tooling", "vite":"development_tooling", "webpack":"development_tooling"},
    "cargo": {"serde":"library", "tokio":"library", "clap":"library", "bevy":"framework", "cc":"development_tooling"},
    "go": {"github.com/gin-gonic/gin":"framework", "github.com/spf13/cobra":"library",
           "golang.org/x/sync":"library"},
}
BUILD_BACKENDS = {"setuptools.build_meta", "hatchling.build", "flit_core.buildapi", "poetry.core.masonry.api",
                  "maturin", "scikit_build_core.build", "pdm.backend"}
MANAGERS = {"npm", "pnpm", "yarn", "bun"}


def token(label):
    return re.sub(r"[^a-z0-9_.+#-]+", "-", label.lower()).strip("-")


def safe_path(path):
    # Do not echo unusual path spellings in new fields. Existing inventory is unchanged.
    return (isinstance(path, str) and len(path) <= 512 and
            re.fullmatch(r"[A-Za-z0-9._ +@#()/,-]+", path) is not None and
            not path.startswith("/") and ".." not in PurePosixPath(path).parts)


def version(value, pattern):
    return (isinstance(value, str) and len(value) <= 128 and value == value.strip()
            and pattern.fullmatch(value) is not None)


def semver(value):
    if not isinstance(value, str) or len(value) > 128 or value != value.strip():
        return False
    # Permit bounded comma/space ranges and alternatives with explicit numeric atoms.
    parts = re.split(r"\s*\|\|\s*|\s*,\s*|\s+-\s+|\s+(?=[~^<>=vV0-9*xX])", value)
    return bool(parts) and all(SEMVER.fullmatch(p) for p in parts)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def bounded(value):
    pending = [(value, 0)]
    count = 0
    while pending:
        item, depth = pending.pop()
        count += 1
        if depth > MAX_DEPTH or count > MAX_NODES:
            return False
        if isinstance(item, dict):
            pending.extend((v, depth+1) for v in item.values())
        elif isinstance(item, list):
            pending.extend((v, depth+1) for v in item)
    return True


class Discovery:
    def __init__(self, repo, revision, groups, entries, components):
        self.repo, self.revision, self.entries = repo, revision, entries
        self.first_party = set(entries) - set(groups["generated"]) - set(groups["vendored"])
        self.first_party = {p for p in self.first_party if regular(entries[p])}
        self.roots = {row["path"] for row in components}
        self.records = {}
        self.diagnostics = set()
        self.observations = 0
        self.limited = False

    def diag(self, code, path, detector):
        item = (code, path if safe_path(path) else "", detector)
        if len(self.diagnostics) >= MAX_DIAGNOSTICS and item not in self.diagnostics:
            self.limited = True
            return
        self.diagnostics.add(item)

    def add(self, path, detector, identity, name, category, classification,
            locator, constraint=None, scope=None, ecosystem=None):
        if path not in self.first_party:
            return
        component = component_root(path, self.roots)
        if not safe_path(path) or not safe_path(component):
            self.diag("unsafe-evidence-path", path, detector)
            return
        if self.observations >= MAX_OBSERVATIONS:
            self.limited = True
            return
        key = (identity, component, scope or "")
        row = self.records.setdefault(key, {
            "technology_id": identity, "name": name, "category": category,
            "ecosystem": ecosystem, "component": component, "dependency_scope": scope,
            "evidence": [], "runtime_verified": False, "installed_version": None, "runtime_version": None,
        })
        evidence = {"classification": classification, "path": path, "blob": self.entries[path][2],
                    "source_commit": self.revision, "locator": locator, "declared_constraint": constraint}
        if evidence not in row["evidence"]:
            row["evidence"].append(evidence)
            self.observations += 1

    def marker(self, path, detector, namespace, name, category, classification="observed", locator="path-marker", constraint=None):
        self.add(path, detector, namespace+":"+token(name), name, category, classification, locator, constraint)

    def package(self, path, detector, ecosystem, name, constraint, scope, locator):
        category = KNOWN[ecosystem].get(name)
        if category is None:
            self.diag("unknown-category", path, detector)
        self.add(path, detector, ecosystem+":"+name, name, category, "declared",
                 locator, constraint, scope, ecosystem)

    def read(self, path, detector):
        oid = self.entries[path][2]
        if blob_size(self.repo, oid) > MAX_MANIFEST_BYTES:
            self.diag("manifest-size-limit", path, detector)
            return None
        try:
            return blob_bytes(self.repo, oid).decode("utf-8")
        except UnicodeError:
            self.diag("invalid-manifest", path, detector)
            return None

    def parse(self, path, detector):
        body = self.read(path, detector)
        if body is None:
            return None
        try:
            data = (json.loads(body, object_pairs_hook=unique_object,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON")))
                    if detector == "javascript" else tomllib.loads(body))
            if not isinstance(data, dict):
                raise ValueError("object expected")
            if not bounded(data):
                self.diag("manifest-structure-limit", path, detector)
                return None
            return data
        except RecursionError:
            self.diag("manifest-structure-limit", path, detector)
        except (ValueError, TypeError, OverflowError):
            self.diag("invalid-manifest", path, detector)
        return None

    def object(self, value, path, detector):
        if isinstance(value, dict):
            return value
        self.diag("unsupported-manifest-form", path, detector)
        return {}

    def runtime(self, path, detector, name, value, locator, valid):
        if value is None:
            return
        if valid:
            self.marker(path, detector, "runtime", name, "runtime", "declared", locator, value)
        else:
            self.diag("unsupported-runtime-constraint", path, detector)

    def python(self, path, data):
        project = self.object(data.get("project", {}), path, "python")
        def requirements(values, scope, locator):
            if not isinstance(values, list):
                self.diag("unsupported-manifest-form", path, "python")
                return
            for item in values:
                m = PY_REQUIREMENT.fullmatch(item) if isinstance(item, str) and len(item)<=256 else None
                if not m or (m[2] and not version(m[2], PY_VERSION)):
                    self.diag("unsupported-dependency", path, "python")
                    continue
                name = re.sub(r"[-_.]+", "-", m[1].lower())
                self.package(path, "python", "pypi", name, m[2] or None, scope, locator)
        requirements(project.get("dependencies", []), "direct", "project.dependencies")
        for group, values in sorted(self.object(project.get("optional-dependencies", {}), path, "python").items()):
            if not NAME.fullmatch(group):
                self.diag("unsupported-manifest-form", path, "python")
                continue
            requirements(values, "optional:"+group, "project.optional-dependencies."+group)
        if set(project.get("dynamic", [])) & {"dependencies", "optional-dependencies"} if isinstance(project.get("dynamic"), list) and all(isinstance(x,str) for x in project["dynamic"]) else False:
            self.diag("unsupported-manifest-form", path, "python")
        value = project.get("requires-python")
        self.runtime(path, "python", "Python", value, "project.requires-python", version(value,PY_VERSION))
        backend = self.object(data.get("build-system", {}), path, "python").get("build-backend")
        if isinstance(backend,str) and backend in BUILD_BACKENDS:
            self.marker(path, "python", "build", backend, "build_system", "declared", "build-system.build-backend")
        elif backend is not None:
            self.diag("unsupported-build-tool", path, "python")

    def javascript(self, path, data):
        for field, scope in (("dependencies","production"),("devDependencies","development"),
                             ("optionalDependencies","optional"),("peerDependencies","peer")):
            for name, value in sorted(self.object(data.get(field, {}), path, "javascript").items()):
                if not NPM.fullmatch(name) or not semver(value):
                    self.diag("unsupported-dependency", path, "javascript")
                    continue
                self.package(path,"javascript","npm",name,value,scope,field)
        value = self.object(data.get("engines", {}),path,"javascript").get("node")
        self.runtime(path,"javascript","Node",value,"engines.node",semver(value))
        manager = data.get("packageManager")
        if manager is not None:
            name, sep, constraint = manager.partition("@") if isinstance(manager,str) else ("","","")
            if sep and name in MANAGERS and semver(constraint):
                self.marker(path,"javascript","build",name,"build_system","declared","packageManager",constraint)
            else:
                self.diag("unsupported-build-tool",path,"javascript")
        if "workspaces" in data:
            self.diag("unsupported-manifest-form",path,"javascript")

    def rust(self, path, data):
        for field, scope in (("dependencies","normal"),("dev-dependencies","development"),("build-dependencies","build")):
            for name, value in sorted(self.object(data.get(field, {}),path,"rust").items()):
                if isinstance(value,dict):
                    if set(value)-{"version","features","optional","default-features"}:
                        self.diag("unsupported-dependency",path,"rust")
                        continue
                    value=value.get("version")
                if not NAME.fullmatch(name) or not semver(value):
                    self.diag("unsupported-dependency",path,"rust")
                    continue
                self.package(path,"rust","cargo",name,value,scope,field)
        value=self.object(data.get("package",{}),path,"rust").get("rust-version")
        self.runtime(path,"rust","Rust",value,"package.rust-version",semver(value))
        if set(data)&{"target","workspace","patch","replace"}:
            self.diag("unsupported-manifest-form",path,"rust")

    def go(self,path):
        body=self.read(path,"go")
        if body is None:
            return
        block=None
        for line in body.splitlines():
            line=line.strip()
            if not line or line.startswith("//"):
                continue
            if line==")":
                if block is None:
                    self.diag("unsupported-manifest-form",path,"go")
                block=None
                continue
            if block and block!="require":
                continue
            if block=="require":
                declaration=line
            elif re.fullmatch(r"require\s*\(",line):
                block="require"
                continue
            elif line.startswith("require "):
                declaration=line[8:].strip()
            elif line.startswith("go "):
                value=line[3:].strip()
                self.runtime(path,"go","Go",value,"go",version(value,re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?")))
                continue
            elif line.startswith("module "):
                continue
            else:
                self.diag("unsupported-manifest-form",path,"go")
                if line.endswith("("):
                    block="unsupported"
                continue
            value, _, comment=declaration.partition("//")
            if comment.strip()=="indirect":
                self.diag("indirect-dependency-excluded",path,"go")
                continue
            parts=value.split()
            if len(parts)!=2 or len(parts[0])>256 or not GO.fullmatch(parts[0]) or not version(parts[1],GO_VERSION):
                self.diag("unsupported-dependency",path,"go")
                continue
            self.package(path,"go","go",parts[0],parts[1],"direct","require")
        if block:
            self.diag("unsupported-manifest-form",path,"go")

    def result(self):
        for row in self.records.values():
            row["evidence"].sort(key=lambda e: (e["path"],e["locator"],e["classification"],e["declared_constraint"] or ""))
            constraints={e["declared_constraint"] for e in row["evidence"] if e["declared_constraint"] is not None}
            if len(constraints)>1:
                for e in row["evidence"]:
                    self.diag("conflicting-observations",e["path"],row["ecosystem"] or "inventory")
        diagnostics=[{"code":c,"path":p or None,"detector":d} for c,p,d in sorted(self.diagnostics)]
        if self.limited:
            diagnostics.append({"code":"discovery-output-limit","path":None,"detector":"inventory"})
        partial=bool(diagnostics)
        return {"schema_version":1,"technologies":[self.records[k] for k in sorted(self.records)],
                "coverage":[{"category":c,"status":"reserved" if c in RESERVED else ("partial" if partial else "supported"),
                             "detectors":DETECTORS[c]} for c in CATEGORIES],
                "diagnostics":diagnostics,
                "limitations":["Static pinned source signals only; runtime and installed versions unknown.",
                    "Direct supported declarations only; no transitive or lockfile resolution.",
                    "Unmatched packages have unknown classification; reserved categories have no detectors.",
                    "Inherited ownership and component conventions are bounded; presence is not proof of use.",
                    "Names and version constraints use bounded grammar; do not place secrets in names or paths.",
                    "Limits: 256 KiB per manifest, 32 levels, 16384 nodes, 2048 manifests, 16384 observations, 2048 diagnostics."]}


def discover_technologies(repo, revision, groups, entries, components, ci, tooling):
    d=Discovery(repo,revision,groups,entries,components)
    for group, namespace, category in (("languages","language","programming_language"),("formats","format","data_format")):
        for name, paths in sorted(groups[group].items()):
            for path in paths:
                d.marker(path,"inventory",namespace,name,category,locator="inherited-"+group)
    manifests=0
    for path in sorted(d.first_party):
        name=PurePosixPath(path).name
        if name in BUILD_TOOLS:
            d.marker(path,"manifest","build",BUILD_TOOLS[name],"build_system")
        if name=="go.work":
            d.diag("unsupported-manifest-form",path,"go")
        detector={"pyproject.toml":"python","package.json":"javascript","Cargo.toml":"rust","go.mod":"go"}.get(name)
        if detector:
            manifests+=1
            if manifests>MAX_MANIFESTS:
                d.limited=True
                continue
            if detector=="go":
                d.go(path)
            else:
                data=d.parse(path,detector)
                if data is not None:
                    getattr(d,detector)(path,data)
        elif name in {"requirements.txt","setup.py","setup.cfg","pom.xml","build.gradle","build.gradle.kts","Gemfile","composer.json","Package.swift"}:
            d.diag("unsupported-manifest-form",path,"manifest")
        if name=="project.godot":
            d.marker(path,"godot","engine","Godot","application_engine")
        if PurePosixPath(path).parts[-2:] == ("ProjectSettings", "ProjectVersion.txt"):
            root=path[:-len("ProjectSettings/ProjectVersion.txt")]
            other=root+"Packages/manifest.json"
            if other in d.first_party:
                d.marker(path,"unity","engine","Unity","application_engine")
                d.marker(other,"unity","engine","Unity","application_engine")
            else:
                d.diag("incomplete-engine-marker",path,"unity")
        elif PurePosixPath(path).parts[-2:] == ("Packages", "manifest.json"):
            root=path[:-len("Packages/manifest.json")]
            if root+"ProjectSettings/ProjectVersion.txt" not in d.first_party:
                d.diag("incomplete-engine-marker",path,"unity")
    for row in components:
        for path in row["roles"].get("blender-worker",[]):
            d.marker(path,"blender","engine","Blender","application_engine","inferred","inherited-blender-role")
    for path in ci:
        name=("GitHub Actions" if path.startswith(".github/workflows/") else
              {".gitlab-ci.yml":"GitLab CI",".circleci/config.yml":"CircleCI","azure-pipelines.yml":"Azure Pipelines","Jenkinsfile":"Jenkins"}.get(path))
        if name:
            d.marker(path,"ci","tool",name,"development_tooling")
    for row in tooling:
        path,name=row["path"],row["name"]
        if name in {"Docker","Container toolchain"}:
            d.marker(path,"tooling","deployment",name,"deployment_technology")
        else:
            d.marker(path,"tooling","build",name,"build_system")
    return d.result()
