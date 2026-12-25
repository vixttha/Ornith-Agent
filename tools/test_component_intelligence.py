"""CS-CTI-003 r1: ordinary pinned-source acceptance, no target execution."""
import hashlib
import json
import subprocess
import types
from unittest.mock import patch

import stack
import component_intelligence as ci
from audit import inventory
from scan import discover
from discovery import discover_technologies
from test_discovery import Fixture, ROOT

BASE = "5c42f75de16f16070280847dd01cb5983400732b"


class ArchitectureFixture(Fixture):
    def registry(self, ref="HEAD", goals=None, previous=None, approvals=None):
        return stack.build_registry(self.repo, ref, "fixture",
                                    None if goals is None else {"goals": goals},
                                    previous or {}, approvals or [])

    def arch(self, ref="HEAD", goals=None):
        return self.registry(ref, goals)["component_intelligence"]

    def profiles(self, section):
        return {p["path"]: p for p in section["components"]}

    def associations(self, section):
        return {(p["path"], t["technology_id"], t["dependency_scope"]): t
                for p in section["components"] for t in p["technologies"]}

    def raw_inputs(self, ref):
        groups, entries = inventory(self.repo, ref, {}, require_checkout=False)
        components, actions, tooling = discover(self.repo, ref, groups, entries, [])
        data = discover_technologies(self.repo, ref, groups, entries, components, actions, tooling)
        return groups, entries, components, data


class T01Identity(ArchitectureFixture):
    def test_pinned_nested_and_fallback(self):
        ref = self.commit({"a/package.json": '{"dependencies":{"react":"1"}}',
                           "a/child/Cargo.toml": '[dependencies]\nserde="1"\n',
                           "a/child/lib.rs": "fn main() {}\n",
                           "ab/package.json": "{}", "ab/main.js": "x\n",
                           "README.md": "# fixture\n"})
        self.commit({"later/go.mod": "module example.org/later\n", "later/a.go": "package later\n"})
        result = self.registry(ref)
        profiles = self.profiles(result["component_intelligence"])
        self.assertEqual(set(profiles), {".", "a", "a/child", "ab"})
        self.assertEqual(set(p["path"] for p in result["components"]), {"a", "a/child", "ab"})
        self.assertTrue(profiles["."]["root_fallback"])
        self.assertFalse(profiles["."]["inherited_component"])
        self.assertTrue(profiles["a"]["inherited_component"])
        self.assertTrue(any(b["kind"] == "manifest-backed" for b in profiles["a"]["boundary_basis"]))
        self.assertTrue(any(b["kind"] == "source-backed" for b in profiles["a/child"]["boundary_basis"]))
        self.assertIn(("a/child", "language:rust", None), self.associations(result["component_intelligence"]))
        for ev in ci.architecture_evidence(result["component_intelligence"]):
            self.assertEqual(ev["source_commit"], ref)
            self.assertEqual(ev["blob"], self.git("rev-parse", ref + ":" + ev["path"]))

    def test_source_only_and_manifest_boundary_distinction(self):
        self.commit({"entry.py": "pass\n", "child/package.json": "{}"})
        s = self.profiles(self.arch())
        self.assertTrue(s["."]["root_fallback"])
        self.assertTrue(any(b["kind"] == "source-backed" for b in s["."]["boundary_basis"]))
        self.assertFalse(any(b["kind"] == "manifest-backed" for b in s["."]["boundary_basis"]))
        self.assertTrue(any(b["kind"] == "manifest-backed" for b in s["child"]["boundary_basis"]))
        self.assertFalse(s["child"]["root_fallback"])


class T02Technologies(ArchitectureFixture):
    def test_identity_scope_and_unknown_preservation(self):
        ref = self.commit({"a/package.json": json.dumps({
            "dependencies": {"react":"1", "unknown":"1", "same":"1"},
            "devDependencies": {"react":"2", "vite":"1"},
            "optionalDependencies": {"react":"3"}, "peerDependencies": {"react":"4"}}),
            "a/main.ts": "export const x = 1\n",
            "b/pyproject.toml": '[project]\ndependencies=["same>=1","requests>=2"]\n',
            "c/Cargo.toml": '[dependencies]\nserde="1"\n[build-dependencies]\ncc="1"\n'})
        r = self.registry(ref)
        s = r["component_intelligence"]
        actual = self.associations(s)
        expected = {(t["component"], t["technology_id"], t["dependency_scope"]): t
                    for t in r["technology_discovery"]["technologies"]}
        self.assertEqual(set(actual), set(expected))
        for key, t in actual.items():
            self.assertEqual(t["category"], expected[key]["category"])
            self.assertEqual(t["evidence"], expected[key]["evidence"])
        self.assertEqual(actual["a", "npm:react", "development"]["responsibility"], "development-declaration")
        self.assertEqual(actual["c", "cargo:cc", "build"]["responsibility"], "build-declaration")
        self.assertIsNone(actual["a", "npm:unknown", "production"]["category"])
        self.assertEqual(actual["a", "npm:unknown", "production"]["responsibility"], "unresolved")
        self.assertIn(("b", "pypi:same", "direct"), actual)
        self.assertIn(("a", "npm:same", "production"), actual)


