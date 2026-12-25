"""Internal observation, workspace and lifecycle metadata publisher for an explicitly authorized bare Git store.

No network, live GitHub write, force-push or native lifecycle ref operation.
An approval reference records a caller claim; it does not authenticate authority.
"""
from pathlib import Path
import os
import subprocess
import tempfile
import arch_core as core

REF = "refs/heads/A.R.C.H"
VIEW_PATHS = frozenset(("views/branch-index.json", "views/workspace-index.json",
                        "views/REPOSITORY-OVERVIEW.md", "views/WORKSPACE.md"))

def _require_recording_time(recorded_at):
    """Bound new persisted recording times to the execution clock, not occurrence claims."""
    core.require(core.instant(recorded_at) <= core.instant(core.now()), "future operation recording time")


def load_tree(files):
    core.require(isinstance(files, dict) and all(isinstance(p, str) and isinstance(v, str) for p, v in files.items()), "invalid tree")
    core.require(core.PACKAGE_PATHS <= set(files), "package incomplete")
    core.require(core.git_blob_sha(files["LICENSE"]) == core.LICENSE_BLOB, "license mismatch")
    core.require(all(files[p] == v for p, v in core.schema_documents().items()), "schema mismatch")
    for name in ("arch_core.py", "arch_storage.py"):
        core.require(files["tools/" + name] == Path(__file__).with_name(name).read_text(encoding="utf-8"), "running source differs from installed source")
    state = {}
    for path, content in files.items():
        if path in core.PACKAGE_PATHS or path in VIEW_PATHS:
            continue
        core.schema_name(path)
        state[path] = core.strict_json(content)
    core.validate(state)
    return state

class BareGitStore:
    """Explicit bare SHA-1 repository only. No worktree or remote mutation."""
    def __init__(self, directory, *, timeout_seconds=30, max_output_bytes=64*1024*1024,
                 max_tree_bytes=128*1024*1024, max_tree_entries=20000):
        core.require(type(timeout_seconds) in (int,float) and 0<timeout_seconds<=600 and
                     all(type(v) is int and v>0 for v in (max_output_bytes,max_tree_bytes,max_tree_entries)),
                     "invalid Git resource limits")
        self.timeout_seconds=timeout_seconds
        self.max_output_bytes=max_output_bytes
        self.max_tree_bytes=max_tree_bytes
        self.max_tree_entries=max_tree_entries
        self.directory = Path(directory).resolve(strict=True)
        core.require(self.git("rev-parse", "--is-bare-repository").strip() == b"true", "bare repository required")
        core.require(self.git("rev-parse", "--show-object-format").strip() == b"sha1", "SHA-1 repository required")
        core.require(Path(os.fsdecode(self.git("rev-parse", "--absolute-git-dir").strip())).resolve() == self.directory, "repository path mismatch")

    def git(self, *args, data=None, index=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1",
                   GIT_AUTHOR_NAME="A.R.C.H", GIT_AUTHOR_EMAIL="arch@example.invalid",
                   GIT_COMMITTER_NAME="A.R.C.H", GIT_COMMITTER_EMAIL="arch@example.invalid")
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                result = subprocess.run(["git", "--git-dir=" + str(self.directory), "-c", "core.hooksPath=" + os.devnull, *args],
                                        input=data, stdout=stdout, stderr=stderr, env=env, timeout=self.timeout_seconds)
            except subprocess.TimeoutExpired:
                raise ValueError("Git command timed out; inspect actual state before retry") from None
            core.require(stdout.tell()<=self.max_output_bytes and stderr.tell()<=self.max_output_bytes,
                         "Git command output bound reached")
            if result.returncode:
                raise subprocess.CalledProcessError(result.returncode,["git",args[0]])
            stdout.seek(0)
            return stdout.read(self.max_output_bytes+1)

    def reject_symbolic_canonical(self):
        try:
            self.git("symbolic-ref", "--quiet", REF)
        except subprocess.CalledProcessError as error:
            core.require(error.returncode == 1, "canonical ref identity unavailable")
            return
        raise ValueError("canonical ref must not be symbolic")

    def head(self):
        self.reject_symbolic_canonical()
        return self.git("show-ref", "--verify", "--hash", REF).decode("ascii").strip()

    def default_ref(self):
        return self.git("symbolic-ref", "HEAD").decode("utf-8").strip()

    def tree(self, commit):
        core.require(core.sha(commit), "invalid commit")
        entries={}
        total=0
        for item in self.git("ls-tree","-l","-r","-z","--full-tree",commit).split(b"\0"):
            if not item:
                continue
            meta,name=item.split(b"\t",1)
            mode,kind,blob,size_text=meta.decode("ascii").split()
            path=name.decode("utf-8")
            core.require(mode=="100644" and kind=="blob" and core.sha(blob) and path not in entries,
                         "unsupported tree entry")
            size=int(size_text)
            core.require(len(entries)<self.max_tree_entries and 0<=size<=self.max_output_bytes and
                         total+size<=self.max_tree_bytes,"Git tree resource bound reached")
            total+=size
            entries[path]=(blob,size)
        # Bound batches by known blob sizes; validate every response header and
        # byte count. Avoid one subprocess per small canonical file.
        result={}
        batch=[]
        batch_size=0
        cap=min(self.max_output_bytes,8*1024*1024)
        def flush():
            if not batch:
                return
            raw=self.git("cat-file","--batch",data=("".join(blob+"\n" for _,blob,_ in batch)).encode("ascii"))
            cursor=0
            for path,blob,size in batch:
                end=raw.find(b"\n",cursor)
                core.require(end>=cursor and raw[cursor:end].decode("ascii").split()==[blob,"blob",str(size)],
                             "Git batch blob header mismatch")
                begin=end+1
                stop=begin+size
                core.require(stop<len(raw) and raw[stop:stop+1]==b"\n","Git batch blob size mismatch")
                result[path]=raw[begin:stop].decode("utf-8")
                cursor=stop+1
            core.require(cursor==len(raw),"unexpected Git batch output")
            batch.clear()
        for path,(blob,size) in entries.items():
            cost=size+96
            if batch and batch_size+cost>cap:
                flush()
                batch_size=0
            if cost>cap:
                raw=self.git("cat-file","blob",blob)
                core.require(len(raw)==size,"Git blob size mismatch")
                result[path]=raw.decode("utf-8")
            else:
                batch.append((path,blob,size))
                batch_size+=cost
        flush()
        return result

    def create(self, files, expected_head):
        core.require(core.sha(expected_head), "expected head required")
        core.require(len(files)<=self.max_tree_entries and
                     sum(len(v.encode("utf-8")) for v in files.values())<=self.max_tree_bytes and
                     all(len(v.encode("utf-8"))<=self.max_output_bytes for v in files.values()),
                     "Git candidate resource bound reached")
        with tempfile.TemporaryDirectory() as directory:
            index = Path(directory) / "index"
            for name, content in sorted(files.items()):
                blob = self.git("hash-object", "-w", "--stdin", data=content.encode("utf-8")).decode("ascii").strip()
                self.git("update-index", "--add", "--cacheinfo", "100644", blob, name, index=index)
            tree = self.git("write-tree", index=index).decode("ascii").strip()
        commit = self.git("commit-tree", tree, "-p", expected_head, "-m", "A.R.C.H observation refresh").decode("ascii").strip()
        core.require(self.git("rev-list", "--parents", "-n", "1", commit).decode("ascii").split() == [commit, expected_head], "unexpected ancestry")
        return commit

    def compare_and_swap(self, expected_head, candidate):
        core.require(core.sha(expected_head) and core.sha(candidate), "invalid revision")
        core.require(self.git("rev-list", "--parents", "-n", "1", candidate).decode("ascii").split() == [candidate, expected_head], "nonlinear candidate rejected")
        # Atomic old-value comparison in Git, not a precheck followed by unconditional write.
        self.reject_symbolic_canonical()
        self.git("update-ref", "--no-deref", REF, candidate, expected_head)

def refresh_observation(store, *, expected_head, provider_id, repository, snapshot,
                        recorded_at, authorization, actor=None, verifier=None):
    """Supported manual observation; exact host attestation precedes publication."""
    return _publish_observation(store,expected_head=expected_head,provider_id=provider_id,
           repository=repository,snapshot=snapshot,recorded_at=recorded_at,authorization=authorization,
           actor=actor,verifier=verifier,operation="manual_observation")


def _publish_observation(store, *, expected_head, provider_id, repository, snapshot,
                         recorded_at, authorization, actor, verifier, operation, expected_inventory=None):
    core.require(isinstance(store,BareGitStore) and operation in ("manual_observation","automatic_observation"),
                 "unsupported observation publisher")
    _require_recording_time(recorded_at)
    core.require(core.sha(expected_head) and store.head()==expected_head,"stale canonical head")
    original=store.tree(expected_head)
    state=load_tree(original)
    before=inventory_heads(store)
    m=_bind_installed(state,before,provider_id,repository)
    core.require(expected_inventory is None or expected_inventory==before,"observation inventory drift")
    snapshot=core.deepcopy(snapshot)
    if "provenance" not in snapshot:
        snapshot=core.observation_provenance(source="git:bare",refs=snapshot["refs"],pages=snapshot["pages"],
                coverage=snapshot["coverage"],limitations=snapshot["limitations"],started_at=recorded_at,
                completed_at=recorded_at,permission_scope="authorized_visible",reference="isolated Git inventory")
    if snapshot["coverage"]=="complete":
        core.require(snapshot["refs"]==before["refs"],"complete snapshot differs from actual inventory")
    else:
        core.require(all(before["refs"].get(n)==t for n,t in snapshot["refs"].items()),"partial snapshot differs from actual inventory")
    staged=core.prepare_observation(state,snapshot,provider_id,expected_head,recorded_at)
    rows=[v for _,v in core.entries(staged,"branches/records/") if v["system_branch"] and v["presence"]=="present"]
    core.require(len(rows)==1,"canonical observation identity unavailable; bootstrap requires complete inventory")
    payload={"snapshot":snapshot,"inventory":before,"policy":state["config/policy.json"]}
    reference=core.require_authority(verifier,operation=operation,manifest=m,actor=actor,
              authorization=authorization,expected_head=expected_head,branch_id=rows[0]["id"],
              expected_tip=expected_head,recorded_at=recorded_at,payload=payload)
    core.require(inventory_heads(store)==before and store.head()==expected_head,"observation authority/readback drift")
    path=next(p for p in staged if p not in state and p.startswith("observations/runs/"))
    staged[path]["provenance"]["reference"] += "; authority: "+reference+"; actor: "+actor+"; request digest: "+core.library_digest(payload)
    for p,v in state.items():
        if not p.startswith("branches/records/"):
            core.require(staged.get(p)==v,"immutable state changed")
    candidate=_publish_operation_state(store,expected_head,before,state,staged,recorded_at)
    return {"status":"verified","repository":repository,"provider_id":provider_id,"previous_head":expected_head,
            "candidate":candidate,"authorization":authorization,"authority_reference":reference,"observation_path":path}


def _publish_legacy_metadata_tree(store, original, state, updated, expected, recorded_at, target):
    """Shared compatibility transaction for isolated, caller-authorized legacy primitives."""
    files={**{p:original[p] for p in core.PACKAGE_PATHS},**core.prepare_files(updated,expected,recorded_at)}
    for p,v in state.items():
        if updated.get(p)==v:
            files[p]=original[p]
    load_tree(files)
    candidate=store.create(files,expected)
    core.require(store.tree(candidate)==files,"candidate tree mismatch")
    if target is not None:
        _lifecycle_ref_readback(store,*target)
    try:
        if target is None:
            store.compare_and_swap(expected,candidate)
        else:
            _publish_lifecycle_transaction(store,expected,candidate,target[0],target[1])
    except subprocess.CalledProcessError as error:
        raise ValueError("publication rejected; read back and reconcile") from error
    core.require(store.head()==candidate and store.tree(candidate)==files,"publication outcome unresolved")
    if target is not None:
        try:
            _lifecycle_ref_readback(store,*target)
        except (ValueError,subprocess.CalledProcessError) as error:
            raise ValueError("publication outcome unresolved: target changed; reconcile without retry") from error
    return candidate


def _publish_workspace_decision_legacy(store, **decision):
    """Publish one independently authorized, append-only workspace decision.

    The caller establishes actual authority and evidence authenticity. The Git
    transaction protects the pinned canonical revision and, for participating
    decisions, the target project ref. This is not remote atomicity or authentication.
    """
    core.require(isinstance(store, BareGitStore), "unsupported store")
    _require_recording_time(decision["recorded_at"])
    expected_head = decision.get("expected_head")
    core.require(core.sha(expected_head) and store.head() == expected_head, "stale canonical head")
    original = store.tree(expected_head)
    state = load_tree(original)
    manifest = state["manifest.json"]
    core.require(store.default_ref() == "refs/heads/" + manifest["default_branch"], "default ref binding mismatch")
    updated = core.prepare_workspace_decision(state, **decision)
    target = None
    if decision['membership'] == 'Participating':
        record = state['branches/records/' + decision['branch_id'] + '.json']
        tip = decision['expected_tip']
        tree = store.git('rev-parse', tip + '^{tree}').decode('ascii').strip()
        _lifecycle_ref_readback(store, record['name'], tip, tree)
        target = (record['name'], tip, tree)
    additions = set(updated) - set(state)
    core.require(all(updated.get(p) == record for p, record in state.items()), "workspace decision changed existing canonical records")
    core.require(sum(p.startswith("workspace/memberships/") for p in additions) == 1 and
                 all(p.startswith(("workspace/memberships/", "workspace/scopes/")) for p in additions), "unexpected decision changes")
    candidate = _publish_legacy_metadata_tree(store, original, state, updated, expected_head, decision["recorded_at"], target)
    return {"status": "verified", "previous_head": expected_head, "candidate": candidate,
            "membership_path": next(p for p in additions if p.startswith("workspace/memberships/")),
            "authorization": decision["authorization"]}


def _lifecycle_ref_readback(store, name, tip, tree):
    core.branch_name(name)
    ref = "refs/heads/" + name
    try:
        store.git("symbolic-ref", "--quiet", ref)
    except subprocess.CalledProcessError as error:
        core.require(error.returncode == 1, "target ref identity unavailable")
    else:
        raise ValueError("target ref must not be symbolic")
    core.require(store.git("show-ref", "--verify", "--hash", ref).decode("ascii").strip() == tip,
                 "target tip changed")
    core.require(store.git("rev-parse", tip + "^{tree}").decode("ascii").strip() == tree,
                 "target tree mismatch")


def inspect_lifecycle_preflight(store, *, operation, **proposal):
    """Read exact local Git facts separately from recorded prerequisites; no writes."""
    core.require(isinstance(store, BareGitStore), "unsupported store")
    expected = proposal.get("expected_head")
    core.require(core.sha(expected) and store.head() == expected, "canonical revision drift")
    state = load_tree(store.tree(expected))
    result = core.lifecycle_preflight(state, operation=operation, **proposal)
    before = inventory_heads(store)
    m = state["manifest.json"]
    _bind_installed(state, before, m["provider_id"], m["repository"])
    result["host_readback"] = "blocked" if result["recorded_name"] is None else "not_established"
    if result["recorded_name"] is not None:
        try:
            _lifecycle_ref_readback(store, result["recorded_name"], proposal["expected_tip"], proposal["expected_tree"])
            if operation == "rename":
                core._rename_names(m, result["recorded_name"], proposal["destination"], before["refs"])
                lib = core.repository_library(state, expected, proposal["recorded_at"])
                obs = state[lib["observation_path"]]
                core.require(before["refs"] == {**obs["refs"], "A.R.C.H": expected}, "preflight inventory drift")
            core.require(store.head() == expected and inventory_heads(store) == before, "preflight inventory changed")
            result["host_readback"] = "local_ref_and_tree_verified"
        except (ValueError, subprocess.CalledProcessError, KeyError, TypeError):
            result["host_readback"] = "blocked"
            result["blockers"].append("exact local ref/tree or required inventory not established")
    if result["host_readback"] == "blocked":
        result["status"] = "blocked"
    return result


