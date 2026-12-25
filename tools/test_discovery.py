"""Pinned-source discovery acceptance tests (CS-ATD-002 r1)."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

import stack

ROOT = Path(__file__).resolve().parents[1]
BASE = "da61fb92b41f024481b739709757954bdd56ded1"
CATEGORIES = {"programming_language", "framework", "runtime", "library",
              "database", "application_engine", "data_format", "build_system",
              "communication_protocol", "development_tooling", "deployment_technology"}


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "target"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Code Stack Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args]).decode().strip()

    def commit(self, files):
        for name, value in files.items():
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(value if isinstance(value, bytes) else value.encode())
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def review(self, ref="HEAD", previous=None, approvals=None):
        return stack.build_registry(self.repo, ref, "fixture", None, previous or {}, approvals or [])

    def section(self, ref="HEAD"):
        result = self.review(ref)
        self.assertIn("technology_discovery", result, "additive technology discovery missing")
        return result["technology_discovery"]

    def tech(self, section, identity):
        return [r for r in section["technologies"] if r["technology_id"] == identity]

    def one(self, section, identity, scope=None):
        rows = [r for r in self.tech(section, identity) if r["dependency_scope"] == scope]
        self.assertEqual(len(rows), 1, (identity, scope, rows))
        return rows[0]

    def diagnostic(self, section, code, path):
        self.assertTrue(any(d["code"] == code and d["path"] == path for d in section["diagnostics"]),
                        (code, path, section["diagnostics"]))

    def legacy(self):
        # Execute only the known reviewed product baseline, never fixture source.
        raw = subprocess.check_output(["git", "-C", str(ROOT), "show", BASE+":tools/stack.py"])
        mod = types.ModuleType("reviewed_legacy_stack")
        exec(compile(raw, "reviewed_legacy_stack.py", "exec"), mod.__dict__)
        return mod


class T01Inventory(Fixture):
    def test_inherited_inventory_categories_and_normalized_identity(self):
        rev = self.commit({"a.py":"pass\n", "README.md":"# fixture\n",
            "pyproject.toml":'[project]\ndependencies=["Fast_API>=1", "fast-api>=1", "Requests==2.0"]\n',
            "package.json":'{"dependencies":{"fast-api":"1.0"}}',
            "Cargo.toml":'[dependencies]\nfast-api="1.0"\n'})
        result = self.review(rev)
        old = self.legacy().build_registry(self.repo, rev, "fixture", None, {}, [])
        self.assertEqual(result["inventory"], old["inventory"])
        section = self.section(rev)
        self.assertEqual(section["schema_version"], 1)
        self.assertEqual({c["category"] for c in section["coverage"]}, CATEGORIES)
        self.assertEqual({c["category"] for c in section["coverage"] if c["status"]=="reserved"},
                         {"database","communication_protocol"})
        self.assertEqual(len(self.tech(section,"pypi:fast-api")),1)
        self.assertEqual(len(self.tech(section,"npm:fast-api")),1)
        self.assertEqual(len(self.tech(section,"cargo:fast-api")),1)
        self.assertEqual(self.one(section,"language:python")["category"],"programming_language")
        self.assertEqual(self.one(section,"format:markdown")["category"],"data_format")

    def test_component_associations_and_order(self):
        a = self.commit({"a/pyproject.toml":'[project]\ndependencies=["requests>=2","fastapi>=1"]\n',
                         "b/pyproject.toml":'[project]\ndependencies=["requests>=2"]\n'})
        first = self.section(a)
        b = self.commit({"a/pyproject.toml":'[project]\ndependencies=["fastapi>=1","requests>=2"]\n'})
        second = self.section(b)
        def keys(s):
            return [(r["technology_id"],r["component"],r["dependency_scope"]) for r in s["technologies"]]
        self.assertEqual(keys(first),keys(second))
        self.assertEqual({r["component"] for r in self.tech(second,"pypi:requests")},{"a","b"})


class T02Python(Fixture):
    def test_direct_optional_and_unsupported(self):
        self.commit({"pyproject.toml":'''[project]
requires-python=">=3.11"
dependencies=["FastAPI>=0.100", "requests[security]>=2", "unknown_pkg==1.0", "bad @ https://token@example.invalid/a", "conditional; python_version > '3'"]
[project.optional-dependencies]
test=["pytest>=7"]
[build-system]
build-backend="setuptools.build_meta"
'''})
        s=self.section()
        self.assertEqual(self.one(s,"pypi:fastapi","direct")["category"],"framework")
        self.assertEqual(self.one(s,"pypi:requests","direct")["evidence"][0]["declared_constraint"],">=2")
        self.assertIsNone(self.one(s,"pypi:unknown-pkg","direct")["category"])
        self.assertEqual(self.one(s,"pypi:pytest","optional:test")["category"],"development_tooling")
        self.assertEqual(self.one(s,"runtime:python")["evidence"][0]["declared_constraint"],">=3.11")
        self.assertTrue(self.tech(s,"build:setuptools.build_meta"))
        self.assertFalse(self.tech(s,"pypi:bad"))
        self.diagnostic(s,"unsupported-dependency","pyproject.toml")
        self.assertTrue(all(not r["runtime_verified"] and r["installed_version"] is None for r in s["technologies"]))


class T03JavaScript(Fixture):
    def test_scoped_sections_versions_and_unsupported(self):
        self.commit({"package.json":json.dumps({"dependencies":{"react":"^19.0","@scope/name":"~1.2","bad":"git+https://secret@example.invalid/a"},
            "devDependencies":{"react":"^18.0"},"optionalDependencies":{"react":"*"},"peerDependencies":{"react":">=18 <20"},
            "engines":{"node":">=20"},"packageManager":"pnpm@9.1.0"})})
        s=self.section()
        self.assertEqual({r["dependency_scope"] for r in self.tech(s,"npm:react")},
                         {"production","development","optional","peer"})
        self.assertEqual(self.one(s,"npm:@scope/name","production")["evidence"][0]["declared_constraint"],"~1.2")
        self.assertTrue(self.tech(s,"runtime:node"))
        self.assertTrue(self.tech(s,"build:pnpm"))
        self.assertFalse(self.tech(s,"npm:bad"))
        self.diagnostic(s,"unsupported-dependency","package.json")


class T04Rust(Fixture):
    def test_tables_and_unsupported(self):
        self.commit({"Cargo.toml":'''[package]
rust-version="1.80"
[dependencies]
serde={version="1.0",features=["derive"]}
bad={git="https://secret@example.invalid/a"}
shared={workspace=true}
[dev-dependencies]
serde="1.0"
[build-dependencies]
cc="1.0"
[target.'cfg(unix)'.dependencies]
ignored="1"
'''})
        s=self.section()
        self.assertEqual({r["dependency_scope"] for r in self.tech(s,"cargo:serde")},{"normal","development"})
        self.assertEqual(self.one(s,"cargo:cc","build")["evidence"][0]["declared_constraint"],"1.0")
        self.assertTrue(self.tech(s,"runtime:rust"))
        self.assertTrue(self.tech(s,"build:cargo"))
        self.assertFalse(self.tech(s,"cargo:bad"))
        self.assertFalse(self.tech(s,"cargo:shared"))
        self.assertFalse(self.tech(s,"cargo:ignored"))
        self.diagnostic(s,"unsupported-dependency","Cargo.toml")
        self.diagnostic(s,"unsupported-manifest-form","Cargo.toml")


class T05Go(Fixture):
    def test_direct_requirements_only(self):
        self.commit({"go.mod":"""module example.org/app