class T03Roles(ArchitectureFixture):
    def test_specific_role_rules_and_no_all_to_all(self):
        self.commit({"app/package.json": '{"bin":"main.js","dependencies":{"react":"1","lodash":"1"},"devDependencies":{"vite":"1"}}',
                     "app/main.js": "x\n", "worker/pyproject.toml": "[project]\n",
                     "worker/main.py": "import bpy\nraise RuntimeError('do not execute')\n",
                     "lib/Cargo.toml": '[dependencies]\nserde="1"\n', "lib/a.rs": "fn main() {}\n"})
        s = self.arch()
        p = self.profiles(s)
        roles = {(x["role"], x["kind"], x["classification"]) for x in p["app"]["roles"]}
        self.assertIn(("javascript", "ecosystem", "inferred"), roles)
        self.assertIn(("cli", "functional", "inferred"), roles)
        self.assertIn(("browser", "functional", "inferred"), roles)
        assoc = {(x["association"]["technology_id"], x["role"], x["rule"])
                 for x in s["relationships"] if x["kind"] == "role-association"}
        self.assertIn(("npm:react", "browser", "browser-package-signal"), assoc)
        self.assertIn(("npm:vite", "browser", "browser-package-signal"), assoc)
        self.assertIn(("engine:blender", "blender-worker", "blender-role-signal"), assoc)
        self.assertNotIn(("npm:lodash", "browser", "browser-package-signal"), assoc)
        self.assertIn(("language:python", "blender-worker", "source-language-role-signal"), assoc)
        self.assertFalse(any(x[0] == "cargo:serde" or (x[0].startswith("npm:") and x[1] == "cli") for x in assoc))
        self.assertTrue(any(d["code"] == "unresolved-functional-responsibility" and d["path"] == "lib"
                            for d in s["diagnostics"]))

    def test_conflicting_evidence_retained(self):
        self.commit({"app/a.csproj": "<Project/>", "app/package.json": '{"engines":{"node":"18"}}',
                     "app/pyproject.toml": '[project]\ndependencies=["requests>=1","requests>=2"]\n'})
        s = self.arch()
        t = self.associations(s)["app", "pypi:requests", "direct"]
        self.assertEqual({e["declared_constraint"] for e in t["evidence"]}, {">=1", ">=2"})
        self.assertTrue(any(d["code"] == "discovery-conflicting-observations" for d in s["diagnostics"]))
        self.assertEqual({r["role"] for r in self.profiles(s)["app"]["roles"]}, {"dotnet", "javascript", "python"})


class T04Goals(ArchitectureFixture):
    def test_planned_only_and_mixed_roles(self):
        self.commit({"app/package.json": '{"bin":"main.js"}', "app/main.js": "x\n"})
        goals = [{"component": "future", "role": "service", "need": "planned service"},
                 {"component": "app", "role": "cli", "need": "planned extension"}]
        r = self.registry(goals=goals)
        p = self.profiles(r["component_intelligence"])
        self.assertEqual(p["future"]["status"], "planned-only")
        self.assertEqual(p["future"]["technologies"], [])
        self.assertEqual(p["future"]["roles"], [{"role":"service","kind":"functional","classification":"planned",
                         "evidence":None,"goal":{"component":"future","role":"service"}}])
        self.assertEqual(p["app"]["status"], "mixed")
        self.assertEqual({x["classification"] for x in p["app"]["roles"] if x["role"] == "cli"},
                         {"planned", "inferred"})
        self.assertEqual(r["goals"], goals)
        self.assertNotIn("planned service", json.dumps(r["component_intelligence"]))