def _publish_lifecycle_transaction(store, expected, candidate, name, tip):
    """Lock/verify the project ref and compare-and-swap only the canonical ref."""
    core.branch_name(name)
    ref = "refs/heads/" + name
    core.require(ref != REF and core.sha(expected) and core.sha(candidate) and core.sha(tip), "invalid transaction target")
    core.require(store.git("rev-list", "--parents", "-n", "1", candidate).decode("ascii").split() == [candidate, expected], "nonlinear candidate rejected")
    store.reject_symbolic_canonical()
    # Ref names cannot contain whitespace or control characters after branch_name.
    commands = ("start\noption no-deref\nverify " + ref + " " + tip +
                "\noption no-deref\nupdate " + REF + " " + candidate + " " + expected +
                "\nprepare\ncommit\n")
    store.git("update-ref", "--stdin", data=commands.encode("utf-8"))

def _publish_lifecycle_decision_legacy(store, **decision):
    """Record one independently authorized lifecycle decision in an isolated bare Git store.

    No project ref is changed. Readback is required, and a concurrent project
    ref change makes the outcome unresolved rather than authorizing a retry.
    """
    core.require(isinstance(store, BareGitStore), "unsupported store")
    _require_recording_time(decision["recorded_at"])
    expected = decision.get("expected_head")
    core.require(core.sha(expected) and store.head() == expected, "stale canonical head")
    original = store.tree(expected)
    state = load_tree(original)
    manifest = state["manifest.json"]
    core.require(store.default_ref() == "refs/heads/" + manifest["default_branch"], "default ref binding mismatch")
    bid = decision.get("branch_id")
    core.require(core.ident(bid, "br"), "invalid branch ID")
    path = "branches/records/" + bid + ".json"
    core.require(path in state, "unknown branch")
    record = state[path]
    tip, tree = decision.get("expected_tip"), decision.get("expected_tree")
    core.require(core.sha(tip) and core.sha(tree), "invalid target revisions")
    # System branch metadata changes would move its own tip during publication.
    core.require(not record["system_branch"], "canonical system branch excluded from lifecycle publisher")
    _lifecycle_ref_readback(store, record["name"], tip, tree)
    updated = core.prepare_lifecycle_decision(state, **decision)
    additions = set(updated) - set(state)
    core.require(all(updated.get(p) == v for p,v in state.items() if p != path),
                 "unexpected canonical changes")
    core.require(all(updated[path][k] == v for k,v in record.items() if k not in core.CLASSIFICATION_FIELDS),
                 "observed branch facts changed")
    core.require(sum(p.startswith("history/events/") for p in additions) == 1
                 and sum(p.startswith("workspace/memberships/") for p in additions) == (1 if decision["kind"] == "retirement" else 0)
                 and all(p.startswith(("history/events/", "workspace/memberships/")) for p in additions),
                 "unexpected lifecycle additions")
    candidate = _publish_legacy_metadata_tree(store, original, state, updated, expected, decision["recorded_at"], (record["name"], tip, tree))
    return {"status": "verified", "previous_head": expected, "candidate": candidate,
            "event_path": next(p for p in additions if p.startswith("history/events/")),
            "preserved_tip": tip, "preserved_tree": tree, "authorization": decision["authorization"]}


def _receipt_compatibility_result(store, operation, result, decision):
    """Preserve legacy result fields without introducing an alternate host write."""
    state=load_tree(store.tree(result["candidate"]))
    request=state["operations/requests/"+result["request_id"]+".json"]
    output={**result,"previous_head":decision["expected_head"],"authorization":decision["authorization"],
            "authority_reference":request["authority_reference"]}
    if result["status"]!="verified":
        return output
    paths=[c["path"] for c in request["planned_changes"]]
    if operation=="workspace_decision":
        output["membership_path"]=next(p for p in paths if p.startswith("workspace/memberships/"))
    elif operation=="lifecycle_decision":
        output.update(event_path=next(p for p in paths if p.startswith("history/events/")),
                      preserved_tip=request["expected_tip"],preserved_tree=request["expected_tree"])
    elif operation in ("submit_report","review_report"):
        output["report_path"]=next(p for p in paths if p.startswith("reports/proposals/"))
    elif operation=="context_decision":
        output["context_path"]=next(p for p in paths if p.startswith("history/events/"))
    elif operation=="configure_observation":
        output["schedule_activated"]=False
    return output


def publish_workspace_decision(store, *, verifier=None, **decision):
    """Supported compatibility entry point; shared durable publication."""
    core.require(callable(verifier), "trusted verifier required for supported workspace publication")
    return _receipt_compatibility_result(store,"workspace_decision",
           publish_receipted_metadata(store,operation="workspace_decision",verifier=verifier,**decision),decision)


def publish_lifecycle_decision(store, *, verifier=None, **decision):
    """Supported compatibility entry point; shared durable publication."""
    core.require(callable(verifier), "trusted verifier required for supported lifecycle publication")
    return _receipt_compatibility_result(store,"lifecycle_decision",
           publish_receipted_metadata(store,operation="lifecycle_decision",verifier=verifier,**decision),decision)


def publish_report_record(store, *, review=False, verifier, **request):
    """Publish through the shared receipt-backed metadata path."""
    core.require(type(review) is bool,"invalid report review selector")
    operation="review_report" if review else "submit_report"
    return _receipt_compatibility_result(store,operation,
           publish_receipted_metadata(store,operation=operation,verifier=verifier,**request),request)


def collect_git_dependencies(store, state, *, source_head, branch_id, comparison_head, recorded_at,
                             max_files=500, max_bytes=262144, max_matches=1000):
    """Inspect one pinned tree and commit comparison, never execute repository files."""
    core.require(isinstance(store, BareGitStore) and core.sha(comparison_head), "invalid Git comparison")
    core.require(all(type(n) is int and 0 < n <= bound for n,bound in
                     ((max_files, 10000), (max_bytes, 1048576), (max_matches, 10000))), "invalid scan bounds")
    core.require(store.head() == source_head, "canonical revision drift")
    # Bind the supplied state to the actual pinned tree, not arbitrary input.
    core.require(core.json_text(load_tree(store.tree(source_head))) == core.json_text(state), "canonical input mismatch")
    row = core.inspect_library_record(state, source_head, recorded_at, branch_id)
    m = state["manifest.json"]
    matches, limitations = [], []
    try:
        count = int(store.git("rev-list", "--count", comparison_head + ".." + row["tip"]).decode().strip())
    except (subprocess.CalledProcessError, ValueError):
        count = None
        limitations.append("commit comparison unavailable")
    def category(path):
        lower = path.lower()
        if lower.startswith(".github/workflows/"):
            return "workflow_automation"
        if lower.startswith(("deploy/", "deployment/", "infra/")) or lower.endswith(("dockerfile", "docker-compose.yml")):
            return "deployment"
        if lower.startswith("scripts/") or lower.endswith((".sh", ".ps1", ".py", ".js", ".ts")):
            return "scripts"
        if lower.endswith((".yaml", ".yml", ".json", ".toml", ".ini", ".cfg")):
            return "configuration"
        if lower.startswith("docs/") or lower.endswith((".md", ".rst", ".txt")):
            return "documentation"
        return None
    try:
        items = store.git("ls-tree", "-r", "-z", "--full-tree", comparison_head).split(b"\0")
    except subprocess.CalledProcessError:
        items = []
        limitations.append("comparison tree unavailable")
    scanned = 0
    for item in items:
        if not item:
            continue
        meta, raw = item.split(b"\t", 1)
        mode, kind, blob = meta.decode("ascii").split()
        path = raw.decode("utf-8", errors="replace")
        group = category(path)
        if group is None:
            continue
        if scanned >= max_files or len(matches) >= max_matches:
            limitations.append("scan bound reached")
            break
        scanned += 1
        if kind != "blob" or mode not in ("100644", "100755"):
            limitations.append("unsupported source entry")
            continue
        try:
            size = int(store.git("cat-file", "-s", blob).decode().strip())
            if size > max_bytes:
                limitations.append("source size bound reached")
                continue
            text = store.git("cat-file", "blob", blob).decode("utf-8")
        except (subprocess.CalledProcessError, UnicodeError, ValueError):
            limitations.append("source unreadable")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if row["name"] in line:
                matches.append({"category": group, "path": path, "line": number})
                if len(matches) >= max_matches:
                    limitations.append("match bound reached")
                    break
    return {"provider_id": m["provider_id"], "repository": m["repository"], "source_head": source_head,
            "tip": row["tip"], "comparison_head": comparison_head, "recorded_at": recorded_at,
            "unmerged_count": count, "matches": matches, "limitations": sorted(set(limitations))}


def publish_authorized_decision(store, *, operation, verifier, **decision):
    """Authorized lifecycle/workspace host entry point with durable receipts."""
    core.require(operation in ("workspace_decision","lifecycle_decision"),"unsupported operation")
    result=publish_receipted_metadata(store,operation=operation,verifier=verifier,**decision)
    state=load_tree(store.tree(result["candidate"]))
    request=state["operations/requests/"+result["request_id"]+".json"]
    return {**result,"authority_reference":request["authority_reference"]}


# Installation and upgrade are deliberately limited to a trusted isolated bare
# store. The caller independently binds that store to its intended repository.
DISTRIBUTION_REPOSITORY = "vixttha/A.R.C.H-Active-Retired-Continuous-History"
PREDECESSOR = "53de42e9cd500641b024a597828ed4a26a4b6f02"
PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "3e1213e4561311f4346f16b4691f8872775a024e",
    "README.md": "7c23cc309d2c0477344d90546747ee038e6119cd",
    "schemas/v1/branch-record.schema.json": "84d602ec4b40298887ec05137a8d37133c370945",
    "schemas/v1/event.schema.json": "ad85ef072a7de178386093a204938091f899a1c9",
    "schemas/v1/observation.schema.json": "e618dd5c0bb90250a06c35c01c9e623c29d1ffaa",
    "schemas/v1/operation.schema.json": "49f43caa25197bfa8548bb471b3943346f86f068",
    "schemas/v1/policy.schema.json": "d8122fb6266689454e7976c3b64baf63e1c8187b",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "4ef3c228ad7dd6c085f4f7a75c659561b62306c4",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "20b4f0cf275d27eeee8fabcfc07baa303629b81e",
    "tools/arch_core.py": "12ab8a78eca191f1489caf7053500dbf304585d2",
    "tools/arch_storage.py": "9cb2c7df67401fa3c10a117d20db1f61f3044cde"
}

PILOT_PREDECESSOR = "f9ba0bb52885a204b0271962914a80604d39b8d9"
PILOT_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "cc72fd7534087b6e8749bd2ee9df9905fd2ead65",
    "README.md": "7955062ccdb581fecd28e150cdf1ee22ac1b9cd3",
    "schemas/v1/branch-record.schema.json": "84d602ec4b40298887ec05137a8d37133c370945",
    "schemas/v1/event.schema.json": "ad85ef072a7de178386093a204938091f899a1c9",
    "schemas/v1/observation.schema.json": "e618dd5c0bb90250a06c35c01c9e623c29d1ffaa",
    "schemas/v1/operation.schema.json": "49f43caa25197bfa8548bb471b3943346f86f068",
    "schemas/v1/policy.schema.json": "d8122fb6266689454e7976c3b64baf63e1c8187b",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "4ef3c228ad7dd6c085f4f7a75c659561b62306c4",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "711d66160b79a0e7452cae0aa459c13bbd4f0de9",
    "tools/arch_core.py": "72cafe2e4bbb186c57843f698cc1c1de126f9052",
    "tools/arch_storage.py": "f9a66b91bea05e447e5378590daac240b7ec1901"
}

LIVE_09_PREDECESSOR = "9f16a06ec4b844f97b8b95fde442df78db03c632"
LIVE_09_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "cc72fd7534087b6e8749bd2ee9df9905fd2ead65",
    "README.md": "162df9fb59ebb0609598d69f7a4eb9ff8e407ff6",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "2ea0db62d5d16743922b11c1a621f9d98ee52429",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "4ef3c228ad7dd6c085f4f7a75c659561b62306c4",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "d9994321df97d2ec6755ec281ca24758db01ca24",
    "tools/arch_core.py": "7f3184670ab5136a9ecebd70ffc1051aec07d135",
    "tools/arch_storage.py": "00f1a8514f0ea216b215fbec446eaab1920669f1"
}

SELF_09_PREDECESSOR = "0af1359131119b16bd2ddfc1a486fdf48efb2f41"
SELF_09_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "cc72fd7534087b6e8749bd2ee9df9905fd2ead65",
    "README.md": "162df9fb59ebb0609598d69f7a4eb9ff8e407ff6",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "d9994321df97d2ec6755ec281ca24758db01ca24",
    "tools/arch_core.py": "19d03dc1037023b6449878d11fa7ed654d4dda27",
    "tools/arch_storage.py": "2dbd718a377c2532dfa9c860401ea60e74964db6"
}


CHECKPOINT_10_PREDECESSOR = "5d3061a4731a11e468e69d8708eb54df33f1a259"
CHECKPOINT_10_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "cc72fd7534087b6e8749bd2ee9df9905fd2ead65",
    "README.md": "3216185f999eade53165c2e6e0a7ed26baba67d5",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "0a567380f00da14c794e30042ab55347cbc9c0e5",
    "tools/arch_core.py": "19d03dc1037023b6449878d11fa7ed654d4dda27",
    "tools/arch_storage.py": "29f0906abc872746724ed0ce730eb00dddec6e8f"
}

CHECKPOINT_11_PREDECESSOR = "e2e3e49a8d69d4194dbab64f1649d8aebdc3145e"
CHECKPOINT_11_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "cc72fd7534087b6e8749bd2ee9df9905fd2ead65",
    "README.md": "3216185f999eade53165c2e6e0a7ed26baba67d5",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "0ed03683716c813e1d307a8e791e25df8b9fcf6f",
    "tools/arch_core.py": "0abe07689ce33b3301ee700aed40571950da0346",
    "tools/arch_storage.py": "b7299464e25d70fcda7ad9465eb23a363e7602c9"
}

# Exact installed .12 source; the later scheduling integration did not change the package.
CHECKPOINT_12_PREDECESSOR = "cae26f8d9a13ac7df3287bc9cb1b91c20277ea1d"
CHECKPOINT_12_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "cc72fd7534087b6e8749bd2ee9df9905fd2ead65",
    "README.md": "583d584cd21060734693a28f849ec27431512cc4",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "d7f6a05f21d37e94ac0c98c2a25ba2ec992f7d3f",
    "tools/arch_core.py": "f777305924294e7f875cdc2cd4f99f0ea7ac110b",
    "tools/arch_storage.py": "f71635c403bec37df8312624df9dd57acbcb3206"
}

FIRST_FUNCTIONAL_PREDECESSOR = "b56ebfbe5a4e7e6e727f0f6798f5632c904a82fa"
FIRST_FUNCTIONAL_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "cc72fd7534087b6e8749bd2ee9df9905fd2ead65",
    "README.md": "c546d9a93065f9d6419ca06750ba7c24d6760c74",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "7d2fe66705705c950e309c249c15ea34d752ea6d",
    "tools/arch_core.py": "f777305924294e7f875cdc2cd4f99f0ea7ac110b",
    "tools/arch_storage.py": "1efee5deb505824d3096d95b69dd47671d9f8396"
}

PRACTICAL_ADOPTION_PREDECESSOR = "ab3a32080b1f15bcebc48cc90cd534299c04caf2"
PRACTICAL_ADOPTION_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "ddb979784ae2d94171e7ed591144555e493a9eeb",
    "README.md": "340aec23b141651a0926eb29d1ab64bb06510b80",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "e836337b1ed50d38ce20c845577c1d4d4d7b4f63",
    "tools/arch_core.py": "abc2d49dda1075af912b84584c2f895f91898983",
    "tools/arch_storage.py": "ff0487bfa2936cdcd4430ff7b5b32d7eba1cda3c"
}

LIBRARY_INTELLIGENCE_PREDECESSOR = "f8325416758a4b7e58fd7eb670bef5b997fd7285"
LIBRARY_INTELLIGENCE_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "ec9869471b30df882a687a2a9870ed42bee2ea9a",
    "README.md": "90d8b52b746a9832fccae7f533a673c4bfab8492",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "1df1e042d4b7d57ee6895ac8bbd55f67c599ef16",
    "tools/arch_core.py": "3c65978823688db7416fd2103e45a8011a45340f",
    "tools/arch_storage.py": "b67fd437755719c2dae4ea00d78903db5924e3d0",
}