go 1.24
require example.org/one v1.2.3
require (
 example.org/two v0.1.0
 example.org/indirect v1.0.0 // indirect
)
replace (
 example.org/one => ../local
)
""","go.work":"go 1.24\n"})
        s=self.section()
        self.assertEqual(self.one(s,"go:example.org/one","direct")["evidence"][0]["declared_constraint"],"v1.2.3")
        self.assertTrue(self.tech(s,"go:example.org/two"))
        self.assertFalse(self.tech(s,"go:example.org/indirect"))
        self.assertTrue(self.tech(s,"runtime:go"))
        self.diagnostic(s,"unsupported-manifest-form","go.mod")
        self.diagnostic(s,"unsupported-manifest-form","go.work")


class T06Evidence(Fixture):
    def test_pinned_evidence_conflicts_ownership_and_engines(self):
        rev=self.commit({"pyproject.toml":'[project]\ndependencies=["requests>=2","requests<2"]\n',
            "worker.py":"import bpy\nraise RuntimeError('must not execute')\n",
            "project.godot":"[application]\n","unity/ProjectSettings/ProjectVersion.txt":"m_EditorVersion: 6\n",
            "unity/Packages/manifest.json":"{}","Dockerfile":"FROM scratch\n",
            ".github/workflows/test.yml":"jobs: {}\n","package-lock.json":"{}",
            "vendor/package.json":'{"dependencies":{"bad":"1"}}',
            "dist/go.mod":"require example.org/bad v1.0.0\n"})
        # Create a symlink-shaped committed blob and a gitlink without OS symlink privileges.
        oid=self.git("rev-parse",rev+":worker.py")
        self.git("update-index","--add","--cacheinfo",f"120000,{oid},symlink/package.json")
        self.git("update-index","--add","--cacheinfo",f"160000,{rev},submodule")
        self.git("commit","-qm","nonregular entries")
        rev=self.git("rev-parse","HEAD")
        (self.repo/"pyproject.toml").write_text('[project]\ndependencies=["evil"]\n')
        (self.repo/"untracked.py").write_text("pass\n")
        result=self.review(rev)
        s=result["technology_discovery"]
        for row in s["technologies"]:
            self.assertFalse(row["runtime_verified"])
            for e in row["evidence"]:
                self.assertEqual(e["source_commit"],rev)
                self.assertEqual(e["blob"],self.git("rev-parse",rev+":"+e["path"]))
                self.assertEqual(result["evidence"][e["path"]]["blob"],e["blob"])
                self.assertFalse(e["path"].startswith(("vendor/","dist/","symlink/")))
        self.assertEqual({e["declared_constraint"] for e in self.one(s,"pypi:requests","direct")["evidence"]},{">=2","<2"})
        self.diagnostic(s,"conflicting-observations","pyproject.toml")
        self.assertEqual(self.one(s,"engine:blender")["evidence"][0]["classification"],"inferred")
        self.assertEqual(self.one(s,"engine:godot")["evidence"][0]["classification"],"observed")
        self.assertEqual(len(self.one(s,"engine:unity")["evidence"]),2)
        self.assertEqual(self.one(s,"pypi:requests","direct")["evidence"][0]["classification"],"declared")
        self.assertTrue(self.tech(s,"deployment:docker"))
        self.assertTrue(self.tech(s,"tool:github-actions"))
        self.assertFalse(self.tech(s,"pypi:evil"))
        self.assertFalse(self.tech(s,"npm:bad"))
        self.assertFalse(self.tech(s,"go:example.org/bad"))

    def test_exact_unity_marker_segments(self):
        self.commit({"NotProjectSettings/ProjectVersion.txt":"version",
                     "NotPackages/manifest.json":"{}", "README.md":"# No app"})
        self.assertFalse(self.tech(self.section(),"engine:unity"))

    def test_missing_markers_do_not_create_engines(self):
        self.commit({"README.md":"# No application\n","ProjectSettings/ProjectVersion.txt":"version"})
        s=self.section()
        self.assertFalse(any(r["category"] in {"application_engine","database","communication_protocol"} for r in s["technologies"]))
        self.diagnostic(s,"incomplete-engine-marker","ProjectSettings/ProjectVersion.txt")


class T07Safety(Fixture):
    def test_malformed_size_depth_and_secret_redaction(self):
        self.commit({"bad/package.json":b"\xff", "duplicate/package.json":'{"dependencies":{"a":"1","a":"2"}}',
            "big/package.json":" "* (256*1024+1), "broken/pyproject.toml":"[bad",
            "deep/package.json":'{"x":'+ "["*70+"0"+"]"*70+"}",
            "safe/package.json":'{"dependencies":{"secret":"https://PRIVATE_TOKEN@example.invalid/x","ok":"1.2"}}'})
        s=self.section()
        for p in ["bad/package.json","duplicate/package.json","broken/pyproject.toml"]:
            self.diagnostic(s,"invalid-manifest",p)
        self.diagnostic(s,"manifest-size-limit","big/package.json")
        self.diagnostic(s,"manifest-structure-limit","deep/package.json")
        self.diagnostic(s,"unsupported-dependency","safe/package.json")
        self.assertNotIn("PRIVATE_TOKEN",json.dumps(s))
        self.assertTrue(self.tech(s,"npm:ok"))
        self.assertFalse(self.tech(s,"npm:secret"))

    def test_oversized_runtime_constraint_not_emitted(self):
        self.commit({"go.mod":"module example.org/app\ngo "+"1"*200+".2\n"})
        s=self.section()
        self.assertFalse(self.tech(s,"runtime:go"))
        self.diagnostic(s,"unsupported-runtime-constraint","go.mod")

    def test_only_git_read_commands_and_no_network_or_target_execution(self):
        rev=self.commit({"package.json":'{"scripts":{"install":"not-a-command"},"dependencies":{"react":"1"}}',
                         "setup.py":"raise RuntimeError('do not run')\n"})
        real=subprocess.check_output
        allowed={"rev-parse","config","cat-file","ls-tree","grep","diff"}
        def guarded(args,*a,**kw):
            self.assertEqual(args[0],"git")
            self.assertIn(args[3],allowed)
            return real(args,*a,**kw)
        with patch("subprocess.check_output",side_effect=guarded), \
             patch("subprocess.run",wraps=subprocess.run) as runner, \
             patch("socket.create_connection",side_effect=AssertionError("network")):
            s=self.section(rev)
            self.assertTrue(self.tech(s,"npm:react"))
            for call in runner.call_args_list:
                self.assertEqual(call.args[0][0],"git")


class T08Compatibility(Fixture):
    def test_real_legacy_registry_and_decisions(self):
        rev=self.commit({"package.json":'{"bin":"main.js","dependencies":{"react":"1"}}',
                         "main.js":"console.log('first')\n"})
        legacy=self.legacy()
        approval=[{"component":".","role":"cli","language":"JavaScript","action":"keep","reason":"owner choice"}]
        old=legacy.build_registry(self.repo,rev,"fixture",None,{},approval)
        new=self.review(rev,old)
        for key in ("inventory","components","recommendations","approved_decisions"):
            self.assertEqual(old[key],new[key])
        self.assertEqual(new["approved_decisions"][0]["status"],"current")
        self.assertTrue(self.section(rev)["technologies"])
        self.assertEqual(new["refresh"]["recommendations_for_review"],[])
        self.assertEqual(self.review(rev,new)["approved_decisions"],old["approved_decisions"])
        self.assertEqual(self.review(rev)["approved_decisions"],[])
        later=self.commit({"package.json":'{"bin":{"app":"main.js"},"dependencies":{"react":"1"}}'})
        self.assertEqual(self.review(later,new)["approved_decisions"][0]["status"],"review-needed")
        self.git("rm","-q","package.json","main.js")
        self.git("commit","-qm","remove component")
        self.assertEqual(self.review(previous=new)["approved_decisions"][0]["status"],"component-or-candidate-missing")


class T09Outputs(Fixture):
    def test_deterministic_output_rendering_and_receipt(self):
        rev=self.commit({"package.json":'{"dependencies":{"react":"^19.0","unknown":"1"}}',"main.js":"x\n"})
        result=self.review(rev)
        second=self.review(rev)
        self.assertEqual(result,second)
        self.assertEqual(result["package_version"],"v0.0.3.4")
        self.assertEqual(result["template_version"],"v0.0.3")
        a,b=self.root/"a",self.root/"b"
        stack.write_reports(result,a,BASE)
        stack.write_reports(second,b,BASE)
        for name in ("REPORT.md","code-stack.json","receipt.json"):
            self.assertEqual((a/name).read_bytes(),(b/name).read_bytes())
        report=(a/"REPORT.md").read_text(encoding="utf-8")
        self.assertIn("Technology discovery",report)
        for row in result["technology_discovery"]["technologies"]:
            evidence = "; ".join(stack.safe(e["classification"]) + " · " + stack.safe(e["path"]) + " · " + stack.safe(e["locator"]) + (" · constraint " + stack.safe(e["declared_constraint"]) if e["declared_constraint"] is not None else "") for e in row["evidence"])
            line = "| " + " | ".join([stack.safe(row["technology_id"]), stack.safe(row["category"] or "unknown"), stack.safe(row["component"]), stack.safe(row["dependency_scope"] or "not applicable"), evidence]) + " |"
            self.assertIn(line,report.splitlines())
        for c in result["technology_discovery"]["coverage"]:
            self.assertIn("- "+stack.safe(c["category"])+" · "+stack.safe(c["status"])+" · "+stack.safe(", ".join(c["detectors"]) or "no detector"),report.splitlines())
        for d in result["technology_discovery"]["diagnostics"]:
            self.assertIn(stack.safe(d["code"]),report)
        receipt=json.loads((a/"receipt.json").read_bytes())
        self.assertEqual(receipt["source_commit"],rev)
        self.assertEqual(receipt["template_commit"],BASE)
        self.assertEqual(receipt["package_version"],"v0.0.3.4")
        for name,sha in receipt["outputs_sha256"].items():
            self.assertEqual(hashlib.sha256((a/name).read_bytes()).hexdigest(),sha)
            self.assertNotEqual(hashlib.sha256((a/name).read_bytes()+b"x").hexdigest(),sha)


if __name__=="__main__":
    unittest.main()