class T05Relationships(ArchitectureFixture):
    def test_static_containment_and_shared_index(self):
        self.commit({"a/package.json": '{"dependencies":{"react":"1"}}',
                     "a/child/package.json": '{"dependencies":{"react":"2"}}',
                     "ab/package.json": '{"dependencies":{"react":"3"}}'})
        s = self.arch()
        edges = {(r["parent"], r["child"]) for r in s["relationships"] if r["kind"] == "path-containment"}
        self.assertEqual(edges, {("a", "a/child")})
        shared = next(x for x in s["shared_technologies"] if x["technology_id"] == "npm:react")
        self.assertEqual({a["component"] for a in shared["associations"]}, {"a", "a/child", "ab"})
        self.assertEqual(len(shared["associations"]), 3)
        self.assertTrue(all(r["kind"] in {"technology-association", "role-association", "path-containment"}
                            for r in s["relationships"]))
        self.assertTrue(all(not p["runtime_verified"] for p in s["components"]))


class T06Evidence(ArchitectureFixture):
    def test_exact_binding_and_invalid_association(self):
        ref = self.commit({"app/pyproject.toml": '[project]\ndependencies=["unknown>=1"]\n',
                           "app/main.py": "pass\n", "app/vendor/skip.py": "pass\n",
                           "app/dist/generated.js": "x\n", "app/unsafe&name.py": "pass\n"})
        r = self.registry(ref)
        s = r["component_intelligence"]
        for ev in ci.architecture_evidence(s):
            self.assertEqual(ev["source_commit"], ref)
            self.assertEqual(ev["blob"], self.git("rev-parse", ref + ":" + ev["path"]))
            self.assertEqual(r["evidence"][ev["path"]]["blob"], ev["blob"])
            self.assertNotIn("vendor/", ev["path"])
            self.assertNotIn("dist/", ev["path"])
            self.assertNotIn("&", ev["path"])
        self.assertIsNone(self.associations(s)["app", "pypi:unknown", "direct"]["category"])
        self.assertTrue(any("unresolved" in d["code"] for d in s["diagnostics"]))
        groups, entries, components, data = self.raw_inputs(ref)
        row = next(x for x in data["technologies"] if x["technology_id"] == "pypi:unknown")
        row["evidence"][0]["blob"] = "0"*40
        invalid = ci.map_components(ref, groups, entries, components, data, [])
        self.assertNotIn(("app", "pypi:unknown", "direct"), self.associations(invalid))
        self.assertTrue(any(d["code"] == "invalid-technology-binding" for d in invalid["diagnostics"]))
        self.assertEqual(invalid["coverage"]["status"], "partial")

    def test_unknown_relationships_never_become_runtime_claims(self):
        self.commit({"a/package.json": '{"dependencies":{"react":"1"}}',
                     "b/package.json": '{"dependencies":{"react":"1","express":"1"}}'})
        s = self.arch()
        for p in s["components"]:
            self.assertFalse(p["runtime_verified"])
            self.assertTrue(all(not t["runtime_verified"] for t in p["technologies"]))
        self.assertFalse(any("dependency" in r["kind"] or "communication" in r["kind"]
                             for r in s["relationships"]))
        self.assertTrue(any("no runtime dependency" in x for x in s["limitations"]))


class T07Limits(ArchitectureFixture):
    def test_malformed_and_caps_without_inherited_corruption(self):
        self.commit({"a/package.json":"{", "b/package.json":'{"dependencies":{"react":"1"}}',
                     "c/package.json":'{"dependencies":{"vue":"1"}}',
                     "d/pyproject.toml":'[project]\ndependencies=["bad @ https://secret@example.invalid/a"]\n'})
        normal = self.registry()
        with patch.object(ci, "MAX_COMPONENTS", 2), patch.object(ci, "MAX_ASSOCIATIONS", 5), patch.object(ci, "MAX_DIAGNOSTICS", 2):
            capped = self.registry()
        for key in normal:
            if key not in {"component_intelligence", "evidence"}:
                self.assertEqual(capped[key], normal[key])
        s = capped["component_intelligence"]
        self.assertLessEqual(len(s["components"]), 2)
        self.assertLessEqual(s["coverage"]["association_units"], 5)
        self.assertLessEqual(len(s["diagnostics"]), 2)
        self.assertTrue(s["coverage"]["limited"])
        self.assertEqual(s["coverage"]["status"], "partial")
        self.assertTrue(any(d["code"] == "architecture-output-limit" for d in s["diagnostics"]))
        self.assertTrue(any(d["code"] == "discovery-invalid-manifest"
                            for d in normal["component_intelligence"]["diagnostics"]))
        self.assertNotIn("secret@example", json.dumps(normal["component_intelligence"]))
        for edge in s["relationships"]:
            if "association" in edge:
                a = edge["association"]
                self.assertIn((a["component"], a["technology_id"], a["dependency_scope"]), self.associations(s))

    def test_mapping_no_execution_or_network(self):
        ref = self.commit({"pyproject.toml": "[project]\n",
                           "a.py": "raise RuntimeError('target execution forbidden')\n"})
        inputs = self.raw_inputs(ref)
        with patch("subprocess.Popen", side_effect=AssertionError("process not allowed")), \
             patch("socket.socket", side_effect=AssertionError("network not allowed")):
            one = ci.map_components(ref, *inputs, [])
            two = ci.map_components(ref, *inputs, [])
        self.assertEqual(one, two)
        self.assertTrue(all(not p["runtime_verified"] for p in one["components"]))