WORKSPACE_INTELLIGENCE_PREDECESSOR = "65cc1633844b2ce98b6308d41a3623e4935e5893"
WORKSPACE_INTELLIGENCE_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "ec9869471b30df882a687a2a9870ed42bee2ea9a",
    "README.md": "767d8f25affd48efe091146e895326c9754fc429",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "90fd584ec7f1fcb8987ea5930ec182e82b8d4b25",
    "tools/arch_core.py": "f45341f5ea3ffd21ea364c8bb3a24a4d0d217d76",
    "tools/arch_storage.py": "3d0663c1baa4e9de66332a5838897e6f924345f3",
}

HISTORICAL_INTELLIGENCE_PREDECESSOR = "6bb1751735a116a28b05ff08e76f691974eb199a"
HISTORICAL_INTELLIGENCE_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "ec9869471b30df882a687a2a9870ed42bee2ea9a",
    "README.md": "8353f58bbdc0d5a713912f0388130f2891b5c1ef",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "6ff3518a47bb6b6001411e175675325192bf3394",
    "tools/arch_core.py": "aed741fe5baa75ffb51992ef2ea7897d9ea43c73",
    "tools/arch_storage.py": "12410d90f9a3cc3653c43a3ee680afaf62d522e1"
}

LIFECYCLE_MATURITY_PREDECESSOR = "078c1d74e4d9a4ca225a83d175fa3f725b57eaaf"
LIFECYCLE_MATURITY_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "ec9869471b30df882a687a2a9870ed42bee2ea9a",
    "README.md": "d70085ddca8e533d4ff1cfde745879a9057279f7",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "36a5d719cdc03702a2c929b619e7f483703ac3d0",
    "tools/arch_core.py": "00d0b8c504763e0fe2a7f81bd2ea4c7150654d13",
    "tools/arch_storage.py": "1cb987637049f8f5dd31ac727dce004ec60069da"
}

USABILITY_PREDECESSOR = "d0db55309d899c062eabe78b4e20bd6f1c1d0b83"
USABILITY_PREDECESSOR_BLOBS = {
    "LICENSE": "90abd0e6c64a135f42451762337a397bf27f4862",
    "AGENTS.md": "ec9869471b30df882a687a2a9870ed42bee2ea9a",
    "README.md": "e1eb121c6ff6c007a9f1348645854bab6727b265",
    "schemas/v1/branch-record.schema.json": "956b392b3c42a06e3a904ae800a2da5938bcb6d5",
    "schemas/v1/event.schema.json": "8798bd0a32a3c3c3ff6e6e17bfaf3727a312c72f",
    "schemas/v1/observation.schema.json": "28c290c6d85c6c337ca86d24b2f1e3a834fa6d0f",
    "schemas/v1/operation.schema.json": "cf1ad6862d9898532ccfcd16a1eaa7d24a73b46a",
    "schemas/v1/policy.schema.json": "8112baf8a6212bd4d98bb998b1aa1916a63bec83",
    "schemas/v1/report.schema.json": "1fd4665f459398931804f3e13c856441f1d3f510",
    "schemas/v1/repository.schema.json": "bbf705691ffd89061c917273ef6c2bbdecb14c7c",
    "schemas/v1/work-scope.schema.json": "e067985b687a4a2965e23787d08d5e248feb35d3",
    "schemas/v1/workspace-membership.schema.json": "304d0fbc9802fc98eaea81f1582ab712857706f7",
    "tools/README.md": "c308956f657852069aa674ace765d3332889eac0",
    "tools/arch_core.py": "730d14ce91476db8c1849848facba951c7da631a",
    "tools/arch_storage.py": "eccf046a8d529f8007cf2d6d36cf76930976bfc4"
}

SUPPORTED_PREDECESSOR_BLOBS = {
    USABILITY_PREDECESSOR: USABILITY_PREDECESSOR_BLOBS,
    LIFECYCLE_MATURITY_PREDECESSOR: LIFECYCLE_MATURITY_PREDECESSOR_BLOBS,
    HISTORICAL_INTELLIGENCE_PREDECESSOR: HISTORICAL_INTELLIGENCE_PREDECESSOR_BLOBS,
    WORKSPACE_INTELLIGENCE_PREDECESSOR: WORKSPACE_INTELLIGENCE_PREDECESSOR_BLOBS,
    LIBRARY_INTELLIGENCE_PREDECESSOR: LIBRARY_INTELLIGENCE_PREDECESSOR_BLOBS,
    PRACTICAL_ADOPTION_PREDECESSOR: PRACTICAL_ADOPTION_PREDECESSOR_BLOBS,
    FIRST_FUNCTIONAL_PREDECESSOR: FIRST_FUNCTIONAL_PREDECESSOR_BLOBS,
    CHECKPOINT_12_PREDECESSOR: CHECKPOINT_12_PREDECESSOR_BLOBS,
    CHECKPOINT_11_PREDECESSOR: CHECKPOINT_11_PREDECESSOR_BLOBS,
    CHECKPOINT_10_PREDECESSOR: CHECKPOINT_10_PREDECESSOR_BLOBS,
    PREDECESSOR: PREDECESSOR_BLOBS,
    PILOT_PREDECESSOR: PILOT_PREDECESSOR_BLOBS,
    LIVE_09_PREDECESSOR: LIVE_09_PREDECESSOR_BLOBS,
    SELF_09_PREDECESSOR: SELF_09_PREDECESSOR_BLOBS,
}


def inventory_heads(store):
    core.require(isinstance(store, BareGitStore), "unsupported store")
    refs = {}
    for line in store.git("for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)", "refs/heads").decode("utf-8").splitlines():
        name, tip, symbolic = line.split("\t")
        core.require(name.startswith("refs/heads/") and not symbolic and core.sha(tip), "unresolved branch reference")
        name = core.branch_name(name[len("refs/heads/"):])
        core.require(name not in refs, "duplicate branch")
        refs[name] = tip
    default = store.default_ref()
    core.require(default.startswith("refs/heads/") and default[len("refs/heads/"):] in refs, "default unavailable")
    return {"default_branch": default[len("refs/heads/"):], "refs": refs}

def discover_installation(snapshot, read_manifest=None, *, provider_id, repository):
    """Read-only discovery from caller-verified visible inventory.

    A partial inventory or unreadable manifest is never evidence of absence.
    Presence alone is not a verified installation.
    """
    if type(snapshot) is not dict or snapshot.get("coverage") not in ("complete", "partial"):
        return {"status": "unavailable"}
    refs = snapshot.get("refs")
    if type(refs) is not dict or any(not core.sha(v) for v in refs.values()):
        return {"status": "unavailable"}
    try:
        for name in refs:
            core.branch_name(name)
    except ValueError:
        return {"status": "unavailable"}
    collisions = [n for n in refs if n.casefold() == "a.r.c.h" or n.casefold().startswith("a.r.c.h/")]
    if any(n != "A.R.C.H" for n in collisions):
        return {"status": "collision", "names": sorted(collisions)}
    if "A.R.C.H" not in refs:
        return {"status": "not_found" if snapshot["coverage"] == "complete" and snapshot.get("limitations") == [] and type(snapshot.get("pages")) is int and snapshot["pages"] > 0 else "unavailable"}
    head = refs["A.R.C.H"]
    try:
        manifest = read_manifest(head)
    except Exception:
        return {"status": "unavailable", "head": head}
    try:
        core.check_schema(manifest, core.strict_json(core.schema_documents()["schemas/v1/repository.schema.json"]))
        core.require(type(provider_id) is int and manifest["provider_id"] == provider_id and manifest["repository"] == repository, "identity mismatch")
    except (ValueError, TypeError, KeyError):
        return {"status": "unresolved", "head": head}
    return {"status": "manifest_found", "head": head, "source_revision": manifest["source_revision"],
            "repository_id": manifest["id"], "full_installation_verified": False}

def verify_distribution(package, blobs, source_revision):
    core.require(core.sha(source_revision), "pinned source required")
    core.require(type(package) is dict and type(blobs) is dict and set(package) == set(blobs) == core.PACKAGE_PATHS, "distribution allowlist mismatch")
    core.require(all(type(v) is str and core.git_blob_sha(v) == blobs[p] for p,v in package.items()), "distribution blob mismatch")
    core.require(blobs["LICENSE"] == core.LICENSE_BLOB, "license mismatch")
    # Verify all running-package content, not just the Python files.
    for p in core.PACKAGE_PATHS - {"LICENSE"}:
        core.require(package[p] == (core.SCHEMA_ROOT / p).read_text(encoding="utf-8"), "distribution differs from running package")
    return core.library_digest({"source_repository": DISTRIBUTION_REPOSITORY, "source_revision": source_revision, "blobs": blobs})

def adoption_authority(verifier, *, operation, repository, provider_id, actor, authorization, rights_reference,
                       source_revision, package_digest, expected_head, inventory, recorded_at, previous_source=None):
    """Trusted external callback attests rights, provenance and operation scope.

    This is an interface, not a credential validator or sandbox. Never use an
    untrusted callback. No default allow, no automatic approval or retry.
    """
    core.require(operation in ("install", "upgrade", "recover_views") and callable(verifier), "authority unavailable")
    core.require(type(provider_id) is int and provider_id > 0 and all(core._nonblank(x) for x in (repository, actor, authorization, rights_reference)), "adoption identity/rights required")
    core.require(core.sha(source_revision) and core.sha(expected_head), "exact revisions required")
    _require_recording_time(recorded_at)
    request = {"operation": operation, "repository": repository, "provider_id": provider_id,
               "actor": actor, "authorization": authorization, "rights_reference": rights_reference,
               "source_repository": DISTRIBUTION_REPOSITORY, "source_revision": source_revision,
               "previous_source": previous_source, "package_digest": package_digest,
               "expected_head": expected_head, "inventory_digest": core.library_digest(inventory),
               "recorded_at": recorded_at}
    try:
        receipt = verifier(core.deepcopy(request))
    except Exception as error:
        raise ValueError("adoption authority unavailable") from error
    core.require(type(receipt) is dict and set(receipt) == {"request", "allowed", "reference"}
                 and receipt["allowed"] is True and core.json_text(receipt["request"]) == core.json_text(request)
                 and core._nonblank(receipt["reference"]), "adoption authority denied or unbound")
    return receipt["reference"]

def _adoption_transaction(store, before, candidate, parent, *, create=False):
    core.require(core.sha(candidate) and core.sha(parent), "invalid candidate")
    core.require(store.git("rev-list", "--parents", "-n", "1", candidate).decode("ascii").split() == [candidate, parent], "invalid candidate ancestry")
    core.require(inventory_heads(store) == before, "host ref drift")
    # Verify every existing project ref, then create or update only A.R.C.H.
    lines = ["start"]
    for name, tip in sorted(before["refs"].items()):
        if name == "A.R.C.H":
            continue
        lines += ["option no-deref", "verify refs/heads/" + name + " " + tip]
    if create:
        lines += ["option no-deref", "create " + REF + " " + candidate]
    else:
        store.reject_symbolic_canonical()
        lines += ["option no-deref", "update " + REF + " " + candidate + " " + parent]
    lines += ["prepare", "commit", ""]
    try:
        store.git("update-ref", "--stdin", data="\n".join(lines).encode("utf-8"))
    except subprocess.CalledProcessError as error:
        raise ValueError("publication rejected; reconcile without retry") from error

def _adoption_readback(store, before, candidate, files):
    expected = {"default_branch": before["default_branch"], "refs": {**before["refs"], "A.R.C.H": candidate}}
    core.require(inventory_heads(store) == expected and store.head() == candidate and store.tree(candidate) == files,
                 "publication outcome unresolved; inspect actual refs; do not retry")
    load_tree(files)

def install_consumer(store, *, provider_id, repository, expected_default_head, expected_inventory,
                     source_revision, package, blobs, actor, authorization, rights_reference,
                     recorded_at, verifier):
    """Create only the canonical ref; no existing installation is overwritten."""
    before = inventory_heads(store)
    core.require(before == expected_inventory and before["refs"][before["default_branch"]] == expected_default_head, "host inventory drift")
    digest = verify_distribution(package, blobs, source_revision)
    snapshot = {"refs": before["refs"], "coverage": "complete", "pages": 1, "limitations": []}
    staged = core.prepare_installation(provider_id, repository, before["default_branch"], expected_default_head,
               source_revision, snapshot, package, blobs, recorded_at)
    reference = adoption_authority(verifier, operation="install", repository=repository, provider_id=provider_id,
                 actor=actor, authorization=authorization, rights_reference=rights_reference,
                 source_revision=source_revision, package_digest=digest, expected_head=expected_default_head,
                 inventory=before, recorded_at=recorded_at)
    files = staged["files"]
    load_tree(files)
    candidate = store.create(files, expected_default_head)
    core.require(store.tree(candidate) == files, "candidate tree mismatch")
    _adoption_transaction(store, before, candidate, expected_default_head, create=True)
    _adoption_readback(store, before, candidate, files)
    return {"status": "bootstrap_verified", "candidate": candidate, "source_revision": source_revision,
            "package_digest": digest, "authority_reference": reference, "observation_required": True}

def _read_predecessor(files, old_package):
    core.require(type(old_package) is dict and set(old_package) == core.PACKAGE_PATHS, "previous package incomplete")
    core.require(all(files.get(p) == v for p,v in old_package.items()), "installed previous bytes mismatch")
    canonical = {}
    for p,v in files.items():
        if p in core.PACKAGE_PATHS or p in VIEW_PATHS:
            continue
        core.schema_name(p)
        canonical[p] = core.strict_json(v)
    core.validate(canonical)
    prior=canonical["manifest.json"]["source_revision"]
    supported=SUPPORTED_PREDECESSOR_BLOBS
    core.require(prior in supported,"unsupported predecessor")
    core.require(all(core.git_blob_sha(v)==supported[prior][p] for p,v in old_package.items()),"previous source mismatch")
    return canonical

def _bind_installed(state, before, provider_id, repository):
    m = state["manifest.json"]
    core.require(type(provider_id) is int and m["provider_id"] == provider_id and m["repository"] == repository
                 and m["default_branch"] == before["default_branch"], "installed repository binding mismatch")
    core.require(not any(n != "A.R.C.H" and (n.casefold() == "a.r.c.h" or n.casefold().startswith("a.r.c.h/")) for n in before["refs"]), "canonical collision")
    return m

def upgrade_consumer(store, *, provider_id, repository, expected_head, expected_inventory,
                     source_revision, package, blobs, old_package, actor, authorization,
                     rights_reference, recorded_at, verifier):
    """Supported pre-release paths: exact pinned predecessor packages.

    No schema transformation. All canonical records except source-revision
    metadata remain byte-identical. Prior package stays in Git ancestry.
    """
    before = inventory_heads(store)
    core.require(before == expected_inventory and before["refs"].get("A.R.C.H") == expected_head and store.head() == expected_head, "host or canonical drift")
    core.require(source_revision not in SUPPORTED_PREDECESSOR_BLOBS, "new source revision required")
    original = store.tree(expected_head)
    state = _read_predecessor(original, old_package)
    core.require(not core.pending_metadata_requests(state), "reconcile pending metadata before upgrade; preserve intent and receipt ancestry")
    core.require(not core.pending_rename_requests(state), "reconcile pending native rename before upgrade")
    m = _bind_installed(state, before, provider_id, repository)
    # Exact pinned predecessor; additive observation contract reads old bytes unchanged.
    core.require(all(old_package[p] == package.get(p) for p in core.SCHEMA_PATHS if p not in ("schemas/v1/observation.schema.json", "schemas/v1/event.schema.json", "schemas/v1/operation.schema.json", "schemas/v1/branch-record.schema.json", "schemas/v1/policy.schema.json", "schemas/v1/repository.schema.json")), "schema migration unsupported")
    package, blobs = core.deepcopy(package), core.deepcopy(blobs)
    digest = verify_distribution(package, blobs, source_revision)
    reference = adoption_authority(verifier, operation="upgrade", repository=repository, provider_id=provider_id,
                 actor=actor, authorization=authorization, rights_reference=rights_reference,
                 source_revision=source_revision, package_digest=digest, expected_head=expected_head,
                 inventory=before, recorded_at=recorded_at, previous_source=m["source_revision"])
    updated = core.deepcopy(state)
    for p in ("manifest.json", "repository/repository.json"):
        updated[p]["source_revision"] = source_revision
    files = {**package, **core.prepare_files(updated, expected_head, recorded_at)}
    for p in state:
        if p not in ("manifest.json", "repository/repository.json"):
            core.require(updated[p] == state[p], "canonical records changed")
            files[p] = original[p]
    load_tree(files)
    candidate = store.create(files, expected_head)
    core.require(store.tree(candidate) == files, "candidate tree mismatch")
    _adoption_transaction(store, before, candidate, expected_head)
    _adoption_readback(store, before, candidate, files)
    return {"status": "upgrade_verified", "candidate": candidate, "previous_head": expected_head,
            "previous_source": m["source_revision"], "source_revision": source_revision,
            "package_digest": digest, "authority_reference": reference}

def recover_views(store, *, provider_id, repository, expected_head, expected_inventory,
                  package, blobs, actor, authorization, rights_reference, recorded_at, verifier):
    """Regenerate only derived views; malformed canonical state stops recovery."""
    before = inventory_heads(store)
    core.require(before == expected_inventory and before["refs"].get("A.R.C.H") == expected_head and store.head() == expected_head, "host or canonical drift")
    original = store.tree(expected_head)
    state = load_tree(original)
    core.require(not core.pending_metadata_requests(state), "reconcile pending metadata before view recovery; reconciliation regenerates views")
    core.require(not core.pending_rename_requests(state), "reconcile pending native rename before view recovery")
    m = _bind_installed(state, before, provider_id, repository)
    digest = verify_distribution(package, blobs, m["source_revision"])
    core.require(all(original[p] == package[p] for p in core.PACKAGE_PATHS), "installed package mismatch")
    reference = adoption_authority(verifier, operation="recover_views", repository=repository, provider_id=provider_id,
                 actor=actor, authorization=authorization, rights_reference=rights_reference,
                 source_revision=m["source_revision"], package_digest=digest, expected_head=expected_head,
                 inventory=before, recorded_at=recorded_at)
    files = {**original, **core.generate_views(state, expected_head, recorded_at)}
    core.require(all(files[p] == original[p] for p in original if p not in VIEW_PATHS), "canonical data changed")
    load_tree(files)
    candidate = store.create(files, expected_head)
    core.require(store.tree(candidate) == files, "candidate tree mismatch")
    _adoption_transaction(store, before, candidate, expected_head)
    _adoption_readback(store, before, candidate, files)
    return {"status": "views_recovered", "candidate": candidate, "previous_head": expected_head,
            "authority_reference": reference, "observation_refreshed": False}


def inspect_observation_health(store, *, provider_id, repository, expected_head, as_of, window_offset_seconds=None):
    """Read-only actual isolated inventory health; does not authorize a default transition."""
    before=inventory_heads(store)
    core.require(store.head()==expected_head and before["refs"].get("A.R.C.H")==expected_head,"health input drift")
    state=load_tree(store.tree(expected_head))
    m=state["manifest.json"]
    core.require(type(provider_id) is int and m["provider_id"]==provider_id and m["repository"]==repository,
                 "repository identity mismatch")
    health=core.observation_health(state,as_of,current_refs=before["refs"],current_default=before["default_branch"],
                                   window_offset_seconds=window_offset_seconds)
    restrictions=[]
    if health["default_branch_status"]=="changed":
        restrictions.append("default branch changed; identity reconciliation required before writes")
    if health["pending_operations"]:
        restrictions.append("pending operation reconciliation required")
    if any(n!="A.R.C.H" and (n.casefold()=="a.r.c.h" or n.casefold().startswith("a.r.c.h/")) for n in before["refs"]):
        restrictions.append("canonical name collision")
    core.require(inventory_heads(store)==before and store.head()==expected_head,"health input drift")
    return {**health,"publication_restrictions":restrictions,"pending_operation_paths":core._investigation_navigation(state)["pending"],
            "package_integrity":"not_independently_checked",
            "provider_permissions":"not_checked","live_provider_verified":False}


def verify_observation_workflow_pin(store, *, expected_head, source_revision, package, blobs,
                                    workflow_source_revision, workflow_blobs):
    """Check a caller-read, explicitly pinned shim against installed bytes, not its authority."""
    core.require(store.head()==expected_head,"workflow pin input drift")
    files=store.tree(expected_head)
    state=load_tree(files)
    digest=verify_distribution(package,blobs,source_revision)
    core.require(state["manifest.json"]["source_revision"]==source_revision and
                 all(files[p]==package[p] for p in core.PACKAGE_PATHS),"installed package mismatch")
    matches=workflow_source_revision==source_revision and workflow_blobs==blobs
    core.require(store.head()==expected_head,"workflow pin input drift")
    return {"status":"matches" if matches else "repin_required","source_revision":source_revision,
            "package_digest":digest,"schedule_authorized":False}


def verify_consumer(store, *, provider_id, repository, expected_head, expected_inventory,
                    source_revision, package, blobs, as_of):
    """Verify pinned installed state and both views, separately from freshness.

    Caller supplies independently verified package provenance. This read-only
    helper cannot authenticate host permissions or prove live GitHub adoption.
    """
    before = inventory_heads(store)
    core.require(before == expected_inventory and before["refs"].get("A.R.C.H") == expected_head
                 and store.head() == expected_head, "host or canonical drift")
    original = store.tree(expected_head)
    state = load_tree(original)
    m = _bind_installed(state, before, provider_id, repository)
    core.require(m["source_revision"] == source_revision, "installed source revision mismatch")
    digest = verify_distribution(package, blobs, source_revision)
    core.require(all(original[p] == package[p] for p in core.PACKAGE_PATHS), "installed package mismatch")
    ancestry = store.git("rev-list", "--parents", "-n", "1", expected_head).decode("ascii").split()
    core.require(len(ancestry) == 2 and ancestry[0] == expected_head, "unexpected installed ancestry")
    parent = ancestry[1]
    def check(index_path, markdown_path, checker):
        raw = original.get(index_path)
        if raw is None:
            index = None
        else:
            try:
                index = core.strict_json(raw)
            except (ValueError, TypeError):
                index = False
        return checker(state, parent, as_of, index, original.get(markdown_path))
    library = check("views/branch-index.json", "views/REPOSITORY-OVERVIEW.md", core.check_library_views)
    workspace = check("views/workspace-index.json", "views/WORKSPACE.md", core.check_workspace_views)
    # Generated input head must be the installed commit's actual parent.
    # Freshness describes recorded evidence, not a live provider scan.
    status = "verified" if library["integrity"] == workspace["integrity"] == "valid" else "views_require_reconciliation"
    health=core.observation_health(state,as_of,current_refs=before["refs"],current_default=before["default_branch"])
    core.require(inventory_heads(store) == before and store.head() == expected_head, "verification input drift")
    return {"status": status, "head": expected_head, "repository_id": m["id"],
            "source_revision": source_revision, "package_digest": digest,
            "library": library, "workspace": workspace,
            "observation_required": library["coverage"] != "complete" or library["freshness"] != "fresh" or health["inventory_drift"]["status"]=="drift",
            "operational_health":{**health,"package_integrity":"verified"},
            "live_provider_verified": False}


def _historical_input(store, source_head, branch_id, revision, recorded_at):
    core.require(isinstance(store, BareGitStore) and core.sha(source_head) and core.sha(revision), "invalid historical target")
    core.require(store.head() == source_head, "canonical revision drift")
    state = load_tree(store.tree(source_head))
    row = core.inspect_library_record(state, source_head, recorded_at, branch_id)
    known = core._historical_revision_paths(row)
    core.require(revision in known, "revision not recorded for selected identity")
    return state, row

def inspect_adoption_progress(store, *, provider_id, repository, previous_head, expected_head,
                              expected_inventory, source_revision, package, blobs, as_of):
    """Read-only diagnosis of an exact one-time adoption, not closure or authority.

    expected_inventory is the independently pinned intended host inventory
    with its canonical ref at previous_head. No remote requests or writes.
    """
    core.require(isinstance(store,BareGitStore) and store.head()==expected_head,"adoption inspection head drift")
    before=inventory_heads(store)
    result={"head":expected_head,"previous_head":previous_head,"source_revision":source_revision,
            "status":"unexpected_state","execution_authorized":False,"automatic_retry":False,"closure_verified":False}
    try:
        core.require(expected_inventory["refs"].get("A.R.C.H")==previous_head and
                     before=={"default_branch":expected_inventory["default_branch"],
                              "refs":{**expected_inventory["refs"],"A.R.C.H":expected_head}},"host inventory differs")
        original=store.tree(previous_head)
        prior=_read_predecessor(original,{p:original[p] for p in core.PACKAGE_PATHS})
        core.require(prior["manifest.json"]["provider_id"]==provider_id and prior["manifest.json"]["repository"]==repository,
                     "previous repository identity mismatch")
        _bind_installed(prior,before,provider_id,repository)
        if expected_head==previous_head:
            # The exact predecessor is validated by its pinned package map, not
            # by pretending it is the running successor runtime.
            result["status"]="previous_package"
        else:
            files=store.tree(expected_head);state=load_tree(files)
            store.git("merge-base","--is-ancestor",previous_head,expected_head)
            core.require(state["manifest.json"]["source_revision"]==source_revision,"installed source mismatch")
            verified=verify_consumer(store,provider_id=provider_id,repository=repository,expected_head=expected_head,
                expected_inventory=before,source_revision=source_revision,package=package,blobs=blobs,as_of=as_of)
            core.require(verified["status"]=="verified","views require reconciliation")
            core.require(all(files.get(p)==v for p,v in original.items() if p.startswith(
                ("history/","operations/","observations/","workspace/","reports/")) or p=="config/policy.json"),
                "prior evidence or policy changed")
            pending=[q["id"] for q in core.pending_metadata_requests(state)+core.pending_rename_requests(state)]
            new_observations=[o for p,o in core.entries(state,"observations/runs/") if p not in prior]
            complete=any(o["coverage"]=="complete" and {**o["refs"],"A.R.C.H":expected_head}==before["refs"] for o in new_observations)
            result.update(status="operation_reconciliation_required" if pending else
                          "observation_recorded_readback_required" if complete else "package_installed_observation_required",
                          pending_request_ids=pending,operational_health=verified["operational_health"])
    except (ValueError,KeyError,subprocess.CalledProcessError):
        result["limitation"]="exact installed state, preservation or inventory could not be verified"
    core.require(store.head()==expected_head and inventory_heads(store)==before,"adoption inspection input drift")
    return result


def _historical_commit(store, revision):
    try:
        kind = store.git("cat-file", "-t", revision).decode("ascii").strip()
        if kind != "commit":
            return {"status": "unavailable", "reason": "recorded object is not a commit"}
        tree = store.git("rev-parse", revision + "^{tree}").decode("ascii").strip()
        core.require(core.sha(tree), "invalid historical tree")
        store.git("cat-file", "-e", tree)
        return {"status": "commit_and_root_tree_available", "tree": tree}
    except subprocess.CalledProcessError:
        return {"status": "unavailable", "reason": "commit or root tree not available in supplied store"}

def _historical_entries(store, revision, max_entries):
    # No checkout, diff drivers, filters, submodule recursion or code execution.
    rows = {}
    for item in store.git("ls-tree", "-r", "-z", "--full-tree", revision).split(b"\0"):
        if not item:
            continue
        if len(rows) >= max_entries:
            return rows, False
        meta, name = item.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        path = name.decode("utf-8", errors="strict")
        core.require(core.sha(oid) and path not in rows, "invalid source tree entry")
        rows[path] = {"mode": mode, "kind": kind, "oid": oid}
    return rows, True

def inspect_historical_source(store, *, source_head, branch_id, revision, recorded_at,
                              path=None, max_bytes=262144, max_entries=10000):
    """Read only an exact recorded commit, optionally one literal regular text file.

    Availability here means local object availability, not provider reachability
    or a durable backup. No automatic fetch or ref recreation is performed.
    """
    core.require(type(max_bytes) is int and 0 < max_bytes <= 1048576 and
                 type(max_entries) is int and 0 < max_entries <= 100000, "invalid inspection bounds")
    core.require(path is None or (type(path) is str and path and all(x not in ("", ".", "..") for x in path.split("/"))
                 and "\\" not in path and not any(ord(c) < 32 or ord(c) == 127 for c in path)), "invalid literal path")
    state, row = _historical_input(store, source_head, branch_id, revision, recorded_at)
    result = {"repository": state["manifest.json"]["repository"], "source_head": source_head,
              "branch_id": branch_id, "record_path": row["record_path"], "revision": revision,
              "recorded_at": recorded_at, "availability": _historical_commit(store, revision),
              "provider_reachability": "unverified", "advisory_only": True, "file": None,
              "revision_evidence_paths": core._historical_revision_paths(row)[revision], "execution_authorized": False}
    if result["availability"]["status"] != "unavailable" and path is not None:
        try:
            entries, complete = _historical_entries(store, revision, max_entries)
            entry = entries.get(path)
            file = {"path": path, "status": "unavailable"}
            if entry is None:
                file["reason"] = "path absent from tree" if complete else "entry bound reached; path unresolved"
            elif entry["kind"] != "blob" or entry["mode"] not in ("100644", "100755"):
                file["reason"] = "not a regular file"
            else:
                size = int(store.git("cat-file", "-s", entry["oid"]).decode().strip())
                file["size"] = size
                file["blob"] = entry["oid"]
                if size > max_bytes:
                    file["reason"] = "byte bound reached"
                else:
                    content = store.git("cat-file", "blob", entry["oid"])
                    if b"\0" in content:
                        file["reason"] = "binary content"
                    else:
                        try:
                            file.update(status="available", content=content.decode("utf-8"))
                        except UnicodeError:
                            file["reason"] = "non-UTF-8 content"
            result["file"] = file
        except (subprocess.CalledProcessError, UnicodeError):
            result["file"] = {"path": path, "status": "unavailable", "reason": "tree or blob unavailable"}
    core.require(store.head() == source_head, "canonical revision drift during inspection")
    return result

def compare_historical_sources(store, *, source_head, left_branch_id, left_revision,
                               right_branch_id, right_revision, recorded_at, max_entries=10000):
    """Compare exact recorded trees by literal path, blob and mode. Never run source."""
    core.require(type(max_entries) is int and 0 < max_entries <= 100000, "invalid comparison bound")
    _historical_input(store, source_head, left_branch_id, left_revision, recorded_at)
    _historical_input(store, source_head, right_branch_id, right_revision, recorded_at)
    left = _historical_commit(store, left_revision)
    right = _historical_commit(store, right_revision)
    result = {"source_head": source_head, "left_branch_id": left_branch_id, "left_revision": left_revision,
              "right_branch_id": right_branch_id, "right_revision": right_revision,
              "left_availability": left, "right_availability": right, "recorded_at": recorded_at,
              "coverage": "unavailable", "changes": [], "provider_reachability": "unverified",
              "advisory_only": True, "root_cause": "not_established"}
    if all(x["status"] != "unavailable" for x in (left, right)):
        try:
            a, ac = _historical_entries(store, left_revision, max_entries)
            b, bc = _historical_entries(store, right_revision, max_entries)
            result["coverage"] = "complete" if ac and bc else "partial"
            for path in sorted(set(a) | set(b)):
                if a.get(path) == b.get(path):
                    continue
                # Under partial coverage, only compare two actually seen entries.
                if path not in a and not ac or path not in b and not bc:
                    continue
                result["changes"].append({"path": path, "before": a.get(path), "after": b.get(path)})
        except (subprocess.CalledProcessError, UnicodeError):
            result.update(coverage="unavailable", changes=[])
    core.require(store.head() == source_head, "canonical revision drift during comparison")
    return result


def collect_bare_observation(store, *, provider_id, repository, expected_head, include_activity=False):
    """Read actual refs and optional commit timestamp claims from a bound store."""
    started_at = core.now()
    core.require(isinstance(store, BareGitStore) and type(include_activity) is bool, "invalid observation input")
    core.require(store.head() == expected_head, "canonical revision drift")
    state = load_tree(store.tree(expected_head))
    before = inventory_heads(store)
    _bind_installed(state, before, provider_id, repository)
    activity = {}
    if include_activity:
        for name, tip in before["refs"].items():
            try:
                stamp = store.git("show", "-s", "--format=%cI", tip).decode("ascii").strip()
                core.instant(stamp)
                activity[name] = {"tip": tip, "committed_at": stamp}
            except (subprocess.CalledProcessError, ValueError, UnicodeError):
                continue
    core.require(inventory_heads(store) == before and store.head() == expected_head, "inventory drift")
    return core.observation_provenance(source="git:bare", refs=before["refs"], pages=1,
            coverage="complete", limitations=[], started_at=started_at, completed_at=core.now(),
            permission_scope="authorized_visible", reference="isolated bare Git heads",
            activity=activity, activity_coverage=("not_requested" if not include_activity else
                        "complete" if len(activity) == len(before["refs"]) else "partial"))