class T08Compatibility(ArchitectureFixture):
    def test_real_previous_version_comparison_and_approvals(self):
        ref = self.commit({"package.json": '{"bin":"main.js","dependencies":{"react":"1"}}',
                           "main.js":"console.log(1)\n"})
        raw = subprocess.check_output(["git", "-C", str(ROOT), "show", BASE+":tools/stack.py"])
        oldmod = types.ModuleType("reviewed_v0032")
        exec(compile(raw, "reviewed_v0032.py", "exec"), oldmod.__dict__)
        approval = [{"component":".","role":"cli","language":"JavaScript","action":"keep","reason":"owner choice"}]
        old = oldmod.build_registry(self.repo, ref, "fixture", None, {}, approval)
        new = self.registry(ref, previous=old)
        for key in ("inventory", "components", "technology_discovery", "recommendations", "approved_decisions", "goals", "catalog"):
            self.assertEqual(new[key], old[key], key)
        self.assertEqual(new["approved_decisions"][0]["status"], "current")
        self.assertEqual(new["template_version"], "v0.0.3")
        self.assertEqual(new["package_version"], "v0.0.3.4")
        self.assertEqual(self.registry(ref, previous=new)["approved_decisions"], old["approved_decisions"])
        later = self.commit({"package.json": '{"bin":{"app":"main.js"},"dependencies":{"react":"1"}}'})
        self.assertEqual(self.registry(later, previous=new)["approved_decisions"][0]["status"], "review-needed")


class T09Outputs(ArchitectureFixture):
    def test_additive_schema_report_and_receipt(self):
        ref = self.commit({"app/package.json": '{"dependencies":{"react":"1","unknown":"1"}}',
                           "app/a.js":"x\n", "README.md":"# fixture\n"})
        a, b = self.registry(ref), self.registry(ref)
        self.assertEqual(a, b)
        s = a["component_intelligence"]
        self.assertEqual(a["schema_version"], 3)
        self.assertEqual(s["schema_version"], 1)
        self.assertEqual(set(s), {"schema_version","components","relationships","shared_technologies",
                                 "diagnostics","coverage","limitations"})
        for p in s["components"]:
            self.assertEqual(set(p), {"path","inherited_component","root_fallback","boundary_basis",
                                      "status","roles","technologies","runtime_verified"})
        out1, out2 = self.root/"a", self.root/"b"
        stack.write_reports(a, out1, BASE)
        stack.write_reports(b, out2, BASE)
        for name in ("REPORT.md","code-stack.json","receipt.json"):
            self.assertEqual((out1/name).read_bytes(), (out2/name).read_bytes())
        report = (out1/"REPORT.md").read_text(encoding="utf-8")
        self.assertIn("## Component intelligence", report)
        for p in s["components"]:
            self.assertIn("### Component " + stack.safe(p["path"]), report)
            self.assertIn("- Status: " + stack.safe(p["status"]) + "; root fallback: " + stack.safe(p["root_fallback"]), report)
            for item in p["boundary_basis"]:
                self.assertIn("- Boundary: "+stack.safe(item["kind"]), report)
            for item in p["roles"]:
                self.assertIn("- Role: "+stack.safe(item["role"])+" · "+stack.safe(item["kind"])+" · "+stack.safe(item["classification"]), report)
            for item in p["technologies"]:
                scope = item["dependency_scope"] if item["dependency_scope"] is not None else "not specified"
                category = item["category"] if item["category"] is not None else "not specified"
                self.assertIn("- Technology: "+stack.safe(item["technology_id"])+" · scope "+stack.safe(scope)+" · category "+stack.safe(category)+" · "+stack.safe(item["responsibility"]), report)
        for ev in ci.architecture_evidence(s):
            self.assertIn(stack.safe(ev["path"])+" · "+stack.safe(ev["locator"])+" · blob "+stack.safe(ev["blob"])+" · source "+stack.safe(ev["source_commit"]), report)
        for edge in s["relationships"]:
            self.assertIn("- "+stack.safe(edge["kind"])+": ", report)
        for item in s["diagnostics"]:
            self.assertIn("- "+stack.safe(item["code"])+" · ", report)
        self.assertIn("Coverage: "+stack.safe(s["coverage"]["status"]), report)
        self.assertIn("- Association units: "+str(s["coverage"]["association_units"]), report)
        receipt = json.loads((out1/"receipt.json").read_bytes())
        self.assertEqual(receipt["source_commit"], ref)
        self.assertEqual(receipt["package_version"], "v0.0.3.4")
        self.assertFalse(receipt["runtime_validated"])
        self.assertEqual(receipt["external_links_fetched"], 0)
        for name, sha in receipt["outputs_sha256"].items():
            self.assertEqual(hashlib.sha256((out1/name).read_bytes()).hexdigest(), sha)