def publish_rename_record(store, *, result=False, verifier, **request):
    """Persist a rename request or reconcile an externally executed native rename.

    This helper performs no rename itself. In isolated Git only, independently
    check the actual inventory/tree and preserve all unrelated canonical bytes.
    """
    core.require(isinstance(store,BareGitStore) and type(result) is bool,"invalid rename publisher")
    _require_recording_time(request["recorded_at"])
    expected=request["expected_head"]
    core.require(store.head()==expected,"stale canonical head")
    original=store.tree(expected)
    state=load_tree(original)
    before=inventory_heads(store)
    m=_bind_installed(state,before,request["provider_id"],request["repository"])
    if result:
        core.require(request["native_method"]=="git:branch-m","isolated store cannot attest GitHub native rename")
        q=state.get("operations/requests/"+str(request["request_id"])+".json")
        core.require(q is not None,"unknown operation request")
        snapshot=request["snapshot"]
        if snapshot.get("coverage")=="complete":
            core.require(snapshot.get("refs")==before["refs"],"readback differs from actual refs")
            name=q["destination"] if q["destination"] in before["refs"] else q["name"]
            tip=before["refs"].get(name)
            tree=store.git("rev-parse",tip+"^{tree}").decode().strip() if tip else None
            core.require(request["new_tree"]==tree,"actual readback tree mismatch")
        updated=core.prepare_rename_result(state,verifier=verifier,**request)
    else:
        updated=core.prepare_rename_request(state,verifier=verifier,**request)
        q=next(v for p,v in updated.items() if p not in state and p.startswith("operations/requests/"))
        obs=state["observations/runs/"+q["preflight_observation_id"]+".json"]
        core.require(before["refs"]=={**obs["refs"],"A.R.C.H":expected},"preflight inventory drift")
        _lifecycle_ref_readback(store,q["name"],q["expected_tip"],q["expected_tree"])
    files={**{p:original[p] for p in core.PACKAGE_PATHS},**core.prepare_files(updated,expected,request["recorded_at"])}
    for p in state:
        if updated.get(p)==state[p]:
            files[p]=original[p]
    load_tree(files)
    candidate=store.create(files,expected)
    core.require(store.tree(candidate)==files,"candidate tree mismatch")
    _adoption_transaction(store,before,candidate,expected)
    _adoption_readback(store,before,candidate,files)
    prefix="operations/receipts/" if result else "operations/requests/"
    path=next(p for p in updated if p not in state and p.startswith(prefix))
    return {"candidate":candidate,"path":path,"record":updated[path],"publication":"verified",
            "provider_execution_performed":False}


def publish_context_decision(store, *, verifier, **decision):
    """Persist a context event using the supported metadata receipt contract."""
    return _receipt_compatibility_result(store,"context_decision",
           publish_receipted_metadata(store,operation="context_decision",verifier=verifier,**decision),decision)


class GitHubReadClient:
    """Bounded read-only GitHub.com REST adapter. No token or raw body logging.

    The optional transport is a trusted integration/test seam, not evidence of
    authentication. Production uses HTTPS with redirects disabled. No remote
    writes, implicit fetches of supplied URLs, or automatic retries.
    """
    def __init__(self, repository, provider_id, *, token=None, transport=None, max_pages=20):
        import re
        core.require(isinstance(repository,str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repository)
                     and all(x not in (".","..") for x in repository.split("/"))
                     and type(provider_id) is int and provider_id>0,"invalid provider binding")
        core.require(token is None or (type(token) is str and token.strip() and not any(c in token for c in "\r\n")), "invalid token")
        core.require(type(max_pages) is int and 1<=max_pages<=100,"invalid page bound")
        core.require(transport is None or callable(transport),"invalid transport")
        self.repository,self.provider_id=repository,provider_id
        self._token,self._transport,self.max_pages=token,transport,max_pages
        self._prefix="/repos/"+repository

    def _get(self, suffix="", params=None, *, user=False):
        import json
        from urllib.parse import urlencode
        from urllib.request import Request, build_opener, HTTPRedirectHandler
        from urllib.error import HTTPError, URLError
        core.require(type(suffix) is str and (not suffix or suffix.startswith("/")) and
                     not any(x in suffix for x in ("?","#","\\","//")) and
                     all(x not in (".","..") for x in suffix.split("/")),"invalid API suffix")
        path="/user" if user else self._prefix+suffix
        if params:
            path+="?"+urlencode(params)
        if self._transport is not None:
            data,link=self._transport(path)
            core.require(type(link) is str,"invalid response pagination")
            return data,link
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        headers={"Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28",
                 "User-Agent":"ARCH-read-only"}
        if self._token:
            headers["Authorization"]="Bearer "+self._token
        try:
            with build_opener(NoRedirect()).open(Request("https://api.github.com"+path,headers=headers,method="GET"),timeout=20) as response:
                raw=response.read(8*1024*1024+1)
                core.require(len(raw)<=8*1024*1024,"provider response bound reached")
                return json.loads(raw),response.headers.get("Link","")
        except HTTPError as error:
            raise ValueError("GitHub read unavailable (HTTP "+str(error.code)+")") from None
        except (URLError,TimeoutError,OSError,UnicodeError,ValueError):
            raise ValueError("GitHub read unavailable or invalid response") from None

    def identity(self):
        repo,_=self._get()
        core.require(type(repo) is dict and type(repo.get("id")) is int and repo["id"]==self.provider_id
                     and repo.get("full_name")==self.repository and type(repo.get("private")) is bool,
                     "provider identity mismatch")
        core.branch_name(repo.get("default_branch"))
        return repo

    def _page_items(self,suffix,params,normalize,key):
        items,seen,limitations,pages=[],set(),[],0
        for page in range(1,self.max_pages+1):
            try:
                raw,link=self._get(suffix,{**params,"per_page":100,"page":page})
                core.require(type(raw) is list and len(raw)<=100,"invalid provider page")
                batch=[normalize(x) for x in raw]
                keys=[key(x) for x in batch]
                core.require(len(set(keys))==len(keys) and not any(k in seen for k in keys),"duplicate provider item")
                items.extend(batch);seen.update(keys);pages+=1
                more='rel="next"' in link
                core.require(not more or bool(batch),"empty nonterminal provider page")
                if not more:
                    return items,pages,limitations
            except (ValueError,TypeError,KeyError,AttributeError):
                limitations.append("provider page unavailable or invalid: "+str(page))
                return items,pages,limitations
        limitations.append("provider page bound reached")
        return items,pages,limitations

    def _heads(self):
        def norm(x):
            name=core.branch_name(x["name"])
            tip=x["commit"]["sha"]
            core.require(core.sha(tip),"invalid branch revision")
            return name,tip
        items,pages,limits=self._page_items("/branches",{},norm,lambda x:x[0])
        return dict(items),pages,limits

    def collect_observation(self, *, expected_head, include_activity=False):
        """Collect visible heads twice; drift is partial, not complete coverage."""
        core.require(core.sha(expected_head) and type(include_activity) is bool,"invalid observation input")
        start=core.now()
        repo=self.identity()
        refs,pages,limits=self._heads()
        if not limits:
            second,_,second_limits=self._heads()
            if second_limits or second!=refs:
                limits.append("inventory changed or second read unavailable")
        core.require(self.identity()["default_branch"]==repo["default_branch"],"default branch drift")
        if refs.get("A.R.C.H") not in (None,expected_head):
            raise ValueError("canonical revision drift")
        if not limits and (refs.get("A.R.C.H")!=expected_head or repo["default_branch"] not in refs):
            limits.append("canonical or default ref unavailable")
        activity={}
        cache={}
        if include_activity:
            for name,tip in refs.items():
                if tip not in cache:
                    try:
                        data,_=self._get("/git/commits/"+tip)
                        core.require(data["sha"]==tip,"commit identity mismatch")
                        stamp=data["committer"]["date"];core.instant(stamp)
                        cache[tip]=stamp
                    except (ValueError,TypeError,KeyError):
                        cache[tip]=None
                if cache[tip] is not None:
                    activity[name]={"tip":tip,"committed_at":cache[tip]}
        final_refs,_,final_limits=self._heads()
        if not limits and (final_limits or final_refs!=refs):
            limits.append("inventory changed during metadata collection")
        if final_refs.get("A.R.C.H") not in (None,expected_head):
            raise ValueError("canonical revision drift")
        core.require(self.identity()["default_branch"]==repo["default_branch"],"default branch drift")
        coverage="complete" if not limits else "partial" if pages else "failed"
        if coverage=="failed":
            refs,activity={},{}
        return core.observation_provenance(source="github:rest",refs=refs,pages=pages,coverage=coverage,
             limitations=limits,started_at=start,completed_at=core.now(),
             permission_scope="authorized_visible" if self._token else "public" if not repo["private"] else "unknown",
             reference="GitHub REST visible repository branches",
             activity=activity,activity_coverage=("not_requested" if not include_activity else
                 "complete" if coverage=="complete" and len(activity)==len(refs) else
                 "partial" if activity else "unavailable"))

    def collect_open_prs(self, *, source_head, tip, branch_name):
        core.require(core.sha(source_head) and core.sha(tip),"invalid PR target")
        core.branch_name(branch_name)
        self.identity()
        before,_,before_limits=self._heads()
        core.require(not before_limits and before.get("A.R.C.H")==source_head and before.get(branch_name)==tip,"PR target inventory unavailable or changed")
        def norm(x):
            core.require(x["state"]=="open" and type(x["number"]) is int and x["number"]>0,"invalid open PR")
            base,head=x["base"],x["head"]
            ids=[base["repo"]["id"],head["repo"]["id"]]
            core.require(all(type(i) is int and i>0 for i in ids),"unavailable PR repository identity")
            return {"number":x["number"],"base":core.branch_name(base["ref"]),"head":core.branch_name(head["ref"]),
                    "base_repository_id":ids[0],"head_repository_id":ids[1],"state":"open",
                    "reference":"github:pulls/"+str(x["number"])}
        items,_,limits=self._page_items("/pulls",{"state":"open"},norm,lambda x:x["number"])
        after,_,after_limits=self._heads()
        if after_limits or before!=after:
            limits.append("inventory changed during PR collection")
        self.identity()
        return {"provider_id":self.provider_id,"repository":self.repository,"source_head":source_head,"tip":tip,
                "recorded_at":core.now(),"coverage":"partial" if limits else "complete","limitations":limits,"items":items}

    def compare_exact(self, base, head):
        core.require(core.sha(base) and core.sha(head),"comparison requires exact revisions")
        data,_=self._get("/compare/"+base+"..."+head,{"per_page":1,"page":1})
        core.require(data["base_commit"]["sha"]==base and core.sha(data["merge_base_commit"]["sha"])
                     and data["status"] in ("identical","ahead","behind","diverged")
                     and type(data["ahead_by"]) is int and data["ahead_by"]>=0 and
                     type(data["behind_by"]) is int and data["behind_by"]>=0,"comparison identity or shape mismatch")
        contained=data["merge_base_commit"]["sha"]==base and data["behind_by"]==0 and data["status"] in ("identical","ahead")
        return {"base":base,"head":head,"relation":"base_ancestor_or_equal" if contained else "ancestry_not_established",
                "reference":"github:compare/"+base+"..."+head}

    def _tag_commit(self,tag):
        from urllib.parse import quote
        core.require(type(tag) is str and bool(tag) and not any(ord(c)<32 for c in tag),"invalid tag")
        ref,_=self._get("/git/ref/tags/"+quote(tag,safe=""))
        core.require(ref["ref"]=="refs/tags/"+tag,"tag ref mismatch")
        obj=ref["object"]
        seen=set()
        for _ in range(8):
            core.require(core.sha(obj["sha"]) and obj["sha"] not in seen,"invalid tag object")
            seen.add(obj["sha"])
            if obj["type"]=="commit":
                commit,_=self._get("/git/commits/"+obj["sha"])
                core.require(commit["sha"]==obj["sha"],"tag commit mismatch")
                return obj["sha"]
            core.require(obj["type"]=="tag","tag does not resolve to a commit")
            data,_=self._get("/git/tags/"+obj["sha"])
            core.require(data["sha"]==obj["sha"],"tag object mismatch")
            obj=data["object"]
        raise ValueError("tag dereference bound reached")

    def collect_scope_evidence(self, scope, *, source_head, integration_targets):
        """Observe exact ancestry and current release tag targets, never decide release."""
        core.require(core.ident(scope.get("id"),"scope") and core.sha(scope.get("base")) and core.sha(scope.get("head"))
                     and core.sha(source_head) and type(integration_targets) is dict and len(integration_targets)<=20,"invalid scope evidence input")
        self.identity()
        before,_,before_limits=self._heads()
        core.require(not before_limits and before.get("A.R.C.H")==source_head and all(before.get(n)==t for n,t in integration_targets.items()),"scope comparison inventory unavailable or changed")
        integration,releases,limits=[],[],[]
        for name,tip in sorted(integration_targets.items()):
            core.branch_name(name);core.require(core.sha(tip),"invalid comparison target")
            try:
                integration.append({"name":name,**self.compare_exact(scope["head"],tip)})
            except (ValueError,TypeError,KeyError):
                limits.append("integration comparison unavailable: "+name)
        def norm(x):
            core.require(type(x["id"]) is int and x["id"]>0 and type(x["draft"]) is bool and type(x["prerelease"]) is bool
                         and type(x["tag_name"]) is str and bool(x["tag_name"]),"invalid release record")
            return {"id":x["id"],"tag":x["tag_name"],"draft":x["draft"],"prerelease":x["prerelease"],
                    "published_at":x["published_at"]}
        items,_,page_limits=self._page_items("/releases",{},norm,lambda x:x["id"])
        limits+=page_limits
        # Bound per-release lookups, never infer absence from a capped list.
        if len(items)>30:
            limits.append("release evidence bound reached")
        for release in items[:30]:
            if release["draft"]:
                continue
            try:
                core.instant(release["published_at"])
                tip=self._tag_commit(release["tag"])
                cmp=self.compare_exact(scope["head"],tip)
                # Detect mutable tag drift during this observation.
                core.require(self._tag_commit(release["tag"])==tip,"release tag drift")
                releases.append({"id":release["id"],"tag":release["tag"],"commit":tip,
                    "published_at":release["published_at"],"prerelease":release["prerelease"],
                    "relation":cmp["relation"],"reference":"github:releases/"+str(release["id"])})
            except (ValueError,TypeError,KeyError):
                limits.append("published release target unavailable: "+str(release["id"]))
        after,_,after_limits=self._heads()
        if after_limits or before!=after:
            limits.append("inventory changed during scope evidence collection")
        self.identity()
        return {"provider_id":self.provider_id,"repository":self.repository,"source_head":source_head,"recorded_at":core.now(),
                "scope_id":scope["id"],"base":scope["base"],"head":scope["head"],
                "integration":integration,"releases":releases,"limitations":sorted(set(limits)),
                "interpretation":"current_provider_evidence_not_release_decision"}

    def collect_observation_with_scopes(self,state,*,expected_head,scope_ids,integration_names,include_activity=False):
        """Attach bounded provider evidence to an observation; no decisions are accepted."""
        core.validate(state)
        m=state["manifest.json"]
        core.require(m["provider_id"]==self.provider_id and m["repository"]==self.repository,"repository identity mismatch")
        core.require(type(scope_ids) is list and len(scope_ids)<=10 and len(set(scope_ids))==len(scope_ids)
                     and all(core.ident(i,"scope") for i in scope_ids),"invalid requested scopes")
        core.require(type(integration_names) is list and len(integration_names)<=20 and len(set(integration_names))==len(integration_names),"invalid integration targets")
        snapshot=self.collect_observation(expected_head=expected_head,include_activity=include_activity)
        p=snapshot["provenance"]
        if not scope_ids:
            return snapshot
        if snapshot["coverage"]!="complete":
            p["metadata"].update(integration="unavailable",release="unavailable")
            return snapshot
        targets={n:snapshot["refs"][n] for n in integration_names if n in snapshot["refs"]}
        core.require(len(targets)==len(integration_names),"requested integration ref unavailable")
        evidence=[]
        for sid in scope_ids:
            scope=state.get("workspace/scopes/"+sid+".json")
            core.require(scope is not None,"unknown work scope")
            evidence.append(self.collect_scope_evidence(scope,source_head=expected_head,integration_targets=targets))
        after,_,limits=self._heads()
        if limits or after!=snapshot["refs"]:
            snapshot["coverage"]="partial"
            snapshot["limitations"].append("inventory changed during scope observation")
            if p["metadata"]["activity"]=="complete":
                p["metadata"]["activity"]="partial"
        if after.get("A.R.C.H") not in (None,expected_head):
            raise ValueError("canonical revision drift")
        p["metadata"].update(integration="partial",release="partial")
        p["work_scopes"]=evidence
        p["completed_at"]=core.now()
        return snapshot

    def inspect_rename_risk(self, *, expected_head, name, tip, tree, destination):
        """Read-only provider preflight. Never returns an execution grant.

        Inspect bounded visible evidence, including potential provider-managed
        effects. Unseen cross-repository references, classic destination rules,
        Actions consumers and a host-wide exclusion lease cannot be established
        by these reads. An empty result is not exhaustive dependency clearance.
        """
        from urllib.parse import quote
        core.require(core.sha(expected_head) and core.sha(tip) and core.sha(tree),"exact revisions required")
        core.branch_name(name);core.branch_name(destination)
        repo=self.identity()
        snapshot=self.collect_observation(expected_head=expected_head)
        core.require(snapshot["coverage"]=="complete" and snapshot["refs"].get(name)==tip,
                     "rename inventory unavailable or changed")
        refs=snapshot["refs"]
        core._rename_names({"default_branch":repo["default_branch"]},name,destination,refs)
        blockers=[]
        limitations=["cross-repository references and external consumers not exhaustively visible",
                     "classic destination protection and host-wide writer exclusion require independent verification",
                     "GitHub native rename has no expected-tip compare-and-swap parameter"]
        branch=None
        try:
            data,_=self._get("/branches/"+quote(name,safe=""))
            core.require(data["name"]==name and data["commit"]["sha"]==tip and type(data["protected"]) is bool,
                         "branch identity unavailable")
            branch={"protected":data["protected"],"tip":tip}
            if branch["protected"]:
                blockers.append("source branch protected")
        except (ValueError,TypeError,KeyError):
            blockers.append("required source protection unavailable")
            limitations.append("source protection unavailable")
        try:
            commit,_=self._get("/git/commits/"+tip)
            core.require(commit["sha"]==tip and commit["tree"]["sha"]==tree,"source tree mismatch")
        except (ValueError,TypeError,KeyError):
            blockers.append("exact source tree not established")
        rules={}
        for n in (name,destination):
            try:
                items,link=self._get("/rules/branches/"+quote(n,safe=""))
                core.require(type(items) is list and not link and all(type(x) is dict and core._nonblank(x.get("type")) for x in items),
                             "active rule coverage unavailable")
                rules[n]=sorted(x["type"] for x in items)
                if rules[n]:
                    blockers.append("active rules apply to "+("source" if n==name else "destination"))
            except (ValueError,TypeError,KeyError):
                rules[n]=None
                blockers.append("required active branch rules unavailable for "+("source" if n==name else "destination"))
                limitations.append("active branch rules unavailable for "+("source" if n==name else "destination"))
        prs=self.collect_open_prs(source_head=expected_head,tip=tip,branch_name=name)
        affected=[]
        for pr in prs["items"]:
            for side in ("head","base"):
                if pr[side+"_repository_id"]==self.provider_id and pr[side]==name:
                    affected.append({"number":pr["number"],"role":side,
                           "expected_effect":"open PR may close" if side=="head" else "base ref may update"})
        if affected:
            blockers.append("open pull request references source")
        if prs["coverage"]!="complete":
            blockers.append("required open PR coverage incomplete")
            limitations.append("open PR coverage incomplete")
        try:
            cmp=self.compare_exact(tip,refs[repo["default_branch"]])
        except (ValueError,TypeError,KeyError):
            cmp=None
            blockers.append("required default branch ancestry comparison unavailable")
            limitations.append("default branch ancestry comparison unavailable")
        if cmp is not None and cmp["relation"]!="base_ancestor_or_equal":
            blockers.append("source ancestry in default branch not established")
        def deployment(x):
            core.require(type(x["id"]) is int and x["id"]>0 and type(x["ref"]) is str and core.sha(x["sha"]),"invalid deployment")
            return {"id":x["id"],"ref":x["ref"],"sha":x["sha"]}
        deployments,_,limits=self._page_items("/deployments",{"ref":name},deployment,lambda x:x["id"])
        if deployments:
            blockers.append("deployment references source")
        if limits:
            blockers.append("required deployment coverage incomplete")
            limitations.append("deployment coverage incomplete")
        after=self.collect_observation(expected_head=expected_head)
        core.require(after["coverage"]=="complete" and after["refs"]==refs and
                     self.identity()["default_branch"]==repo["default_branch"],"provider inventory changed during preflight")
        # Repeat PR evidence: a stable Git ref does not imply stable PR metadata.
        again=self.collect_open_prs(source_head=expected_head,tip=tip,branch_name=name)
        if again["coverage"]!=prs["coverage"] or sorted(again["items"],key=lambda x:x["number"])!=sorted(prs["items"],key=lambda x:x["number"]):
            blockers.append("open PR metadata changed during preflight")
        return {"repository":self.repository,"provider_id":self.provider_id,"expected_head":expected_head,
                "name":name,"tip":tip,"tree":tree,"destination":destination,"recorded_at":core.now(),
                "inventory_digest":core.library_digest(refs),"source_protection":branch,"active_rules":rules,
                "affected_open_prs":affected,"pr_coverage":prs["coverage"],"default_comparison":cmp,
                "deployment_references":deployments,"deployment_coverage":"partial" if limits else "complete",
                "possible_effects":["old web URLs may redirect","old Git fetch and raw URLs may stop working",
                                    "open PR head may close or base may update","branch protection and rules require review",
                                    "Actions references and external consumers may break"],
                "blockers":sorted(set(blockers)),"limitations":sorted(set(limitations)),
                "coverage":"partial","execution_authorized":False,"retirement_clearance":False,
                "status":"blocked" if blockers else "requires_independent_review"}

    def authority_verifier(self, approve):
        """Bind an exact approval to actual authenticated user/repository access.

        The supplied trusted approval function still must establish owner grant,
        scope, expiry and revocation. Repository write access alone grants no role.
        """
        core.require(self._token is not None and callable(approve),"authenticated user and approval verifier required")
        def verify(request):
            try:
                repo=self.identity()
                user,_=self._get(user=True)
                core.require(type(user.get("login")) is str and user["login"]==request["actor"]
                             and type(user.get("id")) is int and user["id"]>0
                             and request["repository"]==self.repository and request["provider_id"]==self.provider_id,
                             "authenticated actor mismatch")
                core.require(core.AUTHORITY_OPERATIONS.get(request["operation"])==request["required_role"],"role or operation mismatch")
                permissions=repo.get("permissions",{})
                required="pull" if request["required_role"]=="Reader" else "admin" if request["required_role"]=="Owner" else "push"
                core.require(permissions.get(required) is True,"host access denied")
                if request["required_role"]=="Owner":
                    core.require(user["id"]==repo["owner"]["id"],"canonical migration requires repository owner")
                attested=approve(core.deepcopy(request))
                reference=core.check_authority_attestation(attested,request)
                return {"request":core.deepcopy(request),"allowed":True,
                        "reference":reference+"; authenticated GitHub repository access"}
            except Exception:
                return {"request":core.deepcopy(request),"allowed":False,"reference":"host or owner authority unavailable"}
        return verify


def publish_observation_policy(store, *, verifier, **decision):
    """Persist configuration using the supported metadata receipt contract."""
    return _receipt_compatibility_result(store,"configure_observation",
           publish_receipted_metadata(store,operation="configure_observation",verifier=verifier,**decision),decision)


def refresh_configured_observation(store, *, provider_id, repository, expected_head, actor,
                                  authorization, verifier, include_activity=False, window_offset_seconds=None):
    """One due-check invocation, not a background scheduler.

    The host independently triggers this function. Manual mode never writes.
    Current authority and exact configuration are checked for each invocation.
    """
    core.require(isinstance(store,BareGitStore),"unsupported store")
    core.require(store.head()==expected_head,"stale canonical head")
    state=load_tree(store.tree(expected_head))
    before=inventory_heads(store)
    m=_bind_installed(state,before,provider_id,repository)
    policy=state["config/policy.json"]
    if policy["observation_mode"]!="interval":
        return {"status":"manual_mode","candidate":None}
    config=policy["configuration"]
    at=core.now()
    due=core.observation_due(state,at,interval_seconds=config["interval_seconds"],automatic_enabled=True,window_offset_seconds=window_offset_seconds)
    if not due["due"]:
        return {"status":"not_due","candidate":None,**due}
    row=next(r for _,r in core.entries(state,"branches/records/") if r["system_branch"] and r["presence"]=="present")
    core.require_authority(verifier,operation="automatic_observation",manifest=m,actor=actor,
             authorization=authorization,expected_head=expected_head,branch_id=row["id"],expected_tip=expected_head,
             recorded_at=at,payload={"policy":policy,"include_activity":include_activity,"inventory":before})
    try:
        snapshot=collect_bare_observation(store,provider_id=provider_id,repository=repository,
                                         expected_head=expected_head,include_activity=include_activity)
        core.require(snapshot["refs"]==before["refs"] and inventory_heads(store)==before,"inventory drift; reconcile")
    except (ValueError,subprocess.CalledProcessError,UnicodeError):
        core.require(store.head()==expected_head and store.default_ref()=="refs/heads/"+m["default_branch"],"observation target drift; no failure receipt published")
        snapshot=core.observation_provenance(source="git:bare",refs={},pages=0,coverage="failed",limitations=["configured observation failed or inventory changed"],started_at=at,completed_at=core.now(),permission_scope="authorized_visible",reference="isolated configured attempt",activity_coverage="unavailable" if include_activity else "not_requested")
    return _publish_observation(store,expected_head=expected_head,provider_id=provider_id,repository=repository,
                  snapshot=snapshot,recorded_at=core.now(),authorization=authorization,actor=actor,
                  verifier=verifier,operation="automatic_observation",expected_inventory=before if snapshot["coverage"]=="complete" else None)


def _isolated_rename_preflight(store, state, expected_head, request_id):
    """Verify a durable request and all visible refs immediately before dispatch."""
    core.require(isinstance(store,BareGitStore) and not store.git("remote").strip(),
                 "native execution requires disconnected isolated bare store")
    core.require(store.head()==expected_head,"canonical revision drift")
    q=state.get("operations/requests/"+str(request_id)+".json")
    core.require(q is not None and core.ident(request_id,"op"),"unknown operation request")
    core.require(request_id not in core.latest_operation_receipts(state),"operation already attempted; reconcile, never retry")
    m=state["manifest.json"]
    before=inventory_heads(store)
    _bind_installed(state,before,m["provider_id"],m["repository"])
    obs=state["observations/runs/"+q["preflight_observation_id"]+".json"]
    core.require(before["refs"]=={**obs["refs"],"A.R.C.H":expected_head},"preflight inventory drift")
    core._rename_names(m,q["name"],q["destination"],before["refs"])
    record=state["branches/records/"+q["branch_id"]+".json"]
    core.require(record["name"]==q["name"] and record["tip"]==q["expected_tip"] and
                 record["identity_state"]=="observed" and record["presence"]=="present" and
                 record["restrictions"] not in ("Frozen","Read-only","Protected"),"target no longer eligible")
    _lifecycle_ref_readback(store,q["name"],q["expected_tip"],q["expected_tree"])
    return q,before

def execute_isolated_rename(store, *, expected_head, request_id, verifier):
    """Execute native Git rename once in a disconnected, exclusively held fixture.

    A durable unresolved receipt is published before dispatch. If the process
    stops after that point, only readback reconciliation is permitted. No
    remote execution, retry, rollback, or ref create/delete substitute.
    Caller must establish exclusive ownership of the isolated store.
    """
    state=load_tree(store.tree(expected_head))
    q,before=_isolated_rename_preflight(store,state,expected_head,request_id)
    m=state["manifest.json"]
    now=core.now()
    core.require_authority(verifier,operation="rename_execute",manifest=m,actor=q["actor"],
          authorization=q["authorization"],expected_head=expected_head,branch_id=q["branch_id"],
          expected_tip=q["expected_tip"],recorded_at=now,payload={"request":q,"inventory":before,
              "method":"git:branch-m","exclusive_isolated_store_required":True})
    snapshot=collect_bare_observation(store,provider_id=m["provider_id"],repository=m["repository"],
                                      expected_head=expected_head)
    marked=publish_rename_record(store,result=True,verifier=verifier,provider_id=m["provider_id"],
             repository=m["repository"],expected_head=expected_head,request_id=request_id,recorded_at=core.now(),
             snapshot=snapshot,native_method="git:branch-m",native_reference=None,provider_outcome="unknown",
             new_tree=q["expected_tree"],side_effects_verified=False,
             readback=[{"reference":"durable pre-dispatch attempt; outcome unknown","revision":q["expected_tip"]}])
    head=marked["candidate"]
    prior=marked["record"]["id"]
    core.require(marked["record"]["outcome"]=="unresolved","attempt marker missing")
    # Revalidate current state and current authority after publishing the marker.
    expected={**before["refs"],"A.R.C.H":head}
    core.require(store.head()==head and inventory_heads(store)=={"default_branch":before["default_branch"],"refs":expected}
                 and not store.git("remote").strip(),"pre-dispatch drift; reconcile attempt without execution")
    _lifecycle_ref_readback(store,q["name"],q["expected_tip"],q["expected_tree"])
    core.require_authority(verifier,operation="rename_execute",manifest=m,actor=q["actor"],
          authorization=q["authorization"],expected_head=head,branch_id=q["branch_id"],
          expected_tip=q["expected_tip"],recorded_at=core.now(),
          payload={"request":q,"attempt_receipt_id":prior,"inventory":expected,"method":"git:branch-m"})
    core.require(store.head()==head and inventory_heads(store)=={"default_branch":before["default_branch"],"refs":expected}
                 and not store.git("remote").strip(),"pre-dispatch drift; reconcile attempt without execution")
    outcome="succeeded"
    try:
        store.git("branch","-m","--",q["name"],q["destination"])
    except subprocess.CalledProcessError:
        outcome="failed"
    # A crash or error in this phase leaves the durable marker in Git.
    snapshot=collect_bare_observation(store,provider_id=m["provider_id"],repository=m["repository"],expected_head=head)
    actual=inventory_heads(store)
    expected_renamed={**expected}
    expected_renamed[q["destination"]]=expected_renamed.pop(q["name"])
    verified_refs=actual["refs"]==(expected_renamed if outcome=="succeeded" else expected)
    target=q["destination"] if q["destination"] in actual["refs"] else q["name"]
    tip=actual["refs"].get(target)
    tree=store.git("rev-parse",tip+"^{tree}").decode().strip() if tip else None
    final=publish_rename_record(store,result=True,verifier=verifier,provider_id=m["provider_id"],
             repository=m["repository"],expected_head=head,request_id=request_id,recorded_at=core.now(),
             snapshot=snapshot,native_method="git:branch-m",native_reference="isolated native Git dispatch",
             provider_outcome=outcome,new_tree=tree,side_effects_verified=verified_refs and actual["default_branch"]==before["default_branch"],
             readback=[{"reference":"isolated native Git post-dispatch inventory","revision":q["expected_tip"]}],
             expected_previous_receipt=prior)
    return {**final,"provider_execution_performed":True,"native_dispatch_outcome":outcome}