class T01BoundaryRework(ArchitectureFixture):
    def test_planned_root_is_not_observed_fallback(self):
        self.commit({"app/package.json": "{}", "app/main.js": "x\n"})
        goals = [{"component": ".", "role": "service", "need": "planned root service"}]
        root = self.profiles(self.arch(goals=goals))["."]
        self.assertEqual(root["status"], "planned-only")
        self.assertTrue(root["inherited_component"])
        self.assertFalse(root["root_fallback"])
        self.assertFalse(root["technologies"])
        self.assertTrue(all(b["kind"] == "goal" for b in root["boundary_basis"]))
        self.commit({"main.py": "pass\n"})
        root = self.profiles(self.arch(goals=goals))["."]
        self.assertEqual(root["status"], "mixed")
        self.assertTrue(root["root_fallback"])
        self.commit({"pyproject.toml": "[project]\n"})
        root = self.profiles(self.arch(goals=goals))["."]
        self.assertEqual(root["status"], "mixed")
        self.assertFalse(root["root_fallback"])

    def test_unsafe_first_sample_recovers_retained_safe_source_boundary(self):
        ref = self.commit({"a&unsafe.py": "pass\n", "z.py": "pass\n",
                           "vendor/skip.py": "pass\n", "dist/skip.py": "pass\n"})
        result = self.registry(ref)
        inherited = next(p for p in result["components"] if p["path"] == ".")
        self.assertEqual(inherited["language_samples"]["Python"], "a&unsafe.py")
        root = self.profiles(result["component_intelligence"])["."]
        self.assertEqual(root["status"], "observed")
        self.assertTrue(root["root_fallback"])
        boundary = [b for b in root["boundary_basis"] if b["kind"] == "source-backed"]
        self.assertEqual(len(boundary), 1)
        evidence = boundary[0]["evidence"]
        self.assertEqual(evidence["path"], "z.py")
        self.assertEqual(evidence["source_commit"], ref)
        self.assertEqual(evidence["blob"], self.git("rev-parse", ref + ":z.py"))
        self.assertEqual(evidence["classification"], "observed")
        self.assertEqual(evidence["locator"], "inherited-languages")
        self.assertTrue(any(evidence == ev for t in root["technologies"] for ev in t["evidence"]))
        self.assertNotIn("a&unsafe.py", json.dumps(root))
        self.assertEqual(result, self.registry(ref))
        # Only retained, valid evidence is eligible; exhaustion stays explicit.
        with patch.object(ci, "MAX_ASSOCIATIONS", 4):
            capped = self.registry(ref)["component_intelligence"]
        self.assertLessEqual(capped["coverage"]["association_units"], 4)
        self.assertTrue(capped["coverage"]["limited"])
        self.assertEqual(capped["coverage"]["status"], "partial")
        self.assertFalse(any(b["kind"] == "source-backed"
                             for p in capped["components"] for b in p["boundary_basis"]))