class GitHubNativeRenameClient(GitHubReadClient):
    """Explicitly authorized native rename dispatch, not an automatic writer.

    A host integration must separately publish the request and durable attempt
    marker to A.R.C.H, authenticate the owner/delegation, provide an atomic
    one-use dispatch claim and establish exclusive host write scope. GitHub
    has no expected-tip CAS for native rename. Nothing here creates that lease.
    No retries, create/delete substitute, protection changes or release actions.
    """
    def __init__(self,*args,native_transport=None,**kwargs):
        super().__init__(*args,**kwargs)
        core.require(native_transport is None or callable(native_transport),"invalid native transport")
        self._native_transport=native_transport

    def read_canonical_state(self,expected_head):
        """Verify remote canonical bytes at the exact immutable head."""
        import base64
        core.require(core.sha(expected_head),"canonical revision required")
        repo=self.identity()
        before,_,limits=self._heads()
        core.require(not limits and before.get("A.R.C.H")==expected_head,"canonical head unavailable or changed")
        commit,_=self._get("/git/commits/"+expected_head)
        tree=commit["tree"]["sha"]
        core.require(commit["sha"]==expected_head and core.sha(tree),"canonical commit mismatch")
        data,_=self._get("/git/trees/"+tree,{"recursive":"1"})
        core.require(data["sha"]==tree and data.get("truncated") is False and type(data.get("tree")) is list
                     and len(data["tree"])<=2500,"canonical tree coverage unavailable")
        files={}
        size=0
        for entry in data["tree"]:
            if entry["type"]=="tree" and entry["mode"]=="040000":
                continue
            path,blob=entry["path"],entry["sha"]
            core.require(type(path) is str and path not in files and entry["type"]=="blob" and
                         entry["mode"]=="100644" and core.sha(blob),"unsupported canonical tree entry")
            if path not in core.PACKAGE_PATHS and path not in VIEW_PATHS:
                core.schema_name(path)
            obj,_=self._get("/git/blobs/"+blob)
            core.require(obj["sha"]==blob and obj["encoding"]=="base64" and type(obj["content"]) is str,
                         "canonical blob unavailable")
            raw=base64.b64decode("".join(obj["content"].splitlines()),validate=True)
            size+=len(raw)
            core.require(size<=16*1024*1024,"canonical byte bound reached")
            value=raw.decode("utf-8")
            core.require(core.git_blob_sha(value)==blob,"canonical blob digest mismatch")
            files[path]=value
        state=load_tree(files)
        _bind_installed(state,{"default_branch":repo["default_branch"],"refs":before},self.provider_id,self.repository)
        after,_,limits=self._heads()
        core.require(not limits and before==after and self.identity()["default_branch"]==repo["default_branch"],
                     "canonical inventory changed during verification")
        return state

    def _pending_target(self,state,request_id):
        q=state.get("operations/requests/"+str(request_id)+".json")
        core.require(core.ident(request_id,"op") and q is not None,"unknown operation request")
        record=state["branches/records/"+q["branch_id"]+".json"]
        core.require(record["name"]==q["name"] and record["tip"]==q["expected_tip"] and
                     record["identity_state"]=="observed" and record["presence"]=="present" and
                     record["restrictions"] not in ("Frozen","Read-only","Protected"),"target no longer eligible")
        return q

    def _risk_for_request(self,state,q,expected_head):
        risk=self.inspect_rename_risk(expected_head=expected_head,name=q["name"],tip=q["expected_tip"],
                                      tree=q["expected_tree"],destination=q["destination"])
        obs=state["observations/runs/"+q["preflight_observation_id"]+".json"]
        expected={**obs["refs"],"A.R.C.H":expected_head}
        core.require(risk["inventory_digest"]==core.library_digest(expected),"request inventory changed")
        core.require(not risk["blockers"] and risk["source_protection"]=={"protected":False,"tip":q["expected_tip"]}
                     and risk["active_rules"]=={q["name"]:[],q["destination"]:[]}
                     and risk["pr_coverage"]=="complete" and risk["deployment_coverage"]=="complete"
                     and risk["default_comparison"] is not None and
                     risk["default_comparison"]["relation"]=="base_ancestor_or_equal",
                     "provider preflight blocked or unavailable")
        return risk

    def prepare_attempt(self, *, expected_head, request_id, approve):
        """Stage an attempt marker; the host must publish and verify it first."""
        state=self.read_canonical_state(expected_head)
        q=self._pending_target(state,request_id)
        core.require(request_id not in core.latest_operation_receipts(state),"operation already attempted")
        risk=self._risk_for_request(state,q,expected_head)
        snapshot=self.collect_observation(expected_head=expected_head)
        core.require(snapshot["coverage"]=="complete" and
                     core.library_digest(snapshot["refs"])==risk["inventory_digest"],"attempt inventory changed")
        updated=core.prepare_rename_result(state,provider_id=self.provider_id,repository=self.repository,
                 expected_head=expected_head,request_id=request_id,recorded_at=core.now(),snapshot=snapshot,
                 native_method="github:branch-rename",native_reference=None,provider_outcome="unknown",
                 new_tree=q["expected_tree"],side_effects_verified=False,
                 readback=[{"reference":"durable pre-dispatch GitHub attempt; risk digest "+core.library_digest(risk),
                            "revision":q["expected_tip"]}],verifier=self.authority_verifier(approve))
        receipt=core.latest_operation_receipts(updated)[request_id]
        return {"state":updated,"attempt_receipt_id":receipt["id"],"risk":risk,
                "publication_required":True,"provider_execution_performed":False}

    def dispatch_prepared(self, *, expected_head, request_id, attempt_receipt_id, approve, consume_exclusive_claim):
        """One provider-native POST after independently consumed exclusive claim.

        No fallback writes. This is a host-bound interface, not a scheduler or
        built-in lock/credential store. An ambiguous dispatch remains unresolved.
        The caller must persist the actual readback through prepare_rename_result.
        """
        core.require(self._token is not None and callable(consume_exclusive_claim),"authenticated exclusive claim required")
        state=self.read_canonical_state(expected_head)
        q=self._pending_target(state,request_id)
        marker=core.latest_operation_receipts(state).get(request_id)
        core.require(marker is not None and marker["id"]==attempt_receipt_id and marker["previous_receipt_id"] is None
                     and marker["native_method"]=="github:branch-rename" and marker["outcome"]=="unresolved"
                     and marker["provider_outcome"]=="unknown" and marker["native_reference"] is None
                     and marker["side_effects_verified"] is False and marker["observed_coverage"]=="complete"
                     and len(marker["readback"])==1 and marker["readback"][0]["reference"].startswith("durable pre-dispatch GitHub attempt; risk digest "),
                     "durable fresh attempt marker required")
        obs=state["observations/runs/"+q["preflight_observation_id"]+".json"]
        core.require(marker["observed_refs"]=={**obs["refs"],"A.R.C.H":marker["expected_head"]},
                     "attempt marker does not bind pre-dispatch inventory")
        risk=self._risk_for_request(state,q,expected_head)
        payload={"request":q,"attempt_receipt_id":attempt_receipt_id,"provider_risk":risk,
                 "exclusive_host_window_required":True,"one_use_dispatch_required":True,
                 "unverified_effects_require_independent_review":True}
        m=state["manifest.json"]
        authority=core.require_authority(self.authority_verifier(approve),operation="rename_execute",manifest=m,
                   actor=q["actor"],authorization=q["authorization"],expected_head=expected_head,
                   branch_id=q["branch_id"],expected_tip=q["expected_tip"],recorded_at=core.now(),payload=payload)
        claim_request={"repository":self.repository,"provider_id":self.provider_id,"expected_head":expected_head,
                       "request_id":request_id,"attempt_receipt_id":attempt_receipt_id,
                       "payload_digest":core.library_digest(payload),"authority_reference":authority}
        claim=consume_exclusive_claim(core.deepcopy(claim_request))
        core.require(type(claim) is dict and set(claim)=={"request","allowed","reference"}
                     and claim["allowed"] is True and core.json_text(claim["request"])==core.json_text(claim_request)
                     and core._nonblank(claim["reference"]),"exclusive dispatch claim denied or unbound")
        again=self._risk_for_request(state,q,expected_head)
        core.require({k:v for k,v in again.items() if k!="recorded_at"}=={k:v for k,v in risk.items() if k!="recorded_at"},
                     "provider preflight changed after claim; reconcile without dispatch")
        # Grant and host access may be revoked while obtaining the exclusive claim.
        core.require_authority(self.authority_verifier(approve),operation="rename_execute",manifest=m,
                   actor=q["actor"],authorization=q["authorization"],expected_head=expected_head,
                   branch_id=q["branch_id"],expected_tip=q["expected_tip"],recorded_at=core.now(),payload=payload)
        refs,_,limits=self._heads()
        core.require(not limits and core.library_digest(refs)==risk["inventory_digest"] and
                     self.identity()["default_branch"]==m["default_branch"],"last ref check changed")
        # The exclusive claim is externally enforced. The native API itself has
        # no revision lease. Even HTTP success requires post-operation readback.
        outcome,reference=self._native_post(q["name"],q["destination"],q["expected_tip"])
        return {"request_id":request_id,"attempt_receipt_id":attempt_receipt_id,
                "provider_outcome":outcome,"native_reference":reference,"native_method":"github:branch-rename",
                "provider_execution_attempted":True,"readback_required":True,"publication_performed":False,
                "status":"unresolved","exclusive_claim_reference":claim["reference"]}

    def _native_post(self,name,destination,tip):
        """Only invoked by dispatch_prepared; do not retry ambiguous responses."""
        import json
        import re
        from urllib.parse import quote
        from urllib.request import Request,build_opener,HTTPRedirectHandler
        core.branch_name(name);core.branch_name(destination)
        path=self._prefix+"/branches/"+quote(name,safe="")+"/rename"
        body={"new_name":destination}
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                return None
        try:
            if self._native_transport is not None:
                data,reference=self._native_transport(path,body)
            else:
                headers={"Accept":"application/vnd.github+json","Content-Type":"application/json",
                         "X-GitHub-Api-Version":"2022-11-28","User-Agent":"ARCH-explicit-native-rename",
                         "Authorization":"Bearer "+self._token}
                request=Request("https://api.github.com"+path,data=json.dumps(body).encode("utf-8"),
                                headers=headers,method="POST")
                with build_opener(NoRedirect()).open(request,timeout=20) as response:
                    raw=response.read(1024*1024+1)
                    core.require(response.status==201 and len(raw)<=1024*1024,"native response unavailable")
                    data=json.loads(raw)
                    reference=response.headers.get("X-GitHub-Request-Id")
            core.require(data["name"]==destination and data["commit"]["sha"]==tip and
                         type(reference) is str and re.fullmatch(r"[A-Za-z0-9:_-]{1,200}",reference),"native response unverified")
            return "succeeded","github:request/"+reference
        except Exception:
            # A network/provider error does not prove the operation failed.
            # Never print the body, token, exception or remote response.
            return "unknown",None


def _record_delta(original, state, updated, *, exclude=()):
    """Exact canonical byte changes, excluding operation envelope and views."""
    core.require(set(state)<=set(updated),"canonical record removal prohibited")
    return [{"path":p,"before":core.git_blob_sha(original[p]) if p in state else None,
             "after":core.git_blob_sha(core.json_text(updated[p]))}
            for p in sorted(updated) if p not in exclude and (p not in state or updated[p]!=state[p])]

def _publish_operation_state(store, expected, before, state, updated, at, *, preserve_ref=None,preserve_head=None):
    original=store.tree(expected)
    files={**{p:original[p] for p in core.PACKAGE_PATHS},**core.prepare_files(updated,expected,at)}
    for p,v in state.items():
        if updated.get(p)==v:
            files[p]=original[p]
    load_tree(files)
    candidate=store.create(files,expected)
    core.require(store.tree(candidate)==files,"operation tree mismatch")
    if preserve_ref is None:
        _adoption_transaction(store,before,candidate,expected)
        _adoption_readback(store,before,candidate,files)
    else:
        core.require(inventory_heads(store)==before and store.head()==expected,"migration input drift")
        core.require(preserve_ref.startswith("arch-preserved/") and preserve_ref not in before["refs"] and core.sha(preserve_head),"invalid preservation ref")
        for n in before["refs"]:
            a,b=n.casefold(),preserve_ref.casefold()
            core.require(a!=b and not a.startswith(b+"/") and not b.startswith(a+"/"),"preservation ref collision")
        lines=["start"]
        for name,tip in sorted(before["refs"].items()):
            if name!="A.R.C.H":
                lines+=["option no-deref","verify refs/heads/"+name+" "+tip]
        lines+=["option no-deref","create refs/heads/"+preserve_ref+" "+preserve_head,
                "option no-deref","update "+REF+" "+candidate+" "+expected,"prepare","commit",""]
        store.reject_symbolic_canonical()
        store.git("update-ref","--stdin",data="\n".join(lines).encode())
        wanted={"default_branch":before["default_branch"],"refs":{**before["refs"],"A.R.C.H":candidate,preserve_ref:preserve_head}}
        core.require(inventory_heads(store)==wanted and store.head()==candidate and store.tree(candidate)==files,
                     "migration outcome unresolved; no retry")
        load_tree(files)
    return candidate

def _metadata_intent(store, *, operation, verifier, decision, updated, state, before, original, request_id=None, preserve_ref=None):
    m=state["manifest.json"]
    _require_recording_time(decision["recorded_at"])
    head=decision["expected_head"]
    if operation in ("canonical_migration","configure_observation"):
        row=next(r for _,r in core.entries(state,"branches/records/") if r["system_branch"] and r["presence"]=="present")
    else:
        row=state["branches/records/"+decision["branch_id"]+".json"]
    name=row["name"]
    presence="present" if name in before["refs"] else "absent"
    tip=before["refs"].get(name,row["tip"])
    historical_review = operation == "review_report" and decision["review_status"] != "accepted"
    core.require(row["presence"]==presence and (row["system_branch"] or
                 (tip==row["tip"] and (historical_review or tip==decision["expected_tip"]))),
                 "metadata target ref changed")
    tree=store.git("rev-parse",tip+"^{tree}").decode().strip()
    if "expected_tree" in decision:
        core.require(tree==decision["expected_tree"],"metadata target tree changed")
    actor=decision.get("actor",decision.get("reporter",decision.get("reviewer")))
    at=decision["recorded_at"]
    reference=core.require_authority(verifier,operation=operation,manifest=m,actor=actor,
                 authorization=decision["authorization"],expected_head=head,branch_id=row["id"],expected_tip=tip,
                 recorded_at=at,payload=decision)
    rid=request_id or core.allocate("op",state)
    q={"schema_version":1,"repository_id":m["id"],"branch_id":row["id"],"id":rid,
       "kind":"canonical_migration" if operation=="canonical_migration" else "metadata","operation":operation,
       "record_type":"request","name":name,"expected_head":head,"expected_tip":tip,"expected_tree":tree,
       "target_presence":presence,"expected_refs":core.deepcopy(before["refs"]),"payload_digest":core.library_digest(decision),
       "planned_changes":_record_delta(original,state,updated),"preservation_ref":preserve_ref,
       "preservation_plan":"preserve former canonical generation at exact original head; atomic replacement at reserved name" if preserve_ref else "canonical metadata only; preserve every project ref and all prior records",
       "actor":actor,"authorization":decision["authorization"],"authority_reference":reference,
       "reason":decision.get("reason","explicit observation configuration"),"recorded_at":at}
    path="operations/requests/"+rid+".json"
    intent={**core.deepcopy(state),path:q}
    staged={**updated,path:q}
    core.validate(intent);core.validate(staged)
    ih=_publish_operation_state(store,head,before,state,intent,at)
    return q,ih,intent,staged

def _actual_metadata_delta(before, after, *, exclude=()):
    """Use actual Git bytes, not parsed JSON equality."""
    ignored = set(exclude) | VIEW_PATHS
    core.require(set(before) - ignored <= set(after) - ignored, "operation removed existing paths")
    changes = []
    for path in sorted(set(after) - ignored):
        if before.get(path) == after[path]:
            continue
        core.require(path not in core.PACKAGE_PATHS and not path.startswith(("operations/requests/", "operations/receipts/")),
                     "unexpected operation envelope or package change")
        core.schema_name(path)
        changes.append({"path":path,"before":core.git_blob_sha(before[path]) if path in before else None,
                        "after":core.git_blob_sha(after[path])})
    return changes


def _metadata_effect(store, q, intent_head, effect_head):
    """Verify exact durable intent and direct result, excluding derived views."""
    original=store.tree(q["expected_head"])
    intent=store.tree(intent_head)
    path="operations/requests/"+q["id"]+".json"
    core.require(store.git("rev-list","--parents","-n","1",intent_head).decode().split()==[intent_head,q["expected_head"]]
                 and core.strict_json(intent[path])==q
                 and set(intent)-VIEW_PATHS==set(original)-VIEW_PATHS|{path}
                 and all(intent[p]==v for p,v in original.items() if p not in VIEW_PATHS),
                 "intent ancestry or bytes mismatch")
    observed=store.tree(effect_head)
    if effect_head==intent_head:
        return []
    core.require(store.git("rev-list","--parents","-n","1",effect_head).decode().split()==[effect_head,intent_head],
                 "unexpected operation ancestry; no result fabricated")
    # Historical effect packages can predate the currently installed source.
    # The exact path/blob comparison binds the effect to its own intent.
    return _actual_metadata_delta(intent,observed)


def _inspect_metadata_effect(store, q, prior, intent_head, expected_head, *, max_commits=None):
    request_id=q["id"]
    effect_head=expected_head
    if prior is not None:
        core.require(prior["intent_head"]==intent_head,"reconciliation intent mismatch")
        effect_head=prior["observed_head"]
        # Only receipt-only descendants of the original effect are eligible.
        cursor=expected_head
        visited=0
        while cursor!=effect_head:
            visited+=1
            core.require(max_commits is None or visited<=max_commits,"receipt ancestry bound reached")
            parents=store.git("rev-list","--parents","-n","1",cursor).decode().split()
            core.require(len(parents)==2,"unexpected reconciliation ancestry")
            parent=parents[1]
            old=store.tree(parent);new=store.tree(cursor)
            added=set(new)-set(old)-VIEW_PATHS
            core.require(len(added)==1 and all(new.get(p)==v for p,v in old.items() if p not in VIEW_PATHS),
                         "non-receipt changes after operation")
            receipt_path=next(iter(added))
            record=core.strict_json(new[receipt_path])
            core.require(receipt_path=="operations/receipts/"+record.get("id","")+".json"
                         and record.get("request_id")==request_id and record.get("outcome")=="unresolved"
                         and record.get("intent_head")==intent_head and record.get("observed_head")==effect_head,
                         "unrelated receipt after operation")
            cursor=parent
    changes=_metadata_effect(store,q,intent_head,effect_head)
    return effect_head,changes


def inspect_metadata_reconciliation(store, *, request_id, expected_head, max_commits=128):
    """Read-only, bounded exact intent/effect investigation; never dispatch."""
    core.require(isinstance(store,BareGitStore) and store.head()==expected_head,"reconciliation head changed")
    core.require(type(max_commits) is int and 1<=max_commits<=10000,"invalid ancestry bound")
    before=inventory_heads(store)
    state=load_tree(store.tree(expected_head))
    path="operations/requests/"+str(request_id)+".json"
    q=state.get(path)
    core.require(q is not None and q["kind"] in ("metadata","canonical_migration"),"unknown metadata request")
    prior=core.latest_operation_receipts(state).get(request_id)
    out={"request_path":path,"request_id":request_id,"canonical_head":expected_head,
         "receipt_paths":[p for p,r in core.entries(state,"operations/receipts/") if r["request_id"]==request_id],
         "intent_head":None,"effect_head":None,"status":"unresolved","execution_authorized":False,"automatic_retry":False}
    try:
        if prior is not None and prior["outcome"]!="unresolved":
            verified=verify_metadata_receipt(store,expected_head=expected_head,request_id=request_id)
            out.update(status="terminal",recorded_outcome=verified["status"],intent_head=prior["intent_head"],effect_head=prior["observed_head"])
        else:
            # Without a receipt, a supported effect is either the exact intent
            # or its single direct child. Never search unrelated refs or guess.
            if prior is None:
                parents=store.git("rev-list","--parents","-n","1",expected_head).decode().split()
                core.require(len(parents)==2,"unexpected intent ancestry")
                intent=expected_head if parents[1]==q["expected_head"] else parents[1]
            else:
                intent=prior["intent_head"]
            effect,changes=_inspect_metadata_effect(store,q,prior,intent,expected_head,max_commits=max_commits)
            wanted={**q["expected_refs"],"A.R.C.H":expected_head}
            if effect!=intent and q["kind"]=="canonical_migration":
                wanted[q["preservation_ref"]]=q["expected_head"]
            matches=before["refs"]==wanted
            out.update(status="intent_verified",intent_head=intent,effect_head=effect,
                       effect_state="intent_only" if effect==intent else "planned_effect" if changes==q["planned_changes"] else "unexpected_effect",
                       current_refs_match=matches,changed_records=changes)
    except (ValueError,KeyError,subprocess.CalledProcessError):
        out["limitation"]="exact intent/effect evidence unavailable or inconsistent; inspect without replay"
    core.require(store.head()==expected_head and inventory_heads(store)==before,"reconciliation inspection input drift")
    return out


def reconcile_metadata_operation(store, *, request_id, intent_head, expected_head):
    """Append readback evidence only; never dispatch or repeat an operation."""
    core.require(isinstance(store,BareGitStore) and store.head()==expected_head,"reconciliation head changed")
    current_files=store.tree(expected_head)
    current=load_tree(current_files)
    q=current.get("operations/requests/"+str(request_id)+".json")
    core.require(q is not None and q["kind"] in ("metadata","canonical_migration"),"unknown metadata request")
    prior=core.latest_operation_receipts(current).get(request_id)
    core.require(prior is None or prior["outcome"]=="unresolved","metadata result already terminal; no replay")
    effect_head,changes=_inspect_metadata_effect(store,q,prior,intent_head,expected_head)
    actual=inventory_heads(store)
    # Receipt schema binds the historical effect head; the current canonical head
    # is separately lease-checked. Other refs are actual current readback.
    core.require(actual["refs"].get("A.R.C.H")==expected_head,"reconciliation inventory drift")
    observed_refs={**actual["refs"],"A.R.C.H":effect_head}
    wanted={**q["expected_refs"],"A.R.C.H":effect_head}
    if effect_head==intent_head:
        outcome="failed" if observed_refs==wanted else "unresolved"
    else:
        if q["kind"]=="canonical_migration":
            wanted[q["preservation_ref"]]=q["expected_head"]
        outcome="verified" if changes==q["planned_changes"] and observed_refs==wanted else "unresolved"
    at=core.now()
    core.require(core.instant(at)>core.instant(prior["recorded_at"] if prior else q["recorded_at"]),"receipt time must advance")
    rid=core.allocate("op",current)
    receipt={"schema_version":1,"repository_id":q["repository_id"],"branch_id":q["branch_id"],"id":rid,
             "kind":q["kind"],"operation":q["operation"],"record_type":"receipt","request_id":request_id,
             "previous_receipt_id":prior["id"] if prior else None,"intent_head":intent_head,
             "expected_head":expected_head,"observed_head":effect_head,
             "observed_tree":store.git("rev-parse",effect_head+"^{tree}").decode().strip(),
             "observed_refs":observed_refs,"changed_records":changes,"outcome":outcome,
             "readback_reference":"historical isolated Git effect tree and current unrelated ref readback",
             "limitations":[] if outcome!="unresolved" else ["planned changes or unrelated refs differ; reconcile without retry"],
             "recorded_at":at}
    path="operations/receipts/"+rid+".json"
    result={**current,path:receipt}
    core.validate(result)
    head=_publish_operation_state(store,expected_head,actual,current,result,at)
    return {"status":outcome,"candidate":head,"operation_head":effect_head,"intent_head":intent_head,
            "request_id":request_id,"receipt_path":path,"record":receipt}

def _execute_metadata_plan(store,q,ih,intent,staged,verifier,decision):
    before=inventory_heads(store)
    m=intent["manifest.json"]
    expected={**q["expected_refs"],"A.R.C.H":ih}
    current=ih
    try:
        core.require(before["refs"]==expected and store.head()==ih,"intent inventory drift")
        core.require_authority(verifier,operation=q["operation"],manifest=m,actor=q["actor"],
                 authorization=q["authorization"],expected_head=ih,branch_id=q["branch_id"],expected_tip=q["expected_tip"],
                 recorded_at=core.now(),payload={"request":q,"original_payload":decision})
        core.require(inventory_heads(store)==before,"authority recheck inventory drift")
        current=_publish_operation_state(store,ih,before,intent,staged,core.now(),
               preserve_ref=q["preservation_ref"],preserve_head=q["expected_head"] if q["preservation_ref"] else None)
    except (ValueError,subprocess.CalledProcessError):
        # A failure can occur after a write. Inspect actual state and only then
        # classify; do not repeat the intended operation.
        current=store.head()
    return reconcile_metadata_operation(store,request_id=q["id"],intent_head=ih,expected_head=current)

def publish_receipted_metadata(store, *, operation, verifier, **decision):
    """Uniform authorized metadata entry point with durable intent and actual result.

    The existing low-level staging/publishing primitives remain compatibility
    internals. A denied initial request writes nothing. After intent publication
    a denied recheck or failed transaction is reconciled against actual Git.
    """
    core.require(isinstance(store,BareGitStore) and operation in core.METADATA_OPERATIONS-{"canonical_migration"},"unsupported metadata operation")
    head=decision["expected_head"]
    core.require(store.head()==head,"stale canonical head")
    original=store.tree(head);state=load_tree(original);before=inventory_heads(store)
    _bind_installed(state,before,decision["provider_id"],decision["repository"])
    core.require(not core.pending_rename_requests(state) and not core.pending_metadata_requests(state),"prior operation unresolved")
    prepare={"lifecycle_decision":core.prepare_lifecycle_decision,"workspace_decision":core.prepare_workspace_decision,
             "context_decision":core.prepare_context_decision,"submit_report":core.prepare_report,
             "review_report":core.prepare_report_review,"configure_observation":core.prepare_observation_policy}[operation]
    updated=prepare(state,**decision,**({"verifier":verifier} if operation not in ("lifecycle_decision","workspace_decision") else {}))
    q,ih,intent,staged=_metadata_intent(store,operation=operation,verifier=verifier,decision=decision,
               updated=updated,state=state,before=before,original=original)
    return _execute_metadata_plan(store,q,ih,intent,staged,verifier,decision)

def migrate_canonical_generation(store, *, provider_id, repository, expected_head, expected_inventory,
                                 preservation_ref, actor, authorization, reason, recorded_at, verifier):
    """Owner-only replacement at the R1 reserved name, preserving the former generation.

    The archive ref retains the exact former canonical commit; the new canonical
    commit is a direct descendant of the durable migration intent. Creation of
    the preservation ref and advancement of the reserved ref are atomic in the
    isolated store. No native rename of the reserved name, deletion, force,
    source changes or arbitrary alternate discovery name.
    """
    core.require(isinstance(store,BareGitStore),"unsupported migration store")
    before=inventory_heads(store)
    core.require(before==expected_inventory and before["refs"].get("A.R.C.H")==expected_head and store.head()==expected_head,"migration inventory drift")
    original=store.tree(expected_head);state=load_tree(original);m=_bind_installed(state,before,provider_id,repository)
    core.require(not core.pending_rename_requests(state) and not core.pending_metadata_requests(state),"prior operation unresolved")
    core.require(core.branch_name(preservation_ref)==preservation_ref and preservation_ref.startswith("arch-preserved/"),"preservation ref required")
    for n in before["refs"]:
        a,b=n.casefold(),preservation_ref.casefold()
        core.require(a!=b and not a.startswith(b+"/") and not b.startswith(a+"/"),"preservation ref collision")
    rid=core.allocate("op",state)
    updated=core.deepcopy(state)
    generation={"number":m.get("canonical_generation",{}).get("number",1)+1,"preserved_ref":preservation_ref,
                "preserved_head":expected_head,"migration_request_id":rid}
    for p in ("manifest.json","repository/repository.json"):
        updated[p]["canonical_generation"]=core.deepcopy(generation)
    decision={"provider_id":provider_id,"repository":repository,"expected_head":expected_head,"expected_inventory":expected_inventory,
              "preservation_ref":preservation_ref,"actor":actor,"authorization":authorization,"reason":reason,"recorded_at":recorded_at}
    q,ih,intent,staged=_metadata_intent(store,operation="canonical_migration",verifier=verifier,decision=decision,
            updated=updated,state=state,before=before,original=original,request_id=rid,preserve_ref=preservation_ref)
    return _execute_metadata_plan(store,q,ih,intent,staged,verifier,decision)


def verify_metadata_receipt(store, *, expected_head, request_id):
    """Read exact historical intent/result commits; does not assert current host refs."""
    core.require(store.head()==expected_head,"verification head drift")
    state=load_tree(store.tree(expected_head))
    q=state.get("operations/requests/"+str(request_id)+".json")
    p=core.latest_operation_receipts(state).get(request_id)
    core.require(q is not None and p is not None and q["kind"] in ("metadata","canonical_migration"),"metadata receipt unavailable")
    original=store.tree(q["expected_head"])
    intent=store.tree(p["intent_head"])
    observed=store.tree(p["observed_head"])
    core.require(store.git("rev-list","--parents","-n","1",p["intent_head"]).decode().split()==[p["intent_head"],q["expected_head"]]
                 and core.strict_json(intent["operations/requests/"+request_id+".json"])==q,
                 "receipt intent ancestry mismatch")
    core.require(store.git("rev-parse",p["observed_head"]+"^{tree}").decode().strip()==p["observed_tree"],"receipt tree mismatch")
    core.require(store.git("merge-base","--is-ancestor",p["observed_head"],expected_head)==b"","observed result not in canonical ancestry")
    core.require(_metadata_effect(store,q,p["intent_head"],p["observed_head"])==p["changed_records"],
                 "receipt does not account for exact operation paths and bytes")
    for change in p["changed_records"]:
        path=change["path"]
        core.require((core.git_blob_sha(original[path]) if path in original else None)==change["before"] and
                     path in observed and core.git_blob_sha(observed[path])==change["after"],"receipt record digest mismatch")
    changed={x["path"] for x in p["changed_records"]}
    core.require(all(observed.get(path)==value for path,value in original.items() if path not in VIEW_PATHS and path not in changed),"unrelated historical bytes changed")
    if p["outcome"]=="verified":
        core.require(store.git("rev-list","--parents","-n","1",p["observed_head"]).decode().split()==[p["observed_head"],p["intent_head"]],
                     "verified result ancestry mismatch")
        if q["kind"]=="canonical_migration":
            core.require(inventory_heads(store)["refs"].get(q["preservation_ref"])==q["expected_head"],
                         "preserved canonical generation ref unavailable or changed")
    core.require(store.head()==expected_head,"verification head drift")
    return {"status":p["outcome"],"request_id":request_id,"receipt_id":p["id"],
            "historical_commit_tree_verified":True,"current_provider_reachability":"not_established"}


def workflow_authority_verifier(client, *, workflow_path, head_sha, head_branch, run_id,
                                run_attempt, event, actor, operations, approve):
    """Verify a real owner-triggered GitHub Actions delegation, separate from /user.

    Trusted host code must supply the exact owner-approved grant and expected
    workflow context. Run metadata is obtained from GitHub, not a claimed user
    login. This cannot confer the Owner role or turn write access into a grant.
    """
    core.require(isinstance(client,GitHubReadClient) and client._token is not None and callable(approve),
                 "authenticated workflow transport and independent grant required")
    core.require(type(run_id) is int and run_id>0 and type(run_attempt) is int and run_attempt>0 and
                 core.sha(head_sha) and type(workflow_path) is str and workflow_path.startswith(".github/workflows/") and
                 core._nonblank(actor) and type(operations) is set and bool(operations) and
                 all(op in core.AUTHORITY_OPERATIONS and core.AUTHORITY_OPERATIONS[op]!="Owner" for op in operations),
                 "invalid delegated workflow scope")
    core.branch_name(head_branch)
    core.require(event in ("push","workflow_dispatch","schedule"),"unsupported workflow event")
    def verify(request):
        try:
            repo=client.identity()
            run,_=client._get("/actions/runs/"+str(run_id))
            owner=repo["owner"]["id"]
            core.require(type(owner) is int and owner>0 and run["id"]==run_id and run["run_attempt"]==run_attempt
                         and run["repository"]["id"]==client.provider_id and run["head_repository"]["id"]==client.provider_id
                         and run["head_sha"]==head_sha and run["head_branch"]==head_branch and run["event"]==event
                         and run["path"].split("@",1)[0]==workflow_path and run["actor"]["id"]==owner
                         and run["triggering_actor"]["id"]==owner and run["status"]=="in_progress",
                         "actual owner-triggered workflow context mismatch")
            core.require(request["repository"]==client.repository and request["provider_id"]==client.provider_id
                         and request["actor"]==actor and request["operation"] in operations and
                         request["required_role"]==core.AUTHORITY_OPERATIONS[request["operation"]],
                         "delegated operation outside scope")
            grant=approve(core.deepcopy(request))
            reference=core.check_authority_attestation(grant,request)
            return {"request":core.deepcopy(request),"allowed":True,
                    "reference":reference+"; verified owner-triggered GitHub Actions run "+str(run_id)+"/"+str(run_attempt)}
        except Exception:
            return {"request":core.deepcopy(request),"allowed":False,"reference":"workflow context or grant unavailable"}
    return verify
