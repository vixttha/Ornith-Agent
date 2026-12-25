"""A.R.C.H candidate core: prepare repository-local records, never mutate Git refs.

The caller is responsible for verified repository identity, authenticated authority,
complete provider coverage and an atomic expected-head publication.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
import hashlib
import re
from uuid import uuid4
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
ID = re.compile(r"(br|obs|evt|repo|ws|mem|scope|report|op)_[0-9a-f]{32}")

def require(ok, message):
    if not ok:
        raise ValueError(message)

def sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None

def ident(value, prefix):
    return isinstance(value, str) and ID.fullmatch(value) is not None and value.startswith(prefix + "_")

def allocate(prefix, state):
    used = {v.get("id") for v in state.values() if isinstance(v, dict)}
    value = prefix + "_" + uuid4().hex
    require(value not in used, "identity collision")
    return value

def instant(value):
    require(isinstance(value, str), "timestamp required")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(t.tzinfo is not None, "timezone required")
    return t

def now():
    return datetime.now(timezone.utc).isoformat()

def branch_name(name):
    require(isinstance(name, str) and name and name != "@" and not name.startswith("-"), "invalid branch")
    require(not any(c in name for c in "~^:?*[\\") and not any(ord(c) < 33 or ord(c) == 127 for c in name), "invalid ref characters")
    require(".." not in name and "@{" not in name and not name.endswith(".") and all(p and not p.startswith(".") and not p.endswith(".lock") for p in name.split("/")), "invalid ref components")
    return name

def json_text(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, indent=2) + "\n"


# Bounded Draft 2020-12 keyword subset used by these shipped contracts only.
SCHEMA_NAMES = ("repository", "policy", "branch-record", "observation", "event",
                "workspace-membership", "work-scope", "report", "operation")
SCHEMA_PATHS = frozenset("schemas/v1/" + name + ".schema.json" for name in SCHEMA_NAMES)
SCHEMA_ROOT = Path(__file__).resolve().parents[1]

def strict_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result
    def bad_constant(value):
        raise ValueError("nonfinite JSON number")
    return json.loads(text, object_pairs_hook=pairs, parse_constant=bad_constant, parse_float=bad_constant)

def check_schema(value, rule, label="$"):
    supported = {"$schema", "title", "description", "type", "properties", "required",
                 "additionalProperties", "pattern", "enum", "const", "minLength",
                 "minimum", "items", "uniqueItems", "anyOf", "format", "not"}
    require(isinstance(rule, dict) and set(rule) <= supported, "unsupported schema keyword")
    def matches(candidate, subrule):
        try:
            check_schema(candidate, subrule, label)
            return True
        except ValueError:
            return False
    if "not" in rule:
        require(not matches(value, rule["not"]), label + ": prohibited")
    if "anyOf" in rule:
        require(any(matches(value, r) for r in rule["anyOf"]), label + ": no matching schema")
    if "const" in rule:
        require(type(value) is type(rule["const"]) and value == rule["const"], label + ": wrong constant")
    if "enum" in rule:
        require(any(type(value) is type(v) and value == v for v in rule["enum"]), label + ": invalid enum")
    types = {"object": dict, "array": list, "string": str, "integer": int,
             "boolean": bool, "null": type(None)}
    if "type" in rule:
        require(rule["type"] in types and type(value) is types[rule["type"]], label + ": invalid type")
    if isinstance(value, dict):
        props = rule.get("properties", {})
        require(set(rule.get("required", ())) <= set(value), label + ": missing field")
        for key, item in value.items():
            require(isinstance(key, str), label + ": nonstring key")
            if key in props:
                check_schema(item, props[key], label + "." + key)
            else:
                extra = rule.get("additionalProperties", True)
                require(extra is not False, label + ": unknown field")
                if isinstance(extra, dict):
                    check_schema(item, extra, label + "." + key)
    if isinstance(value, list):
        if "items" in rule:
            for item in value:
                check_schema(item, rule["items"], label)
        if rule.get("uniqueItems"):
            require(len({json_text(item) for item in value}) == len(value), label + ": duplicate item")
    if isinstance(value, str):
        require(len(value) >= rule.get("minLength", 0), label + ": empty string")
        if "pattern" in rule:
            require(re.fullmatch(rule["pattern"], value) is not None, label + ": pattern mismatch")
        if "format" in rule:
            require(rule["format"] == "date-time", "unsupported format")
            require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})", value) is not None, label + ": invalid date-time")
            instant(value)
    if type(value) is int and "minimum" in rule:
        require(value >= rule["minimum"], label + ": below minimum")

def schema_name(path):
    if path in ("manifest.json", "repository/repository.json"):
        return "repository"
    if path == "config/policy.json":
        return "policy"
    for prefix, name in (("branches/records/", "branch-record"), ("observations/runs/", "observation"),
                         ("history/events/", "event"), ("workspace/memberships/", "workspace-membership"),
                         ("workspace/scopes/", "work-scope"), ("reports/proposals/", "report"),
                         ("operations/requests/", "operation"), ("operations/receipts/", "operation")):
        if path.startswith(prefix) and path.endswith(".json"):
            return name
    raise ValueError("unsupported canonical path")

def schema_documents():
    return {path: (SCHEMA_ROOT / path).read_text(encoding="utf-8") for path in sorted(SCHEMA_PATHS)}

def validate_shapes(state):
    schemas = {name: strict_json((SCHEMA_ROOT / ("schemas/v1/" + name + ".schema.json")).read_text(encoding="utf-8"))
               for name in SCHEMA_NAMES}
    for path, value in state.items():
        require(isinstance(path, str), "invalid canonical path")
        name = schema_name(path)
        check_schema(value, schemas[name], path)

def initial_state(provider_id, repository, default_branch, source_revision, recorded_at):
    require(isinstance(provider_id, int) and not isinstance(provider_id, bool) and provider_id > 0, "positive provider repository ID required")
    require(isinstance(repository, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository), "owner/repository required")
    branch_name(default_branch)
    require(default_branch.casefold() != "a.r.c.h", "canonical branch conflicts with default")
    require(sha(source_revision), "source revision required")
    instant(recorded_at)
    rid = allocate("repo", {})
    wid = allocate("ws", {})
    manifest = {"schema_version": 1, "id": rid, "provider": "github", "provider_id": provider_id,
                "repository": repository, "default_branch": default_branch, "canonical_branch": "A.R.C.H",
                "source_revision": source_revision, "installed_at": recorded_at, "workspace_id": wid}
    state = {"manifest.json": manifest, "repository/repository.json": deepcopy(manifest),
             "config/policy.json": {"schema_version": 1, "observation_mode": "manual", "branch_deletion": False,
                                    "provider_writes": False, "automatic_membership": False}}
    return state

def entries(state, prefix):
    return sorted((p, v) for p, v in state.items() if p.startswith(prefix) and p.endswith(".json"))

def validate(state):
    require(isinstance(state, dict), "state must be a record mapping")
    validate_shapes(state)
    m = state.get("manifest.json", {})
    require(isinstance(m, dict) and m.get("schema_version") == 1 and ident(m.get("id"), "repo")
            and ident(m.get("workspace_id"), "ws") and m.get("provider") == "github"
            and isinstance(m.get("provider_id"), int) and not isinstance(m.get("provider_id"), bool)
            and m["provider_id"] > 0 and isinstance(m.get("repository"), str)
            and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", m["repository"])
            and m.get("canonical_branch") == "A.R.C.H" and sha(m.get("source_revision")), "invalid manifest")
    require(state.get("repository/repository.json") == m, "repository identity mismatch")
    require(branch_name(m.get("default_branch")).casefold() != "a.r.c.h", "canonical default conflict")
    instant(m.get("installed_at"))
    validate_observation_policy(state.get("config/policy.json"),m)
    known_prefixes = {"branches/records/": "br", "observations/runs/": "obs",
                      "history/events/": "evt", "workspace/memberships/": "mem", "workspace/scopes/": "scope", "reports/proposals/": "report", "operations/requests/": "op", "operations/receipts/": "op"}
    seen = set()
    live_names = set()
    for path, record in state.items():
        if path in ("manifest.json", "repository/repository.json", "config/policy.json"):
            continue
        prefix = next((p for p in known_prefixes if path.startswith(p)), None)
        require(prefix is not None and isinstance(record, dict), "unsupported canonical record: " + path)
        rid = record.get("id")
        require(ident(rid, known_prefixes[prefix]) and path == prefix + rid + ".json" and rid not in seen
                and record.get("schema_version") == 1 and record.get("repository_id") == m["id"], "invalid record identity")
        seen.add(rid)
        if prefix == "branches/records/":
            name = branch_name(record.get("name"))
            require(sha(record.get("tip")) and record.get("presence") in ("present", "absent"), "invalid branch observation")
            require(record.get("identity_state") in ("observed", "unresolved"), "invalid continuity")
            require(record.get("system_branch") is (name == "A.R.C.H"), "canonical branch identification mismatch")
            require(isinstance(record.get("previous_names"), list) and all(isinstance(n, str) for n in record["previous_names"]), "invalid previous names")
            require(isinstance(record.get("possible_predecessors"), list) and all(ident(i, "br") for i in record["possible_predecessors"]), "invalid candidates")
            require(ident(record.get("last_observation"), "obs"), "observation reference required")
            instant(record.get("first_seen")); instant(record.get("last_seen"))
            for field in ("purpose", "disposition", "historical_role", "activity", "completion", "integration", "restrictions"):
                require(isinstance(record.get(field), str) and bool(record[field]), "missing classification")
            if record["presence"] == "present":
                require(name not in live_names, "duplicate present branch")
                live_names.add(name)
        elif prefix == "observations/runs/":
            require(record.get("coverage") in ("complete", "partial", "failed", "unavailable") and isinstance(record.get("refs"), dict)
                    and isinstance(record.get("pages"), int) and not isinstance(record.get("pages"), bool)
                    and record["pages"] >= 0 and isinstance(record.get("limitations"), list)
                    and all(isinstance(x, str) for x in record["limitations"])
                    and record.get("source") in ("github:branches", "git:ls-remote", "git:bare", "github:rest") and sha(record.get("expected_head")), "invalid observation")
            require(record["coverage"] != "complete" or (record["pages"] > 0 and not record["limitations"]), "false complete coverage")
            require(record["coverage"] != "complete" or ("A.R.C.H" in record["refs"] and m["default_branch"] in record["refs"]), "complete inventory lacks canonical or default ref")
            require(record["coverage"] == "complete" or bool(record["limitations"]), "incomplete inventory lacks limitation")
            validate_observation_provenance(record)
            require(record["pages"] > 0 or not record["refs"], "refs without completed pages")
            require("A.R.C.H" not in record["refs"] or record["refs"]["A.R.C.H"] == record["expected_head"], "canonical head disagrees with observation")
            for name, tip in record["refs"].items():
                branch_name(name); require(sha(tip), "invalid observed tip")
            instant(record.get("recorded_at"))
        elif prefix == "history/events/":
            require(ident(record.get("branch_id"), "br") and ident(record.get("observation_id"), "obs")
                    and record.get("kind") in ("discovered", "tip_changed", "absent", "renamed", "classification", "retirement", "reinstatement", "correction", "context"), "invalid event")
            instant(record.get("recorded_at"))
        elif prefix in ("operations/requests/","operations/receipts/"):
            require(record.get("kind") in ("rename","metadata","canonical_migration") and record.get("record_type")==("request" if prefix=="operations/requests/" else "receipt"),"inactive or misplaced operation record")
            instant(record.get("recorded_at"))
        elif prefix == "workspace/memberships/":
            require(record.get("workspace_id") == m["workspace_id"] and ident(record.get("branch_id"), "br")
                    and record.get("state") in ("Participating", "Not Participating", "Unresolved")
                    and record.get("decision_status") == "accepted"
                    and isinstance(record.get("authorization"), str) and bool(record["authorization"].strip())
                    and isinstance(record.get("scope_ids"), list) and all(ident(i, "scope") for i in record["scope_ids"]), "invalid membership")
            instant(record.get("recorded_at"))
        elif prefix == "workspace/scopes/":
            require(ident(record.get("branch_id"), "br") and sha(record.get("base")) and sha(record.get("head"))
                    and record.get("release_condition") in ("Unreleased", "Released", "Mixed", "Unknown", "Not Applicable")
                    and isinstance(record.get("description"), str) and bool(record["description"].strip()), "invalid scope")
    records = {r["id"]: r for _, r in entries(state, "branches/records/")}
    obs = {r["id"]: r for _, r in entries(state, "observations/runs/")}
    scopes = {r["id"]: r for _, r in entries(state, "workspace/scopes/")}
    for r in records.values():
        require(r["last_observation"] in obs and all(i in records and i != r["id"] for i in r["possible_predecessors"]), "dangling branch evidence")
        evidence = obs[r["last_observation"]]
        if r["presence"] == "present":
            require(evidence["refs"].get(r["name"]) == r["tip"] and evidence["recorded_at"] == r["last_seen"], "branch facts contradict receipt")
        else:
            require(evidence["coverage"] == "complete" and r["name"] not in evidence["refs"], "absence lacks complete receipt")
    for _, r in entries(state, "history/events/"):
        require(r["branch_id"] in records and r["observation_id"] in obs, "dangling event")
    for r in scopes.values():
        require(r["branch_id"] in records, "dangling scope")
    validate_scope_observations(m,obs,scopes)
    for _, r in entries(state, "workspace/memberships/"):
        require(r["branch_id"] in records and all(i in scopes and scopes[i]["branch_id"] == r["branch_id"] for i in r["scope_ids"]), "dangling membership")
        if r["state"] == "Participating":
            require(bool(r["scope_ids"]), "participation requires work scope")
    validate_history(state, records, obs)
    validate_workspace_records(state, records, scopes)
    validate_lifecycle(state, records, obs)
    validate_reports(state, records)
    validate_operations(state, records, obs)
    validate_metadata_operations(state, records)
    validate_context_history(state, records, obs)
    return True


def validate_history(state, records, observations):
    """Replay observations and verified rename transitions, separately from classifications."""
    installed = instant(state["manifest.json"]["installed_at"])
    ordered = sorted(observations.values(), key=lambda o: instant(o["recorded_at"]))
    seen_times = set()
    by_obs = {}
    for _, event in entries(state, "history/events/"):
        if event["kind"] in ("discovered", "tip_changed", "absent", "renamed"):
            by_obs.setdefault(event["observation_id"], []).append(event)
    replay = {}
    for observation in ordered:
        when = instant(observation["recorded_at"])
        require(when >= installed and when not in seen_times, "invalid observation chronology")
        seen_times.add(when)
        pending = {}
        for event in by_obs.get(observation["id"], []):
            bid = event["branch_id"]
            require(bid not in pending and event["recorded_at"] == observation["recorded_at"], "ambiguous event receipt")
            pending[bid] = event
        prior = {bid: dict(r) for bid, r in replay.items()}
        live = {r["name"]: bid for bid, r in prior.items() if r["presence"] == "present"}
        refs = observation["refs"]
        stamp = observation["recorded_at"]
        renames = [(bid,e) for bid,e in pending.items() if e["kind"] == "renamed"]
        require(len(renames) <= 1, "multiple renames in one receipt unsupported")
        for bid,e in renames:
            before,after = e["before"],e["after"]
            old,new = before["name"],after["name"]
            require(observation["coverage"] == "complete" and live.get(old) == bid and new not in live
                    and old not in refs and refs.get(new) == before["tip"] == after["tip"]
                    and before == {k:replay[bid][k] for k in ("name","tip","presence")}
                    and after["presence"] == "present", "invalid rename replay")
            live.pop(old)
            live[new] = bid
            replay[bid]["name"] = new
            replay[bid]["previous_names"] = list(dict.fromkeys(replay[bid]["previous_names"] + [old]))
            del pending[bid]
        for name, tip in refs.items():
            bid = live.get(name)
            after = {"name": name, "tip": tip, "presence": "present"}
            if bid is None:
                matches = [(i, e) for i, e in pending.items() if e["kind"] == "discovered" and e["after"] == after]
                require(len(matches) == 1, "missing or duplicate discovery event")
                bid, event = matches[0]
                require(bid not in replay and event["before"] is None, "discovery reuses identity")
                del pending[bid]
                candidates = sorted(i for i, r in prior.items() if ((r["name"] == name or r["tip"] == tip) and r["name"] not in refs) or (r["name"] == name and r["presence"] == "absent") or name in r["previous_names"])
                replay[bid] = {**after, "first_seen": stamp, "last_seen": stamp, "last_observation": observation["id"],
                               "possible_predecessors": candidates, "previous_names": [], "identity_state": "unresolved" if candidates else "observed"}
            else:
                previous = replay[bid]
                before = {k: previous[k] for k in ("name", "tip", "presence")}
                if previous["tip"] != tip:
                    event = pending.pop(bid, None)
                    require(event is not None and event["kind"] == "tip_changed" and event["before"] == before and event["after"] == after, "invalid tip transition")
                previous.update(after, last_seen=stamp, last_observation=observation["id"])
        if observation["coverage"] == "complete":
            for name, bid in live.items():
                if name in refs:
                    continue
                previous = replay[bid]
                before = {k: previous[k] for k in ("name", "tip", "presence")}
                after = {**before, "presence": "absent"}
                event = pending.pop(bid, None)
                require(event is not None and event["kind"] == "absent" and event["before"] == before and event["after"] == after, "invalid absence transition")
                previous.update(after, last_observation=observation["id"])
        require(not pending, "unexpected observation events")
    require(set(replay) == set(records), "missing branch history or record")
    for bid, expected in replay.items():
        require(all(records[bid][k] == v for k, v in expected.items()), "canonical branch contradicts replay")

def collect_pages(fetch_page, max_pages=100):
    """Read-only adapter boundary. Callback returns (list of GitHub branch objects, has_next).
    Caller must verify repository ID and supply authenticated GET requests for that repository.
    Failures are partial; no host writes are exposed.
    """
    require(type(max_pages) is int and 0 < max_pages <= 10000, "invalid page limit")
    refs, pages, limitations = {}, 0, []
    for n in range(1, max_pages + 1):
        try:
            items, more = fetch_page(n)
            require(isinstance(items, list) and isinstance(more, bool), "malformed page")
            batch = {}
            for item in items:
                name = branch_name(item["name"])
                tip = item["commit"]["sha"]
                require(sha(tip) and name not in refs and name not in batch, "duplicate or malformed ref")
                batch[name] = tip
            require(not more or bool(batch), "empty nonterminal page")
            refs.update(batch); pages += 1
            if not more:
                return {"refs": refs, "pages": pages, "coverage": "complete", "limitations": []}
        except Exception:
            limitations.append("page unavailable or invalid: " + str(n))
            break
    if not limitations:
        limitations.append("page bound reached")
    return {"refs": refs, "pages": pages, "coverage": "partial", "limitations": limitations}

def observation_health(state, as_of, *, current_refs=None, current_default=None, window_offset_seconds=None):
    """Advisory health. Compare only an independently established complete current inventory."""
    validate(state)
    when = instant(as_of)
    manifest = state["manifest.json"]
    require(when >= instant(manifest["installed_at"]), "health predates installation")
    receipts = [o for _,o in entries(state,"observations/runs/")]
    last = max(receipts,key=lambda o:instant(o["recorded_at"]),default=None)
    success = max((o for o in receipts if o["coverage"]=="complete"),key=lambda o:instant(o["recorded_at"]),default=None)
    require(last is None or when >= instant(last["recorded_at"]), "health predates observation")
    policy=state["config/policy.json"]
    config=policy.get("configuration")
    timing=observation_due(state,as_of,interval_seconds=config["interval_seconds"],automatic_enabled=True,
                           window_offset_seconds=window_offset_seconds) if policy["observation_mode"]=="interval" else None
    drift={"status":"unverified","added":[],"missing":[],"changed":[]}
    if current_refs is not None:
        require(type(current_refs) is dict and all(branch_name(n)==n and sha(t) for n,t in current_refs.items()),
                "invalid current inventory")
        require(current_default is not None and current_default in current_refs and "A.R.C.H" in current_refs,
                "complete current inventory required")
        if success:
            old={n:t for n,t in success["refs"].items() if n!="A.R.C.H"}
            new={n:t for n,t in current_refs.items() if n!="A.R.C.H"}
            drift={"added":sorted(set(new)-set(old)),"missing":sorted(set(old)-set(new)),
                   "changed":sorted(n for n in set(old)&set(new) if old[n]!=new[n])}
            drift["status"]="drift" if any(drift.values()) else "matches_last_complete"
    default_status="unverified" if current_default is None else ("matches" if current_default==manifest["default_branch"] else "changed")
    return {"mode":policy["observation_mode"],"last_attempt":last["recorded_at"] if last else None,
            "last_success":success["recorded_at"] if success else None,"coverage":last["coverage"] if last else "unavailable",
            "seconds_since_success":(when-instant(success["recorded_at"])).total_seconds() if success else None,
            "timing":timing,"inventory_drift":drift,"default_branch_status":default_status,
            "pending_operations":len(pending_rename_requests(state))+len(pending_metadata_requests(state)),
            "live_schedule_verified":False,"advisory_only":True}


def validate_observation_provenance(record):
    p = record.get("provenance")
    if p is None:
        require(record["source"] == "github:branches" and record["coverage"] in ("complete", "partial"), "new observation requires provenance")
        return
    require(instant(p["started_at"]) <= instant(p["completed_at"]) <= instant(record["recorded_at"]), "invalid observation time range")
    require(_nonblank(p["reference"]), "observation source reference required")
    if record["coverage"] in ("failed", "unavailable"):
        require(not record["refs"] and record["pages"] == 0 and not p["activity"], "failed observation cannot claim visible refs")
    if record["coverage"] == "complete":
        require(p["permission_scope"] in ("public", "authorized_visible"), "complete observation lacks access scope")
    if p["permission_scope"] == "unavailable":
        require(record["coverage"] in ("failed", "unavailable"), "unavailable permission cannot establish inventory")
    metadata = p["metadata"]["activity"]
    require(metadata not in ("unavailable", "not_requested") or not p["activity"], "activity not accessible")
    require(metadata != "complete" or (record["coverage"] == "complete" and set(p["activity"]) == set(record["refs"])), "activity coverage incomplete")
    for name, fact in p["activity"].items():
        require(record["refs"].get(name) == fact["tip"], "activity revision mismatch")

def validate_scope_observations(manifest, observations, scopes):
    for obs in observations.values():
        p=obs.get("provenance")
        if not p:
            continue
        evidence=p.get("work_scopes",[])
        require((p["metadata"]["integration"]=="partial") == bool(evidence) and
                (p["metadata"]["release"]=="partial") == bool(evidence),"scope evidence coverage mismatch")
        if not evidence:
            continue
        require(obs["source"]=="github:rest" and obs["coverage"] in ("complete","partial"),"scope evidence source unavailable")
        require(len({x["scope_id"] for x in evidence})==len(evidence),"duplicate observed scope")
        for item in evidence:
            scope=scopes.get(item["scope_id"])
            require(scope is not None and item["base"]==scope["base"] and item["head"]==scope["head"]
                    and item["provider_id"]==manifest["provider_id"] and item["repository"]==manifest["repository"]
                    and item["source_head"]==obs["expected_head"],"scope observation identity mismatch")
            when=instant(item["recorded_at"])
            require(instant(p["started_at"])<=when<=instant(p["completed_at"]),"scope evidence time mismatch")
            require(len({x["name"] for x in item["integration"]})==len(item["integration"]) and
                    len({x["id"] for x in item["releases"]})==len(item["releases"]),"duplicate provider evidence")
            for cmp in item["integration"]:
                branch_name(cmp["name"])
                require(cmp["base"]==scope["head"] and cmp["reference"]=="github:compare/"+cmp["base"]+"..."+cmp["head"],
                        "integration comparison mismatch")
                require(obs["refs"].get(cmp["name"])==cmp["head"],"integration ref not in observed inventory")
            for release in item["releases"]:
                require(instant(release["published_at"])<=when and release["reference"]=="github:releases/"+str(release["id"]),
                        "release evidence mismatch")

def observation_provenance(*, source, refs, pages, coverage, limitations, started_at,
                           completed_at, permission_scope, reference, activity=None,
                           activity_coverage="not_requested"):
    """Build normalized receipt input; caller verifies provider and access."""
    return {"source": source, "refs": deepcopy(refs), "pages": pages, "coverage": coverage,
            "limitations": deepcopy(limitations), "provenance": {
            "scope": "visible_repository_heads", "started_at": started_at, "completed_at": completed_at,
            "permission_scope": permission_scope, "reference": reference,
            "metadata": {"activity": activity_coverage, "integration": "not_requested", "release": "not_requested"},
            "activity": deepcopy(activity or {})}}

def validate_observation_policy(policy,manifest):
    require(type(policy) is dict and policy.get("schema_version")==1 and
            policy.get("branch_deletion") is False and policy.get("provider_writes") is False and
            policy.get("automatic_membership") is False,"unsupported policy")
    config=policy.get("configuration")
    if config is None:
        require(policy["observation_mode"]=="manual","automatic mode requires authorized configuration")
        return
    require(all(_nonblank(config[k]) for k in ("actor","authorization","authority_reference")) and
            instant(config["configured_at"])>=instant(manifest["installed_at"]), "invalid observation configuration")
    require((policy["observation_mode"]=="manual" and config["interval_seconds"] is None) or
            (policy["observation_mode"]=="interval" and type(config["interval_seconds"]) is int and config["interval_seconds"]>=60),
            "invalid configured observation interval")

def prepare_observation_policy(state, *, provider_id, repository, expected_head, mode,
                               interval_seconds, expected_policy_digest, actor, authorization,
                               recorded_at, verifier):
    """Configure an opt-in interval, not a GitHub schedule or provider grant."""
    require(not pending_rename_requests(state) and not pending_metadata_requests(state), "prior operation requires reconciliation")
    validate(state)
    m=state["manifest.json"]
    require(type(provider_id) is int and provider_id==m["provider_id"] and repository==m["repository"],"repository identity mismatch")
    require(mode in ("manual","interval") and ((mode=="manual" and interval_seconds is None) or
            (mode=="interval" and type(interval_seconds) is int and interval_seconds>=60)),"invalid interval mode")
    old=state["config/policy.json"]
    require(library_digest(old)==expected_policy_digest,"stale policy")
    sysrows=[r for _,r in entries(state,"branches/records/") if r["system_branch"] and r["presence"]=="present"]
    require(len(sysrows)==1,"canonical identity not observed")
    row=sysrows[0]
    _report_target(state,provider_id,repository,expected_head,row["id"],row["tip"],recorded_at)
    prior=old.get("configuration")
    require(prior is None or instant(recorded_at)>instant(prior["configured_at"]),"policy time must advance")
    payload={"mode":mode,"interval_seconds":interval_seconds,"previous_policy_digest":expected_policy_digest}
    reference=require_authority(verifier,operation="configure_observation",manifest=m,actor=actor,authorization=authorization,
              expected_head=expected_head,branch_id=row["id"],expected_tip=row["tip"],recorded_at=recorded_at,payload=payload)
    result=deepcopy(state)
    result["config/policy.json"]={**old,"observation_mode":mode,"configuration":{
        "interval_seconds":interval_seconds,"configured_at":recorded_at,"actor":actor,
        "authorization":authorization,"authority_reference":reference,"expected_head":expected_head,
        "previous_policy_digest":expected_policy_digest}}
    validate(result)
    return result

def observation_due(state, as_of, *, interval_seconds, automatic_enabled=False, window_offset_seconds=None):
    """Evaluate a caller-configured trigger; does not schedule or authorize writes."""
    validate(state)
    require(type(automatic_enabled) is bool and type(interval_seconds) is int and interval_seconds >= 60,
            "invalid observation schedule")
    when = instant(as_of)
    receipts = [o for _,o in entries(state, "observations/runs/")]
    last = max(receipts, key=lambda o: instant(o["recorded_at"]), default=None)
    complete = max((o for o in receipts if o["coverage"] == "complete"), key=lambda o: instant(o["recorded_at"]), default=None)
    require(when >= instant(state["manifest.json"]["installed_at"]) and
            (last is None or when >= instant(last["recorded_at"])), "schedule evaluation predates state")
    require(window_offset_seconds is None or (type(window_offset_seconds) is int and
            0 <= window_offset_seconds < interval_seconds), "invalid scheduling window offset")
    missed = None
    if window_offset_seconds is None:
        due = automatic_enabled and (last is None or (when - instant(last["recorded_at"])).total_seconds() >= interval_seconds)
    else:
        def window(at):
            return (int(at.timestamp()) - window_offset_seconds) // interval_seconds
        last_start = instant(last.get("provenance", {}).get("started_at", last["recorded_at"])) if last else None
        gap = window(when) - window(last_start) if last_start is not None else None
        due = automatic_enabled and (gap is None or gap > 0)
        missed = max(0, gap - 1) if gap is not None else None
    return {"due": due, "missed_windows_since_attempt": missed,
            "timing_mode": "elapsed" if window_offset_seconds is None else "utc_window", "automatic_enabled": automatic_enabled, "manual_refresh_available": True,
            "last_attempt": last["recorded_at"] if last else None,
            "last_success": complete["recorded_at"] if complete else None,
            "last_coverage": last["coverage"] if last else "unavailable",
            "write_authorized": False}

def prepare_observation(state, snapshot, provider_id, expected_head, recorded_at, *, _rename_receipt=None):
    """Return a complete candidate mapping; input and host are unchanged."""
    validate(state)
    pending = pending_rename_requests(state)
    require(not pending_metadata_requests(state), "pending metadata operation requires reconciliation before observation publication")
    require(not pending or (_rename_receipt is not None and len(pending)==1 and _rename_receipt.get("request_id")==pending[0]["id"]),
            "pending native rename requires result reconciliation before observation publication")
    require(sha(expected_head), "expected canonical head required")
    require(type(provider_id) is int and provider_id == state["manifest.json"]["provider_id"], "wrong repository")
    require(instant(recorded_at) >= instant(state["manifest.json"]["installed_at"]), "observation predates installation")
    for _, previous in entries(state, "observations/runs/"):
        require(instant(recorded_at) > instant(previous["recorded_at"]), "observation must advance time")
    when=instant(recorded_at)
    require(all(when>=instant(e["recorded_at"]) for prefix in ("history/events/","workspace/memberships/","operations/requests/","operations/receipts/") for _,e in entries(state,prefix)),"observation predates recorded history")
    require(all(when>=instant(report_time(e)) for _,e in entries(state,"reports/proposals/")),"observation predates report history")
    config=state["config/policy.json"].get("configuration")
    require(config is None or when>=instant(config["configured_at"]),"observation predates configuration")
    require(type(snapshot) is dict and set(snapshot) in ({"refs", "pages", "coverage", "limitations"}, {"refs", "pages", "coverage", "limitations", "source", "provenance"}), "malformed observation snapshot")
    result = deepcopy(state)
    rid = result["manifest.json"]["id"]
    oid = allocate("obs", result)
    obs = {"schema_version": 1, "id": oid, "repository_id": rid, "source": "github:branches",
           "recorded_at": recorded_at, "expected_head": expected_head,
           **{key: deepcopy(snapshot[key]) for key in ("refs", "pages", "coverage", "limitations")},
           **{key: deepcopy(snapshot[key]) for key in ("source", "provenance") if key in snapshot}}
    check_schema(obs, strict_json((SCHEMA_ROOT / "schemas/v1/observation.schema.json").read_text(encoding="utf-8")))
    result["observations/runs/" + oid + ".json"] = obs
    prior = entries(result, "branches/records/")
    by_name = {r["name"]: (p, r) for p, r in prior if r["presence"] == "present"}
    def event(kind, record, before, **extra):
        eid = allocate("evt", result)
        result["history/events/" + eid + ".json"] = {"schema_version": 1, "id": eid, "repository_id": rid,
            "branch_id": record["id"], "observation_id": oid, "kind": kind, "recorded_at": recorded_at,
            "before": before, "after": {"name": record["name"], "tip": record["tip"], "presence": record["presence"]}, **extra}
    if _rename_receipt is not None:
        receipt = deepcopy(_rename_receipt)
        require(receipt["outcome"] == "verified", "rename is not verified")
        receipt["result_observation_id"] = oid
        result["operations/receipts/" + receipt["id"] + ".json"] = receipt
        old, new = receipt["old_ref"], receipt["new_ref"]
        require(old in by_name and new not in by_name and old not in obs["refs"]
                and obs["refs"].get(new) == receipt["old_tip"], "rename readback mismatch")
        path, record = by_name.pop(old)
        require(record["id"] == receipt["branch_id"] and record["tip"] == receipt["old_tip"], "rename lineage mismatch")
        before = {"name":old,"tip":record["tip"],"presence":"present"}
        record["name"] = new
        record["previous_names"] = list(dict.fromkeys(record["previous_names"] + [old]))
        by_name[new] = (path,record)
        event("renamed",record,before,operation_receipt_id=receipt["id"])
    for name, tip in sorted(obs["refs"].items()):
        branch_name(name); require(sha(tip), "invalid observed tip")
        if name in by_name:
            path, record = by_name[name]
            before = {"name": name, "tip": record["tip"], "presence": record["presence"]}
            record["tip"], record["last_seen"], record["last_observation"] = tip, recorded_at, oid
            if before["tip"] != tip:
                event("tip_changed", record, before)
        else:
            bid = allocate("br", result)
            candidates = [r["id"] for _, r in prior if (r["name"] == name or r["tip"] == tip) and r["name"] not in obs["refs"]]
            # Reused names are never silently reattached, even if the tip is unchanged.
            candidates += [r["id"] for _, r in prior if (r["name"] == name and r["presence"] == "absent") or name in r["previous_names"]]
            record = {"schema_version": 1, "id": bid, "repository_id": rid, "name": name, "tip": tip,
                      "presence": "present", "system_branch": name == "A.R.C.H", "identity_state": "unresolved" if candidates else "observed",
                      "possible_predecessors": sorted(set(candidates)), "previous_names": [],
                      "first_seen": recorded_at, "last_seen": recorded_at, "last_observation": oid,
                      **{f: "Unknown" for f in ("purpose", "disposition", "historical_role", "activity",
                                                  "completion", "integration", "restrictions")}}
            result["branches/records/" + bid + ".json"] = record
            event("discovered", record, None)
    if obs["coverage"] == "complete":
        for name, (_, record) in by_name.items():
            if name not in obs["refs"]:
                before = {"name": name, "tip": record["tip"], "presence": "present"}
                record["presence"], record["last_observation"] = "absent", oid
                event("absent", record, before)
    validate(result)
    return result

def markdown_literal(s):
    # Encode untrusted text as HTML entities, not markup or a link.
    return "".join(c if c.isalnum() or c == " " else "&#" + str(ord(c)) + ";" for c in str(s))


# Repository Branch Library: derived, read-only projections over validated records.
LIBRARY_DIMENSIONS = ("purpose", "disposition", "historical_role", "activity",
                      "completion", "integration", "restrictions", "identity_state",
                      "presence", "current_presence", "freshness", "system_branch",
                      "default_branch", "attention")

def library_digest(state):
    return hashlib.sha256(json_text(state).encode("utf-8")).hexdigest()

def _library_projection(state, source_head, generated_at, stale_after_seconds):
    require(sha(source_head), "source head required")
    at = instant(generated_at)
    require(type(stale_after_seconds) is int and stale_after_seconds > 0, "positive freshness threshold required")
    manifest = state["manifest.json"]
    observations = {r["id"]: r for _, r in entries(state, "observations/runs/")}
    latest = max(observations.values(), key=lambda r: instant(r["recorded_at"]), default=None)
    successful = max((o for o in observations.values() if o["coverage"] == "complete"), key=lambda r: instant(r["recorded_at"]), default=None)
    require(latest is None or at >= instant(latest["recorded_at"]), "view predates observation")
    require(at >= instant(manifest["installed_at"]), "view predates installation")
    config=state["config/policy.json"].get("configuration")
    require(config is None or at>=instant(config["configured_at"]), "view predates observation configuration")
    require(all(at >= instant(report_time(e)) for _, e in entries(state, "reports/proposals/")), "view predates report history")
    require(all(at >= instant(e["recorded_at"]) for _, e in entries(state, "history/events/")), "view predates recorded history")
    require(all(at >= instant(d["recorded_at"]) for _, d in entries(state, "workspace/memberships/")), "view predates workspace history")
    require(all("recorded_at" not in s or at >= instant(s["recorded_at"]) for _,s in entries(state,"workspace/scopes/")), "view predates recorded scope history")
    require(all(at >= instant(d["recorded_at"]) for prefix in ("operations/requests/", "operations/receipts/") for _,d in entries(state,prefix)), "view predates operation history")
    by_branch = {}
    for path, event in entries(state, "history/events/"):
        by_branch.setdefault(event["branch_id"], []).append((path, event))
    rows = []
    reports = report_projection(state, generated_at)
    pending = {q["branch_id"]:q for q in pending_rename_requests(state)}
    pending_metadata = {q["branch_id"]:q for q in pending_metadata_requests(state)}
    newest_observations = sorted(observations.values(), key=lambda x: instant(x["recorded_at"]), reverse=True)
    for path, record in entries(state, "branches/records/"):
        row = deepcopy(record)
        receipt = observations[record["last_observation"]]
        observed_at = instant(receipt["recorded_at"])
        history = sorted(by_branch.get(record["id"], []),
                         key=lambda p: (instant(p[1]["recorded_at"]), p[1]["id"]))
        # A partial scan never confirms an omitted ref is still present or absent.
        current = record["presence"] if latest and receipt["id"] == latest["id"] else "unresolved"
        # A complete later inventory confirms an already absent lineage remains
        # absent unless its name has been reused; do not conflate that new lineage.
        if latest and latest["coverage"] == "complete" and record["presence"] == "absent":
            current = "absent"
        fresh = "stale" if (at - observed_at).total_seconds() >= stale_after_seconds else "fresh"
        attention = []
        if record["id"] in pending:
            current = "unresolved"
            attention.append("native_rename_reconciliation_required")
        if record["id"] in pending_metadata:
            attention.append("metadata_operation_reconciliation_required")
        if fresh == "stale":
            attention.append("stale_observation")
        if current == "unresolved":
            attention.append("presence_unresolved")
        if record["identity_state"] == "unresolved":
            attention.append("identity_unresolved")
        if record["activity"] == "Blocked":
            attention.append("recorded_blocked")
        if record["completion"] == "Incomplete":
            attention.append("recorded_incomplete")
        activity = None
        facts = [e for _,e in history if e["kind"] in ("discovered","tip_changed","absent","renamed")]
        for o in newest_observations:
            if instant(o["recorded_at"]) < instant(record["first_seen"]):
                break
            lineage = max((e for e in facts if instant(e["recorded_at"]) <= instant(o["recorded_at"])), key=lambda e:instant(e["recorded_at"]), default=None)
            if lineage is None or lineage["after"]["presence"] != "present":
                continue
            fact = o.get("provenance", {}).get("activity", {}).get(lineage["after"]["name"])
            if fact and fact["tip"] == record["tip"]:
                age = (at - instant(fact["committed_at"])).total_seconds()
                activity = {**fact, "observation_id": o["id"], "source": o["source"], "age_seconds": int(age) if age >= 0 else None, "status": "commit_timestamp_claim" if age >= 0 else "future_timestamp_unresolved"}
                if age >= 30 * 86400:
                    attention.append("old_commit_timestamp")
                break
        context = record.get("context")
        if record["possible_predecessors"]:
            attention.append("possible_predecessor_or_duplicate")
        if record["historical_role"]=="Superseded Work" or (context and any(r["kind"]=="superseded_by" for r in context["data"]["relationships"])):
            attention.append("recorded_supersession")
        last_change = max((e["recorded_at"] for e in facts if e["kind"] in ("discovered","tip_changed")), key=instant, default=None)
        if last_change and current=="present" and latest and latest["coverage"]=="complete" and (observed_at-instant(last_change)).total_seconds()>=30*86400:
            attention.append("possible_inactivity_from_observed_tips")
        claims = reports.get(record["id"], [])
        if any(c["effective_status"] == "unresolved" for c in claims):
            attention.append("report_reconciliation_required")
        if any(c["effective_status"] == "pending" and c["proposal"]["proposed_field"] == "blocker" for c in claims):
            attention.append("reported_blocker")
        row.update({
            "reports": claims,
            **({"pending_operation_path":"operations/requests/"+pending[record["id"]]["id"]+".json"} if record["id"] in pending else {}),
            **({"pending_metadata_operation_path":"operations/requests/"+pending_metadata[record["id"]]["id"]+".json"} if record["id"] in pending_metadata else {}),
            "observed_activity": activity,
            "last_observed_tip_change_at": last_change,
            "record_path": path,
            "current_presence": current,
            "freshness": fresh,
            "default_branch": record["name"] == manifest["default_branch"] and current == "present",
            "bound_default_name": record["name"] == manifest["default_branch"],
            "attention": attention,
            "observation_path": "observations/runs/" + receipt["id"] + ".json",
            "observation_source": receipt["source"],
            "observation_recorded_at": receipt["recorded_at"],
            "observation_coverage": receipt["coverage"],
            "observation_limitations": deepcopy(receipt["limitations"]),
            "history": [{"path": p, "id": e["id"], "kind": e["kind"], "recorded_at": e["recorded_at"],
                         "before": deepcopy(e["before"]), "after": deepcopy(e["after"]),
                         "occurred_at": e.get("occurred_at"),
                         "chronology": "occurrence_unavailable" if e.get("occurred_at") is None else "occurrence_recorded_separately",
                         "source": observations[e["observation_id"]]["source"],
                         "observation_path": "observations/runs/" + e["observation_id"] + ".json",
                         **({"decision": deepcopy(e)} if e["kind"] in LIFECYCLE_KINDS else {}),
                         **({"context_decision":deepcopy(e)} if e["kind"]=="context" else {}),
                         **({"operation_receipt_path":"operations/receipts/"+e["operation_receipt_id"]+".json"} if e["kind"]=="renamed" else {})}
                        for p, e in history],
            "source_reference": {"repository": manifest["repository"], "commit": record["tip"],
                                 "reachability": "unverified"},
            "classification_provenance": "decision_recorded_not_authenticated" if any(e["kind"] in LIFECYCLE_KINDS for _, e in history) else "recorded_not_authenticated",
            "relationship_status": "recorded_claims" if context and context["data"]["relationships"] else "not_evaluated",
            "context_status": "recorded_current_revision" if context and context["revision"]==record["tip"] else "recorded_prior_revision" if context else "not_recorded"
        })
        rows.append(row)
    rows.sort(key=lambda row: (row["name"].casefold(), row["name"], row["id"]))
    coverage = latest["coverage"] if latest else "unavailable"
    freshness = ("unavailable" if latest is None else
                 "stale" if (at - instant(latest["recorded_at"])).total_seconds() >= stale_after_seconds else "fresh")
    return {"view_version": 1, "repository": manifest["repository"], "repository_id": manifest["id"],
            "installed_source_revision": manifest["source_revision"],
            "investigation": _investigation_navigation(state),
            "source_head": source_head, "generated_at": generated_at, "canonical_digest": library_digest(state),
            "coverage": coverage, "freshness": freshness, "stale_after_seconds": stale_after_seconds,
            "observation_id": latest["id"] if latest else None,
            "last_observed_at": latest["recorded_at"] if latest else None,
            "observation_source": latest["source"] if latest else None,
            "observation_provenance": deepcopy(latest.get("provenance")) if latest else None,
            "observation_configuration": {"mode":state["config/policy.json"]["observation_mode"],"interval_seconds":config["interval_seconds"] if config else None,"host_schedule_activation":"unverified"},
            "operational_status": {"live_inventory":"unverified","live_schedule":"unverified",
                "pending_operations":len(pending)+len(pending_metadata),
                "latest_attempt_complete":coverage=="complete"},
            "last_successful_observation_id": successful["id"] if successful else None,
            "last_successful_observation_at": successful["recorded_at"] if successful else None,
            "observation_path": "observations/runs/" + latest["id"] + ".json" if latest else None,
            "limitations": deepcopy(latest["limitations"]) if latest else ["no observation recorded"],
            "counts": {"total": len(rows),
                       **{key: sum(r["current_presence"] == key for r in rows)
                          for key in ("present", "absent", "unresolved")}},
            "branches": rows}

def _investigation_navigation(state):
    """Derived paths only; no decision, authority or provider readback."""
    requests = list(entries(state, "operations/requests/"))
    receipts = {}
    for path, row in entries(state, "operations/receipts/"):
        receipts.setdefault(row["request_id"], []).append((path, row))
    pending = []
    for path, row in requests:
        chain = sorted(receipts.get(row["id"], []), key=lambda p: (instant(p[1]["recorded_at"]), p[0]))
        outcome = chain[-1][1]["outcome"] if chain else "pending"
        if outcome in ("pending", "unresolved"):
            pending.append({"request_path": path, "outcome": outcome,
                            "receipt_paths": [p for p, _ in chain]})
    return {"request_count": len(requests), "receipt_count": sum(map(len, receipts.values())),
            "pending": sorted(pending, key=lambda r: r["request_path"]),
            "history_count": len(list(entries(state, "history/events/"))),
            "latest_event_path": max(entries(state, "history/events/"), key=lambda p: (instant(p[1]["recorded_at"]), p[0]), default=(None, None))[0],
            "latest_request_path": max(requests, key=lambda p: (instant(p[1]["recorded_at"]), p[0]), default=(None, None))[0],
            "latest_receipt_path": max((pair for chain in receipts.values() for pair in chain), key=lambda p: (instant(p[1]["recorded_at"]), p[0]), default=(None, None))[0]}


def repository_library(state, source_head, generated_at, stale_after_seconds=604800):
    """Read-only inventory at explicit evaluation time; seven-day default is advisory."""
    validate(state)
    return _library_projection(state, source_head, generated_at, stale_after_seconds)

def search_library(state, source_head, generated_at, *, query="", filters=None,
                   offset=0, limit=100, stale_after_seconds=604800, explain=False, compact=False):
    """Search canonical records; optional explanations and compact navigation, same AND matching."""
    index = repository_library(state, source_head, generated_at, stale_after_seconds)
    scope_rows = _scope_rows(_workspace_projection(state, index)) if any(p.startswith("workspace/scopes/") for p in state) else None
    return _search_projection(index,query=query,filters=filters,offset=offset,limit=limit,scope_rows=scope_rows,explain=explain,compact=compact)


def _scope_rows(view):
    return {row["branch_id"]: row["scopes"] + row["historical_scopes"]
            for group in ("participating", "not_participating", "unresolved") for row in view[group]}


def _scope_search_values(scope):
    values = [scope["id"], scope["base"], scope["head"], scope["description"],
              scope["release_condition"], scope["scope_status"], scope.get("integration", ""),
              scope.get("work_condition", ""), scope.get("next_context") or ""]
    values.extend(scope.get("blockers", []))
    for relation in scope.get("relationships", []):
        values.extend((relation["branch_id"], relation["kind"]))
    return values


def _search_projection(index, *, query="", filters=None, offset=0, limit=100, scope_rows=None,
                       explain=False, compact=False):
    """Private helper for a projection generated during this same pinned read."""
    require(isinstance(query, str), "query must be text")
    require(type(explain) is bool and type(compact) is bool, "invalid search presentation options")
    require(type(offset) is int and offset >= 0 and type(limit) is int and 1 <= limit <= 1000,
            "invalid result window")
    filters = {} if filters is None else filters
    require(type(filters) is dict and set(filters) <= set(LIBRARY_DIMENSIONS), "unsupported filter")
    for key, value in filters.items():
        require(type(value) is (bool if key in ("system_branch", "default_branch") else str), "invalid filter value")
    terms = query.casefold().split()
    matches = []
    for row in index["branches"]:
        if any((value not in row[key] if key == "attention" else row[key] != value) for key, value in filters.items()):
            continue
        # Group the same recorded values used by the legacy literal AND search.
        # Explanations identify record locations, not new authority or source scans.
        groups = []
        def add(field, status, path, values):
            groups.append((field, status, path, list(values)))
        for key in ("id", "name", "tip", "purpose", "disposition", "historical_role",
                    "activity", "completion", "integration", "restrictions", "identity_state",
                    "presence", "current_presence", "freshness"):
            add(key, "recorded_projection", row["record_path"], [row[key]])
        for key in ("previous_names", "possible_predecessors", "attention"):
            add(key, "historical_or_advisory", row["record_path"], row[key])
        for event in row["history"]:
            values = [event["id"], event["kind"], event["recorded_at"]]
            for transition in (event["before"], event["after"]):
                if transition:
                    values.extend(transition.values())
            if "decision" in event:
                decision = event["decision"]
                values.extend([decision["reason"], decision["lessons"] or "", decision["tree"]])
                values.extend(decision["before_classification"].values())
                values.extend(decision["after_classification"].values())
            add("history", "historical_event", event["path"], values)
        if row.get("context"):
            context = row["context"]["data"]
            path = "history/events/" + row["context"]["event_id"] + ".json"
            for key in ("description", "what_happened", "remaining", "next_context"):
                add("context." + key, row["context_status"], path, [context[key] or ""])
            for rel in context["relationships"]:
                add("context.relationship", row["context_status"], path, (rel["kind"], rel["branch_id"]))
        for event in row["history"]:
            if "context_decision" in event:
                add("context_history", "historical_event", event["path"],
                    [event["context_decision"]["after_context"][k] or "" for k in ("description","what_happened","remaining","next_context")])
        for claim in row["reports"]:
            add("report", "recorded_claim", claim["proposal_path"],
                [claim["proposal"][k] for k in ("id", "proposed_field", "proposed_value", "reason")])
        recorded_scopes = (scope_rows or {}).get(row["id"], [])
        scope_matches = [s for s in recorded_scopes if all(term in "\n".join(_scope_search_values(s)).casefold() for term in terms)]
        for scope in recorded_scopes:
            add("scope", scope["scope_status"], scope["path"], _scope_search_values(scope))
        haystack = "\n".join(value for _, _, _, values in groups for value in values).casefold()
        if not all(term in haystack for term in terms):
            continue
        result = row
        if compact:
            result = {k: deepcopy(row[k]) for k in ("id","name","tip","record_path","observation_path",
                      "purpose","disposition","historical_role","activity","completion","integration",
                      "restrictions","current_presence","freshness","identity_state","context_status")}
            result["description"] = row["context"]["data"]["description"] if row.get("context") else None
            result["context_path"] = "history/events/" + row["context"]["event_id"] + ".json" if row.get("context") else None
            result["history_count"] = len(row["history"])
            result["scope_match_paths"] = [s["path"] for s in scope_matches]
        elif scope_matches:
            result = {**row, "scope_matches": deepcopy(scope_matches), "scope_matches_advisory_only": True}
        if explain:
            hits = []
            for field,status,path,values in groups:
                normalized = "\n".join(values).casefold()
                matched = list(dict.fromkeys(t for t in terms if t in normalized))
                if matched:
                    hits.append({"field":field,"status":status,"path":path,"terms":matched})
            # Bound returned detail; retain exact matched-term coverage in the summary.
            result = {**result, "match_explanation":{"terms":list(dict.fromkeys(terms)),
                "filters":deepcopy(filters),"evidence":hits[:20],"evidence_count":len(hits),
                "truncated":len(hits)>20,"advisory_only":True}}
        matches.append(result)
    return {**{k: v for k, v in index.items() if k != "branches"},
            "match_count": len(matches), "offset": offset, "limit": limit,
            "next_offset": offset + limit if offset + limit < len(matches) else None,
            "branches": matches[offset:offset + limit]}

def inspect_library_record(state, source_head, generated_at, branch_id, stale_after_seconds=604800):
    require(ident(branch_id, "br"), "stable branch ID required")
    index = repository_library(state, source_head, generated_at, stale_after_seconds)
    for row in index["branches"]:
        if row["id"] == branch_id:
            return row
    raise ValueError("branch identity not found")

def verify_library_view(state, source_head, generated_at, stored, stale_after_seconds=604800):
    """Compare full derived content; never trust digest or metadata alone."""
    expected = repository_library(state, source_head, generated_at, stale_after_seconds)
    try:
        return type(stored) is dict and json_text(stored) == json_text(expected)
    except (TypeError, ValueError):
        return False


def check_library_views(state, source_head, as_of, stored_index, stored_markdown,
                        stale_after_seconds=604800):
    """Verify both projections and separately assess observation age at as_of.

    source_head identifies the independently pinned generation input, not the
    containing output commit. The caller verifies that relationship separately.
    """
    current = repository_library(state, source_head, as_of, stale_after_seconds)
    result = {"integrity": "invalid", "coverage": current["coverage"],
              "freshness": current["freshness"], "regeneration_required": True}
    if stored_index is None or stored_markdown is None:
        result["integrity"] = "missing"
        return result
    if type(stored_index) is not dict or type(stored_markdown) is not str:
        return result
    try:
        stored_time = stored_index.get("generated_at")
        if instant(stored_time) > instant(as_of):
            return result
        if stored_index.get("source_head") != source_head or stored_index.get("canonical_digest") != current["canonical_digest"]:
            result["integrity"] = "outdated"
            return result
        expected = repository_library(state, source_head, stored_time, stale_after_seconds)
        if json_text(stored_index) != json_text(expected) or stored_markdown != render_repository_library(expected):
            return result
    except (TypeError, ValueError, OverflowError):
        return result
    result["integrity"] = "valid"
    # Refresh only if the time-sensitive labels have changed, not just because
    # the evaluation timestamp differs. Regeneration never refreshes evidence.
    by_id = {row["id"]: row for row in expected["branches"]}
    result["regeneration_required"] = (expected["freshness"] != current["freshness"] or
        any(row["freshness"] != by_id[row["id"]]["freshness"] or row["reports"] != by_id[row["id"]]["reports"] or row["attention"] != by_id[row["id"]]["attention"] for row in current["branches"]))
    return result

def _reader_navigation(view):
    """Safe relative links to existing validated paths; no runtime dependency."""
    lines = ["", "## Start here", "",
             "- [Installed package and repository identity](../manifest.json) · [Observation policy](../config/policy.json)",
             "- In a full installation, the README and tools/README.md explain evidence and optional helpers.",
             "- Read, report, accept decisions and execute are separate authority boundaries. Reading grants no write authority.",
             "- Pin the actual A.R.C.H branch head through the host. The projection input below is not the containing output commit; observation freshness is evaluated at generation time, not live.",
             ""]
    nav = view.get("investigation", {})
    if nav.get("latest_event_path"):
        lines.append("- [Latest recorded event](../" + nav["latest_event_path"] + ") — use the branch record and machine-readable index to select other events.")
    if nav.get("latest_request_path"):
        lines.append("- [Latest operation request](../" + nav["latest_request_path"] + ") — " + str(nav["request_count"]) + " recorded requests; use operations/requests/ or operation_history for others.")
    if nav.get("latest_receipt_path"):
        lines.append("- Operation receipts: " + str(nav["receipt_count"]) + " · [Latest recorded receipt](../" + nav["latest_receipt_path"] + "); historical outcomes are not current host proof.")
    for row in nav.get("pending", []):
        lines.append("- [Request requiring reconciliation](../" + row["request_path"] + ") — " + row["outcome"] +
                     "; inspect actual readback; never redispatch automatically." +
                     "".join(" · [Receipt](../" + p + ")" for p in row["receipt_paths"]))
    return lines + [""]


def render_repository_library(index):
    lines = ["# Repository Branch Library", "",
             "Derived navigation only. Canonical records remain authoritative.", "",
             "Repository: " + markdown_literal(index["repository"]),
             "", "Projection input head: " + index["source_head"],
             "", "Installed source revision: " + index.get("installed_source_revision", "see manifest"),
             "", "Generated: " + markdown_literal(index["generated_at"]),
             "", "Coverage: " + index["coverage"] + " | Freshness: " + index["freshness"],
             "", "Observation source: " + markdown_literal(index["observation_source"] or "unavailable"),
             "", "Last attempted observation: " + markdown_literal(index["last_observed_at"] or "unavailable"),
             "", "Last complete observation: " + markdown_literal(index["last_successful_observation_at"] or "unavailable"),
             "", "[Workspace Branch Coordination](WORKSPACE.md) · [Machine-readable index](branch-index.json)", "",
             "Recorded SHAs are references, not backups. Source reachability, dependencies and classification authority are not verified by this view.",
             "", "Known identities: " + str(index["counts"]["total"]) + " | Present: " + str(index["counts"]["present"]) +
             " | Absent: " + str(index["counts"]["absent"]) + " | Unresolved: " + str(index["counts"]["unresolved"]), ""]
    lines += _reader_navigation(index)
    lines += ["## Lifecycle investigation", "", "Use lifecycle_preflight to explain recorded prerequisites, dependency_review_context for nine-category evidence and operation_history for request/receipt chains. No read-side result grants authority or provider clearance.", ""]
    lines += ["## Historical investigation", "", "Recorded branch events: " + str(sum(len(row["history"]) for row in index["branches"])) + ". Use the machine-readable index, historical_timeline (record-level search) and historical_revisions (exact observed revisions). Recorded time is not occurrence time; source availability remains unverified.", ""]
    if index["observation_path"]:
        lines += ["[Latest observation receipt](../" + index["observation_path"] + ")", ""]
    lines += ["", "Observation configuration: " + index["observation_configuration"]["mode"] + " | External triggering: not established by saved view",
              "", "Live inventory: unverified by saved view | Pending operations: " + str(index["operational_status"]["pending_operations"])]
    if index["observation_provenance"]:
        p = index["observation_provenance"]
        lines += ["", "Scope: " + markdown_literal(p["scope"]) + " | Access: " + markdown_literal(p["permission_scope"]),
                  "", "Metadata: " + markdown_literal(", ".join(k + ": " + v for k,v in sorted(p["metadata"].items())))]
    else:
        lines += ["", "Detailed source/access provenance unavailable (legacy receipt or no observation)."]
    for limitation in index["limitations"]:
        lines.append("- Coverage limitation: " + markdown_literal(limitation))
    if any(row.get("pending_operation_path") for row in index["branches"]):
        lines += ["", "Native rename reconciliation pending. Ordinary observation publication is suspended to preserve identity; last recorded facts are not current confirmation."]
    lines += ["", "## Find branches", "",
              "Choose a purpose or historical role independently of disposition. Unknown means insufficient recorded evidence, not inactive work.",
              "", "Use compact, explained search results for selective inspection; follow the canonical record and exact context event. Search matches may come from prior revisions or scope evidence, not current instructions.", ""]
    for dimension in ("purpose", "disposition", "historical_role", "activity", "completion", "integration", "restrictions"):
        counts = {}
        for row in index["branches"]:
            value = row[dimension]
            counts[value] = counts.get(value, 0) + 1
        lines.append("- " + dimension.replace("_", " ").capitalize() + ": " +
                     ("; ".join(markdown_literal(k) + " " + str(v) for k,v in sorted(counts.items())) or "no recorded identities"))
    lines += ["", "## Inventory", "",
              "Search the JSON index or use the read-only library helper to filter independent dimensions. Attention labels are advisory.", "",
              "Each identity appears once below. Open its record or context for detail; exact observations and history remain linked.", ""]
    for row in index["branches"]:
        label = "[" + markdown_literal(row["name"]) + "](../" + row["record_path"] + ")"
        if row["system_branch"]:
            label += " (canonical system branch)"
        if row["default_branch"]:
            label += " (default branch)"
        elif row["bound_default_name"]:
            label += " (bound default name; presence not confirmed)"
        status = row["current_presence"] + " / " + row["freshness"] + " / identity " + row["identity_state"]
        if row["attention"]:
            status += " / " + ", ".join(row["attention"])
        lifecycle = " / ".join(markdown_literal(row[key]) for key in ("purpose", "disposition", "historical_role"))
        condition = " / ".join(markdown_literal(row[key]) for key in ("activity", "completion", "integration", "restrictions"))
        evidence = "[Observation](../" + row["observation_path"] + ") · tip " + row["tip"]
        if row["history"]:
            evidence += " · [" + row["history"][-1]["kind"] + "](../" + row["history"][-1]["path"] + ") · " + str(len(row["history"])) + " event(s)"
        if row.get("pending_operation_path"):
            evidence += " · [Unresolved rename](../" + row["pending_operation_path"] + ")"
        if row.get("pending_metadata_operation_path"):
            evidence += " · [Unresolved metadata operation](../" + row["pending_metadata_operation_path"] + ")"
        if row["previous_names"]:
            evidence += " · prior names: " + ", ".join(markdown_literal(n) for n in row["previous_names"])
        if row.get("context"):
            evidence += " · [Context](../history/events/" + row["context"]["event_id"] + ".json): " + markdown_literal(row["context"]["data"]["description"]) + " (" + row["context_status"] + ")"
        if row["reports"]:
            evidence += " · " + " · ".join("[report " + c["effective_status"] + "](../" + c["proposal_path"] + ")" for c in row["reports"])
        lines += ["- " + label + " — " + status,
                  "  - Purpose / disposition / historical role: " + lifecycle,
                  "  - Activity / completion / integration / restrictions: " + condition,
                  "  - " + evidence]
    lines += ["", "Each row links to the latest branch receipt and most recent event; the machine-readable index lists every recorded event and its evidence. Recorded classifications are not authenticated decisions.", ""]
    return "\n".join(lines).rstrip() + "\n"


# One repository-local workspace. Accepted decisions and observation confidence
# are separate; no provider or lifecycle operation is implied by a decision.
WORKSPACE_DECISION_FIELDS = frozenset(("actor", "reason", "expected_head", "expected_tip", "previous_membership_id", "evidence", "basis"))
WORK_SCOPE_FIELDS = frozenset(("recorded_at", "integration", "work_condition", "release_evidence",
                              "context_evidence", "blockers", "next_context", "relationships"))

def _extended(record, fields):
    present = fields & set(record)
    require(not present or present == fields, "incomplete workspace provenance")
    return bool(present)

def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())

def _check_evidence(items, when, revision=None):
    for item in items:
        require(_nonblank(item["source"]) and _nonblank(item["reference"]), "blank evidence")
        require(instant(item["recorded_at"]) <= when, "evidence postdates record")
        require(revision is None or item["revision"] == revision, "evidence revision mismatch")

def _advance_scope_obligations(member, scopes, outstanding_scopes, dispositions=None):
    """Replay existing accepted membership semantics; optional derived history labels."""
    bid = member["branch_id"]
    labels = dispositions if dispositions is not None else {}
    def label(sid, status):
        labels[sid] = (status, "workspace/memberships/" + member["id"] + ".json")
    if member["state"] == "Participating":
        outstanding = outstanding_scopes.setdefault(bid, {})
        for sid in member["scope_ids"]:
            scope = scopes[sid]
            key = (scope["base"], scope["head"])
            prior = outstanding.get(key)
            if scope["release_condition"] == "Released" and _extended(scope, WORK_SCOPE_FIELDS):
                if prior is not None:
                    label(prior, "released")
                label(sid, "released")
                outstanding.pop(key, None)
            elif scope["release_condition"] != "Released":
                if prior is not None and prior != sid:
                    label(prior, "historical")
                labels.pop(sid, None)
                outstanding[key] = sid
    elif member["state"] == "Not Participating":
        basis = member.get("basis")
        for sid in outstanding_scopes.pop(bid, {}).values():
            label(sid, basis if basis in ("released", "withdrawn") else "historical")
        if basis == "released":
            for sid in member["scope_ids"]:
                label(sid, "released")


def _workspace_scope_history(state, scopes):
    """Return current obligations and prior resolution labels from canonical decisions."""
    outstanding, dispositions, members, last_selected, last_participating, history = {}, {}, {}, {}, {}, {}
    for path, member in sorted(entries(state, "workspace/memberships/"),
                               key=lambda p: (instant(p[1]["recorded_at"]), p[1]["id"])):
        bid = member["branch_id"]
        members[bid] = member
        history.setdefault(bid, []).append(path)
        for sid in member["scope_ids"]:
            last_selected[sid] = member
            if member["state"] == "Participating":
                last_participating[sid] = member
        _advance_scope_obligations(member, scopes, outstanding, dispositions)
    return outstanding, dispositions, members, last_selected, last_participating, history


def validate_workspace_records(state, records, scopes):
    installed = instant(state["manifest.json"]["installed_at"])
    for scope in scopes.values():
        if not _extended(scope, WORK_SCOPE_FIELDS):
            continue
        when = instant(scope["recorded_at"])
        require(when >= instant(records[scope["branch_id"]]["first_seen"]), "scope predates branch discovery")
        _check_evidence(scope["release_evidence"], when, scope["head"])
        _check_evidence(scope["context_evidence"], when, scope["head"])
        require(scope["release_condition"] in ("Unknown", "Not Applicable") or bool(scope["release_evidence"]), "release condition lacks revision evidence")
        require(bool(scope["context_evidence"]), "work scope lacks revision evidence")
        require(all(_nonblank(x) for x in scope["blockers"]), "blank blocker")
        require(scope["next_context"] is None or _nonblank(scope["next_context"]), "blank continuation")
        for relation in scope["relationships"]:
            require(relation["branch_id"] in records and relation["branch_id"] != scope["branch_id"], "invalid workspace relationship")
            _check_evidence([relation["evidence"]], when, scope["head"])
    previous = {}
    outstanding_scopes = {}
    memberships = sorted((r for _, r in entries(state, "workspace/memberships/")),
                         key=lambda r: (instant(r["recorded_at"]), r["id"]))
    for member in memberships:
        branch = records[member["branch_id"]]
        when = instant(member["recorded_at"])
        old = previous.get(branch["id"])
        require(when >= installed and when >= instant(branch["first_seen"]), "decision predates discovery")
        require(old is None or when > instant(old["recorded_at"]), "ambiguous membership chronology")
        if _extended(member, WORKSPACE_DECISION_FIELDS):
            require(member["previous_membership_id"] == (old["id"] if old else None), "membership ancestry mismatch")
            require(_nonblank(member["actor"]) and _nonblank(member["reason"]), "decision provenance required")
            require(bool(member["evidence"]), "decision evidence required")
            _check_evidence(member["evidence"], when, member["expected_head"])
            selected = [scopes[sid] for sid in member["scope_ids"]]
            require(all(_extended(s, WORK_SCOPE_FIELDS) and instant(s["recorded_at"]) <= when for s in selected), "decision scope lacks provenance or postdates decision")
            basis = member["basis"]
            require(basis in {"Participating": ("current_work",), "Unresolved": ("uncertainty",),
                              "Not Participating": ("released", "withdrawn", "excluded")}[member["state"]], "decision basis conflicts with membership")
            if member["state"] == "Participating":
                require(any(s["release_condition"] in ("Unreleased", "Mixed") for s in selected), "participation requires evidenced unreleased scope")
            outstanding = outstanding_scopes.get(branch["id"], {})
            if basis == "released":
                require(bool(selected) and all(s["release_condition"] == "Released" for s in selected), "release closure requires released scopes")
                if outstanding:
                    require(all(any((s["base"], s["head"]) == key for s in selected) for key in outstanding),
                            "release closure leaves prior scope unreconciled")
            if basis == "excluded":
                require(not outstanding, "participating work requires release or explicit withdrawal")
                require(not any(s["release_condition"] in ("Unreleased", "Mixed") for s in selected), "exclusion conflicts with unreleased scope")
        else:
            require(old is None or not _extended(old, WORKSPACE_DECISION_FIELDS), "legacy decision cannot supersede evidenced decision")
        _advance_scope_obligations(member, scopes, outstanding_scopes)
        previous[branch["id"]] = member



# Authority is externally established, never derived from a report or role label.
AUTHORITY_OPERATIONS = {"read": "Reader", "submit_report": "Reporter",
                        "review_report": "Approver", "workspace_decision": "Approver",
                        "lifecycle_decision": "Approver", "context_decision": "Approver", "configure_observation": "Approver", "automatic_observation": "Operator", "manual_observation": "Operator", "rename_request": "Operator", "rename_result": "Operator", "rename_execute": "Operator", "canonical_migration": "Owner"}

def check_authority_attestation(attested, request):
    """Normalize trusted host attestation; timed grants use the actual execution clock."""
    require(type(attested) is dict and attested.get("allowed") is True and
            json_text(attested.get("request"))==json_text(request) and
            _nonblank(attested.get("reference")), "authority denied or unbound")
    minimal={"request","allowed","reference"}
    if set(attested)!=minimal:
        require(set(attested)==minimal|{"expires_at","revoked"} and
                attested["revoked"] is False and instant(attested["expires_at"])>instant(now()),
                "authority expired, revoked or malformed")
    return attested["reference"]


def require_authority(verifier, *, operation, manifest, actor, authorization,
                      expected_head, branch_id, expected_tip, recorded_at, payload):
    """Trusted host callback must explicitly attest the exact request.

    No default verifier, role inheritance, cached approval or credential storage.
    A caller-controlled callback is not an authentication/security boundary.
    """
    require(operation in AUTHORITY_OPERATIONS and callable(verifier), "unsupported or unavailable authority verifier")
    require(all(_nonblank(x) for x in (actor, authorization)), "authority reference required")
    require(sha(expected_head) and sha(expected_tip) and ident(branch_id, "br"), "invalid authority target")
    instant(recorded_at)
    request = {"operation": operation, "required_role": AUTHORITY_OPERATIONS[operation],
               "repository": manifest["repository"], "provider_id": manifest["provider_id"],
               "repository_id": manifest["id"], "actor": actor, "authorization": authorization,
               "expected_head": expected_head, "branch_id": branch_id, "expected_tip": expected_tip,
               "recorded_at": recorded_at, "payload_digest": library_digest(payload)}
    try:
        receipt = verifier(deepcopy(request))
    except Exception as error:
        raise ValueError("authority verification unavailable") from error
    return check_authority_attestation(receipt,request)

def report_time(record):
    return record["submitted_at"] if record.get("record_type") == "proposal" else record["reviewed_at"]

def _report_records(state):
    proposals, reviews = {}, {}
    for _, record in entries(state, "reports/proposals/"):
        if record.get("record_type") == "proposal":
            proposals[record["id"]] = record
        elif record.get("record_type") == "review":
            reviews.setdefault(record["report_id"], []).append(record)
        else:
            raise ValueError("design-only report is not canonical")
    for chain in reviews.values():
        chain.sort(key=lambda e: (instant(e["reviewed_at"]), e["id"]))
    return proposals, reviews

def _accepted_report_matches(state, proposal, review):
    path = review["decision_path"]
    decision = state.get(path) if isinstance(path, str) else None
    require(decision is not None and decision.get("branch_id") == proposal["branch_id"], "accepted report requires matching authoritative record")
    field, value = proposal["proposed_field"], proposal["proposed_value"]
    if field in ("purpose", "activity", "completion"):
        require(path.startswith("history/events/") and decision.get("kind") in LIFECYCLE_KINDS
                and decision["after_classification"][field] == value
                and decision["before"]["tip"] == proposal["expected_tip"], "accepted classification evidence mismatch")
        stamp = decision["recorded_at"]
    elif field == "membership":
        require(path.startswith("workspace/memberships/") and decision["state"] == value
                and decision.get("expected_tip") == proposal["expected_tip"]
                and _extended(decision, WORKSPACE_DECISION_FIELDS), "accepted membership evidence mismatch")
        stamp = decision["recorded_at"]
    else:
        require(path.startswith("workspace/scopes/") and _extended(decision, WORK_SCOPE_FIELDS)
                and decision["head"] == proposal["expected_tip"], "accepted scope evidence mismatch")
        matches = {"blocker": value in decision["blockers"], "continuation": value == decision["next_context"],
                   "dependency": any(r["branch_id"] == value for r in decision["relationships"]),
                   "release_condition": value == decision["release_condition"]}
        require(matches[field], "accepted scope value mismatch")
        # A scope alone is not an accepted decision.
        members = [d for _, d in entries(state, "workspace/memberships/") if decision["id"] in d["scope_ids"]
                   and _extended(d, WORKSPACE_DECISION_FIELDS)
                   and instant(proposal["submitted_at"]) <= instant(d["recorded_at"]) <= instant(review["reviewed_at"])]
        require(bool(members), "scope not linked to accepted membership")
        stamp = min(m["recorded_at"] for m in members)
    require(instant(proposal["submitted_at"]) <= instant(stamp) <= instant(review["reviewed_at"]), "decision time outside report review")

def validate_reports(state, branches):
    proposals, reviews = _report_records(state)
    for p in proposals.values():
        branch = branches.get(p["branch_id"])
        require(branch is not None and instant(p["submitted_at"]) >= instant(branch["first_seen"]), "report target invalid")
        require(all(_nonblank(p[k]) for k in ("reporter", "source", "reason", "proposed_value", "authorization", "authority_reference")), "blank report provenance")
        require(all(_nonblank(x["reference"]) for x in p["evidence"]) and all(_nonblank(x) for x in p["limitations"]), "blank report evidence")
    for rid, chain in reviews.items():
        require(rid in proposals, "review without proposal")
        p = proposals[rid]
        previous = None
        for review in chain:
            require(review["branch_id"] == p["branch_id"] and review["expected_tip"] == p["expected_tip"], "review target mismatch")
            require(instant(review["reviewed_at"]) >= instant(p["submitted_at"]) and
                    (previous is None or instant(review["reviewed_at"]) > instant(previous["reviewed_at"])), "review chronology conflict")
            require(review["previous_review_id"] == (previous["id"] if previous else None), "review ancestry mismatch")
            require(previous is None or previous["review_status"] == "unresolved" or
                    (previous["review_status"] == "accepted" and review["review_status"] == "superseded"), "terminal review cannot be overwritten")
            require(all(_nonblank(review[k]) for k in ("reviewer", "reason", "authorization", "authority_reference")), "blank review provenance")
            if review["review_status"] == "accepted":
                require(bool(p["evidence"]) and not p["limitations"] and any(e["revision"] == p["expected_tip"] for e in p["evidence"]), "accepted report evidence incomplete")
                _accepted_report_matches(state, p, review)
            else:
                require(review["decision_path"] is None, "nonaccepted review claims authority")
            if review["review_status"] == "superseded":
                replacement = proposals.get(review["superseded_by"])
                require(replacement is not None and replacement["id"] != rid
                        and replacement["branch_id"] == p["branch_id"]
                        and replacement["proposed_field"] == p["proposed_field"]
                        and instant(p["submitted_at"]) < instant(replacement["submitted_at"]) <= instant(review["reviewed_at"]), "invalid supersession")
            else:
                require(review["superseded_by"] is None, "unexpected supersession")
            previous = review

def _report_target(state, provider_id, repository, expected_head, branch_id, expected_tip, recorded_at):
    validate(state)
    m = state["manifest.json"]
    require(type(provider_id) is int and provider_id == m["provider_id"] and repository == m["repository"], "repository identity mismatch")
    require(sha(expected_head) and sha(expected_tip) and ident(branch_id, "br"), "invalid report target")
    at = instant(recorded_at)
    require(all(at >= instant(report_time(e)) for _, e in entries(state, "reports/proposals/")), "report predates recorded history")
    require(all(at >= instant(e["recorded_at"]) for _, e in entries(state, "observations/runs/")), "report predates observation")
    require(all(at >= instant(e["recorded_at"]) for _, e in entries(state, "history/events/")), "report predates lifecycle history")
    require(all(at >= instant(e["recorded_at"]) for _, e in entries(state, "workspace/memberships/")), "report predates workspace history")
    require(all(at >= instant(e["recorded_at"]) for prefix in ("operations/requests/","operations/receipts/") for _,e in entries(state,prefix)), "decision predates operation history")
    branch = state.get("branches/records/" + branch_id + ".json")
    require(branch is not None, "unknown stable branch ID")
    return m, branch

def prepare_report(state, *, provider_id, repository, expected_head, branch_id, expected_tip,
                   reporter, source, authorization, proposed_field, proposed_value, reason,
                   evidence, confidence, limitations, recorded_at, verifier):
    require(not pending_rename_requests(state) and not pending_metadata_requests(state), "prior operation requires reconciliation")
    m, branch = _report_target(state, provider_id, repository, expected_head, branch_id, expected_tip, recorded_at)
    require(expected_tip == branch["tip"], "report revision drift; preserve old report or re-evaluate")
    result = deepcopy(state)
    rid = allocate("report", result)
    payload = {"schema_version": 1, "id": rid, "repository_id": m["id"], "branch_id": branch_id,
               "expected_head": expected_head, "expected_tip": expected_tip, "record_type": "proposal",
               "reporter": reporter, "source": source, "submitted_at": recorded_at, "authority": "Reporter",
               "authorization": authorization, "proposed_field": proposed_field, "proposed_value": proposed_value,
               "reason": reason, "evidence": deepcopy(evidence), "confidence": confidence,
               "limitations": deepcopy(limitations), "review_status": "pending"}
    reference = require_authority(verifier, operation="submit_report", manifest=m, actor=reporter,
                                  authorization=authorization, expected_head=expected_head,
                                  branch_id=branch_id, expected_tip=expected_tip, recorded_at=recorded_at,
                                  payload={k: v for k,v in payload.items() if k != "id"})
    payload["authority_reference"] = reference
    result["reports/proposals/" + rid + ".json"] = payload
    validate(result)
    return result

def prepare_report_review(state, *, provider_id, repository, expected_head, branch_id, expected_tip,
                          report_id, expected_previous, reviewer, authorization, reason,
                          review_status, recorded_at, verifier, decision_path=None, superseded_by=None):
    require(not pending_rename_requests(state) and not pending_metadata_requests(state), "prior operation requires reconciliation")
    m, branch = _report_target(state, provider_id, repository, expected_head, branch_id, expected_tip, recorded_at)
    proposals, reviews = _report_records(state)
    p = proposals.get(report_id)
    require(p is not None and p["branch_id"] == branch_id and p["expected_tip"] == expected_tip, "review target mismatch")
    chain = reviews.get(report_id, [])
    require(expected_previous == (chain[-1]["id"] if chain else None), "stale review")
    if review_status == "accepted":
        require(branch["tip"] == expected_tip, "stale report cannot be accepted")
        row = inspect_library_record(state, expected_head, recorded_at, branch_id)
        require(row["current_presence"] == "present" and row["freshness"] == "fresh" and
                row["identity_state"] == "observed", "report target unresolved")
        claim = next(c for c in row["reports"] if c["proposal"]["id"] == report_id)
        require(not claim["uncertainty"], "report requires reconciliation before acceptance")
        require(bool(p["evidence"]) and not p["limitations"] and any(e["revision"] == expected_tip for e in p["evidence"]),
                "report evidence incomplete")
    result = deepcopy(state)
    rid = allocate("report", result)
    payload = {"schema_version": 1, "id": rid, "repository_id": m["id"], "branch_id": branch_id,
               "record_type": "review", "expected_head": expected_head, "expected_tip": expected_tip,
               "report_id": report_id, "previous_review_id": expected_previous, "reviewer": reviewer,
               "authorization": authorization, "authority": "Approver", "reason": reason,
               "review_status": review_status, "reviewed_at": recorded_at,
               "decision_path": decision_path, "superseded_by": superseded_by}
    payload["authority_reference"] = require_authority(verifier, operation="review_report", manifest=m,
               actor=reviewer, authorization=authorization, expected_head=expected_head,
               branch_id=branch_id, expected_tip=expected_tip, recorded_at=recorded_at,
               payload={k: v for k,v in payload.items() if k != "id"})
    result["reports/proposals/" + rid + ".json"] = payload
    validate(result)
    return result

def report_projection(state, generated_at):
    proposals, reviews = _report_records(state)
    grouped = {}
    latest = max((o for _,o in entries(state, "observations/runs/")), key=lambda o: instant(o["recorded_at"]), default=None)
    for p in proposals.values():
        chain = reviews.get(p["id"], [])
        last = chain[-1] if chain else None
        status = last["review_status"] if last else "pending"
        row = state["branches/records/" + p["branch_id"] + ".json"]
        gaps = []
        if p["expected_tip"] != row["tip"] or row["presence"] != "present" or row["identity_state"] != "observed" or latest is None or latest["refs"].get(row["name"]) != row["tip"]:
            gaps.append("target_changed_or_unresolved")
        if p["limitations"] or not p["evidence"] or not any(e["revision"] == p["expected_tip"] for e in p["evidence"]):
            gaps.append("evidence_incomplete")
        if (instant(generated_at) - instant(p["submitted_at"])).total_seconds() >= 604800:
            gaps.append("report_stale")
        if status == "accepted" and p["proposed_field"] in ("purpose", "activity", "completion") and row[p["proposed_field"]] != p["proposed_value"]:
            gaps.append("accepted_classification_changed")
        if status == "accepted" and p["proposed_field"] not in ("purpose", "activity", "completion"):
            member = latest_memberships(state).get(p["branch_id"])
            decision = state[last["decision_path"]]
            if member is None or not _extended(member, WORKSPACE_DECISION_FIELDS):
                gaps.append("accepted_workspace_context_changed")
            elif p["proposed_field"] == "membership":
                if member["id"] != decision["id"]:
                    gaps.append("accepted_workspace_context_changed")
            elif decision["id"] not in member["scope_ids"] or member["state"] != "Participating":
                gaps.append("accepted_workspace_context_changed")
        if status in ("pending", "unresolved", "accepted") and p["proposed_field"] in ("purpose", "activity", "completion", "membership"):
            others = [q for q in proposals.values() if q["id"] != p["id"] and
                      (q["branch_id"], q["expected_tip"], q["proposed_field"]) ==
                      (p["branch_id"], p["expected_tip"], p["proposed_field"]) and q["proposed_value"] != p["proposed_value"]
                      and (not reviews.get(q["id"]) or reviews[q["id"]][-1]["review_status"] in ("unresolved", "accepted"))]
            if others:
                gaps.append("conflicting_claims")
        grouped.setdefault(p["branch_id"], []).append({"proposal": deepcopy(p),
              "proposal_path": "reports/proposals/" + p["id"] + ".json",
              "review_paths": ["reports/proposals/" + e["id"] + ".json" for e in chain],
              "recorded_status": status, "effective_status": "unresolved" if gaps and status in ("pending", "unresolved", "accepted") else status,
              "uncertainty": gaps, "authority_status": "externally_attested_not_authenticated_here"})
    for claims in grouped.values():
        claims.sort(key=lambda c: (instant(c["proposal"]["submitted_at"]), c["proposal"]["id"]))
    return grouped

CLASSIFICATION_FIELDS = ("purpose", "disposition", "historical_role", "activity",
                         "completion", "integration", "restrictions")
LIFECYCLE_KINDS = ("classification", "retirement", "reinstatement", "correction")
DEPENDENCY_CHECKS = ("open_pull_requests", "unmerged_work", "branch_relationships",
                     "workflow_automation", "scripts", "configuration", "documentation",
                     "deployment", "provider_side_effects")

def classifications(record):
    return {k: record[k] for k in CLASSIFICATION_FIELDS}

def lifecycle_events(state, branch_id):
    return sorted((e for _, e in entries(state, "history/events/") if e["branch_id"] == branch_id
                   and e["kind"] in LIFECYCLE_KINDS), key=lambda e: (instant(e["recorded_at"]), e["id"]))

def _check_review(review, tip, tree, when):
    require(review is not None and review["tip"] == tip and review["tree"] == tree,
            "retirement requires revision-bound dependency review")
    require(instant(review["recorded_at"]) <= when and review["coverage"] == "complete"
            and not review["limitations"], "dependency review incomplete")
    require(set(review["checks"]) == set(DEPENDENCY_CHECKS) and
            all(v["outcome"] == "clear" and _nonblank(v["reference"]) for v in review["checks"].values()),
            "unresolved dependency or unmerged work")

def validate_lifecycle(state, records, observations):
    m = state["manifest.json"]
    memberships = {d["id"]: d for _, d in entries(state, "workspace/memberships/")}
    for bid, row in records.items():
        events = lifecycle_events(state, bid)
        previous = None
        retired = None
        known = {}
        for e in events:
            when = instant(e["recorded_at"])
            receipt = observations[e["observation_id"]]
            eligible = [o for o in observations.values() if instant(o["recorded_at"]) <= when]
            require(bool(eligible) and max(eligible, key=lambda o: instant(o["recorded_at"]))["id"] == receipt["id"],
                    "lifecycle decision does not reference latest observation at decision time")
            require(e["before"] == e["after"] and e["before"]["presence"] == "present"
                    and receipt["refs"].get(e["before"]["name"]) == e["before"]["tip"],
                    "lifecycle decision changes or contradicts observed ref")
            require(when >= instant(row["first_seen"]), "lifecycle identity mismatch")
            observed_events = [o for _, o in entries(state, "history/events/")
                               if o["branch_id"] == bid and o["kind"] in ("discovered", "tip_changed", "absent", "renamed")
                               and instant(o["recorded_at"]) <= when]
            latest_fact = max(observed_events, key=lambda o: instant(o["recorded_at"]), default=None)
            require(latest_fact is not None and latest_fact["after"] == e["before"]
                    and row["identity_state"] == "observed", "lifecycle event targets unresolved or absent lineage")
            require(not row["system_branch"], "canonical system branch excluded from lifecycle decisions")
            require(previous is None or when > instant(previous["recorded_at"]), "lifecycle time must advance")
            require(e["previous_lifecycle_id"] == (previous["id"] if previous else None), "lifecycle ancestry mismatch")
            require(previous is None or e["before_classification"] == previous["after_classification"], "lifecycle chain mismatch")
            require(all(_nonblank(e[k]) for k in ("actor", "authorization", "reason")) and bool(e["evidence"]), "decision provenance required")
            _check_evidence(e["evidence"], when, e["before"]["tip"])
            require(e["occurred_at"] is None or instant(e["occurred_at"]) <= when, "event occurrence postdates recording")
            before, after = e["before_classification"], e["after_classification"]
            require(before != after or e["kind"] == "correction", "empty lifecycle change")
            protected = e["before"]["name"] in ("A.R.C.H", m["default_branch"])
            if e["kind"] == "retirement":
                require(not protected and before["disposition"] != "Retired" and after["disposition"] == "Retired", "invalid retirement")
                require(receipt["coverage"] == "complete", "retirement requires complete observation")
                _check_review(e["dependency_review"], e["before"]["tip"], e["tree"], when)
                require(instant(e["dependency_review"]["recorded_at"]) >= instant(receipt["recorded_at"]), "dependency review predates observation")
                require(_nonblank(e["preservation_plan"]), "preservation plan required")
                member = memberships.get(e["workspace_membership_id"])
                require(member is not None and member["branch_id"] == bid and member["state"] == "Not Participating"
                        and member.get("basis") == "withdrawn" and member["recorded_at"] == e["recorded_at"]
                        and member.get("expected_head") == e["expected_head"] and member.get("expected_tip") == e["before"]["tip"]
                        and member["authorization"] == e["authorization"], "retirement requires reconciled workspace withdrawal")
                require(e["replacement_branch_id"] is None or (e["replacement_branch_id"] in records and e["replacement_branch_id"] != bid), "invalid replacement")
                require(e["retirement_id"] is None and e["corrects"] is None, "invalid retirement links")
                retired = e
            elif e["kind"] == "reinstatement":
                require(not protected and before["disposition"] == "Retired" and after["disposition"] in ("Active", "Legacy"), "invalid reinstatement")
                require(retired is not None and e["retirement_id"] == retired["id"], "reinstatement requires recorded retirement")
                require(e["corrects"] is None, "invalid reinstatement correction")
                retired = None
            else:
                require(before["disposition"] != "Retired" or after["disposition"] == "Retired", "retired branch requires reinstatement")
                require(after["disposition"] != "Retired" or before["disposition"] == "Retired", "retirement requires explicit transition")
                require(e["retirement_id"] is None, "invalid retirement reference")
                if e["kind"] == "correction":
                    require(e["corrects"] in known, "correction requires earlier lifecycle event")
                else:
                    require(e["corrects"] is None, "unexpected correction reference")
            if e["kind"] != "retirement":
                require(all(e[k] is None for k in ("dependency_review", "preservation_plan", "workspace_membership_id", "replacement_branch_id", "lessons")),
                        "retirement-only context outside retirement")
            previous = e
            known[e["id"]] = e
        if previous:
            require(classifications(row) == previous["after_classification"], "canonical classification contradicts lifecycle history")
        # An accepted participation decision after retirement requires a prior
        # reinstatement. Keep older participating decisions as history.
        for member in memberships.values():
            if member["branch_id"] != bid or member["state"] != "Participating":
                continue
            prior = [e for e in events if instant(e["recorded_at"]) <= instant(member["recorded_at"])]
            require(not prior or prior[-1]["after_classification"]["disposition"] != "Retired",
                    "participation while retired")

def prepare_lifecycle_decision(state, *, provider_id, repository, expected_head,
                               branch_id, expected_tip, expected_tree, expected_previous,
                               kind, changes, actor, authorization, reason, evidence,
                               recorded_at, occurred_at=None, dependency_review=None,
                               preservation_plan=None, replacement_branch_id=None,
                               lessons=None, corrects=None, retirement_id=None,
                               expected_membership=None, stale_after_seconds=604800):
    """Stage authorized metadata decisions; never perform a provider ref operation.

    Approval and dependency references are external claims, not credentials or
    independently verified host facts. Isolated publication verifies tip/tree.
    """
    require(not pending_rename_requests(state) and not pending_metadata_requests(state), "prior operation requires reconciliation")
    validate(state)
    m = state["manifest.json"]
    require(type(provider_id) is int and provider_id == m["provider_id"] and repository == m["repository"], "repository identity mismatch")
    require(sha(expected_head) and sha(expected_tip) and sha(expected_tree) and ident(branch_id, "br"), "invalid lifecycle target")
    require(kind in LIFECYCLE_KINDS, "unsupported lifecycle operation")
    require(type(changes) is dict and bool(changes) and set(changes) <= set(CLASSIFICATION_FIELDS), "invalid classification changes")
    require(all(_nonblank(x) for x in (actor, authorization, reason)), "explicit authority provenance required")
    when = instant(recorded_at)
    require(all(when > instant(e["recorded_at"]) for _, e in entries(state, "history/events/") if e["kind"] in LIFECYCLE_KINDS),
            "decision predates existing lifecycle history")
    require(all(when >= instant(d["recorded_at"]) for _, d in entries(state, "workspace/memberships/")), "decision predates workspace history")
    row = inspect_library_record(state, expected_head, recorded_at, branch_id, stale_after_seconds)
    require(row["tip"] == expected_tip and row["current_presence"] == "present" and row["freshness"] == "fresh"
            and row["identity_state"] == "observed", "lifecycle target unresolved or stale")
    require(not row["system_branch"], "canonical system branch excluded from lifecycle decisions")
    history = lifecycle_events(state, branch_id)
    require(expected_previous == (history[-1]["id"] if history else None), "stale lifecycle decision")
    result = deepcopy(state)
    member_id = None
    if kind == "retirement":
        require(row["name"] not in ("A.R.C.H", m["default_branch"]), "protected branch")
        # Explicit withdrawal is scoped to this decision, not an inferred release.
        result = prepare_workspace_decision(result, provider_id=provider_id, repository=repository,
                     expected_head=expected_head, branch_id=branch_id, expected_tip=expected_tip,
                     expected_previous=expected_membership, membership="Not Participating",
                     scopes=[], actor=actor, authorization=authorization, reason=reason,
                     evidence=[{"source": actor, "reference": authorization, "revision": expected_head,
                                "kind": "owner_declaration", "recorded_at": recorded_at}],
                     recorded_at=recorded_at, basis="withdrawn", stale_after_seconds=stale_after_seconds)
        member_id = latest_memberships(result)[branch_id]["id"]
    else:
        require(expected_membership is None, "unexpected membership change")
    current = result[row["record_path"]]
    before = classifications(current)
    after = {**before, **deepcopy(changes)}
    current.update(after)
    eid = allocate("evt", result)
    ref = {k: row[k] for k in ("name", "tip", "presence")}
    event = {"schema_version": 1, "id": eid, "repository_id": m["id"], "branch_id": branch_id,
             "observation_id": row["last_observation"], "kind": kind, "recorded_at": recorded_at,
             "before": ref, "after": deepcopy(ref), "actor": actor, "authorization": authorization,
             "reason": reason, "expected_head": expected_head, "tree": expected_tree, "occurred_at": occurred_at,
             "before_classification": before, "after_classification": after,
             "previous_lifecycle_id": expected_previous, "corrects": corrects, "retirement_id": retirement_id,
             "workspace_membership_id": member_id, "dependency_review": deepcopy(dependency_review),
             "preservation_plan": preservation_plan, "replacement_branch_id": replacement_branch_id,
             "lessons": lessons, "evidence": deepcopy(evidence)}
    result["history/events/" + eid + ".json"] = event
    validate(result)
    return result


def dependency_analysis(state, source_head, generated_at, branch_id, *, pull_requests=None,
                        git_evidence=None):
    """Advisory analysis of normalized read-only evidence, not retirement clearance.

    All provider inputs are source claims until verified by the caller. Missing
    inputs or finite source scans never establish exhaustive dependency absence.
    """
    row = inspect_library_record(state, source_head, generated_at, branch_id)
    m = state["manifest.json"]
    checks = {k: {"coverage": "unavailable", "findings": [], "limitations": ["not collected"]}
              for k in DEPENDENCY_CHECKS}
    def signal(category, kind, source, reference, fact, confidence, recorded_at):
        checks[category]["findings"].append({"kind": kind, "source": source, "reference": reference,
                     "fact": fact, "confidence": confidence, "recorded_at": recorded_at,
                     "branch_id": branch_id, "tip": row["tip"]})
    def binding(data):
        require(type(data) is dict and data.get("provider_id") == m["provider_id"] and
                type(data.get("provider_id")) is int and data.get("repository") == m["repository"]
                and data.get("tip") == row["tip"] and data.get("source_head") == source_head,
                "dependency evidence target mismatch")
        require(instant(data.get("recorded_at")) <= instant(generated_at), "dependency evidence postdates evaluation")
    if pull_requests is not None:
        binding(pull_requests)
        require(pull_requests.get("coverage") in ("complete", "partial") and type(pull_requests.get("items")) is list
                and type(pull_requests.get("limitations")) is list and
                (pull_requests["coverage"] == "partial") == bool(pull_requests["limitations"]), "invalid PR coverage")
        checks["open_pull_requests"] = {"coverage": pull_requests["coverage"], "findings": [],
                                       "limitations": deepcopy(pull_requests["limitations"])}
        seen = set()
        for pr in pull_requests["items"]:
            require(type(pr) is dict and set(pr) == {"number", "base", "head", "base_repository_id", "head_repository_id", "state", "reference"}
                    and type(pr["number"]) is int and pr["number"] > 0 and pr["number"] not in seen
                    and pr["state"] == "open" and _nonblank(pr["reference"]), "invalid PR evidence")
            seen.add(pr["number"])
            branch_name(pr["base"]); branch_name(pr["head"])
            require(all(type(pr[k]) is int and pr[k] > 0 for k in ("base_repository_id", "head_repository_id")), "invalid PR repository identity")
            roles = [side for side in ("base", "head") if pr[side + "_repository_id"] == m["provider_id"] and pr[side] == row["name"]]
            if roles:
                signal("open_pull_requests", "provider_reference_claim", "github:pulls", pr["reference"],
                       "Open PR #" + str(pr["number"]) + " references target as " + "/".join(roles), "reported", pull_requests["recorded_at"])
    if git_evidence is not None:
        binding(git_evidence)
        require(sha(git_evidence.get("comparison_head")) and type(git_evidence.get("unmerged_count")) in (int, type(None))
                and (git_evidence["unmerged_count"] is None or git_evidence["unmerged_count"] >= 0)
                and type(git_evidence.get("matches")) is list and type(git_evidence.get("limitations")) is list, "invalid Git evidence")
        checks["unmerged_work"] = {"coverage": "partial", "findings": [],
                                   "limitations": ["comparison to one pinned commit only"]}
        if git_evidence["unmerged_count"] is not None:
            signal("unmerged_work", "git_comparison_claim", "git:rev-list", git_evidence["comparison_head"],
                   str(git_evidence["unmerged_count"]) + " commits not reachable from comparison head", "reported", git_evidence["recorded_at"])
        for category in ("workflow_automation", "scripts", "configuration", "documentation", "deployment"):
            checks[category] = {"coverage": "partial", "findings": [], "limitations":
                                ["one pinned comparison tree; literal references only"] + deepcopy(git_evidence["limitations"])}
        for match in git_evidence["matches"]:
            require(type(match) is dict and set(match) == {"category", "path", "line"} and
                    match["category"] in ("workflow_automation", "scripts", "configuration", "documentation", "deployment")
                    and _nonblank(match["path"]) and type(match["line"]) is int and match["line"] > 0, "invalid source match")
            signal(match["category"], "possible_literal_reference", "git:tree",
                   git_evidence["comparison_head"] + ":" + match["path"] + ":" + str(match["line"]),
                   "Literal target name found; semantics not verified", "possible", git_evidence["recorded_at"])
    checks["branch_relationships"] = {"coverage": "partial", "findings": [], "limitations": ["recorded scope and lifecycle relationships only"]}
    view = workspace_view(state, source_head, generated_at)
    for group in ("participating", "not_participating", "unresolved"):
        for entry in view[group]:
            for scope in entry["scopes"]:
                for relation in scope.get("relationships", []):
                    if branch_id in (entry["branch_id"], relation["branch_id"]):
                        signal("branch_relationships", "declared_relationship", "workspace:scope", scope["path"],
                               relation["kind"] + ": " + entry["branch_id"] + " -> " + relation["branch_id"],
                               "reported", relation["evidence"]["recorded_at"])
    for _, record in entries(state,"branches/records/"):
        context=record.get("context")
        if context:
            for rel in context["data"]["relationships"]:
                if branch_id in (record["id"],rel["branch_id"]):
                    signal("branch_relationships","declared_relationship","branch:context","history/events/"+context["event_id"]+".json",rel["kind"]+": "+record["id"]+" -> "+rel["branch_id"],"reported",rel["evidence"]["recorded_at"])
    for _, event in entries(state, "history/events/"):
        if event["kind"] == "retirement" and event.get("replacement_branch_id") and branch_id in (event["branch_id"], event["replacement_branch_id"]):
            signal("branch_relationships", "recorded_replacement", "lifecycle:event",
                   "history/events/" + event["id"] + ".json", event["branch_id"] + " replaced by " + event["replacement_branch_id"],
                   "reported", event["recorded_at"])
    attention = [{"kind": label, "source": "canonical_library", "reference": row["record_path"],
                  "recorded_at": row["observation_recorded_at"], "confidence": "advisory"} for label in row["attention"]]
    for claim in row["reports"]:
        if claim["effective_status"] in ("pending", "unresolved"):
            attention.append({"kind": "reported_" + claim["proposal"]["proposed_field"], "source": "report_claim",
                              "reference": claim["proposal_path"], "recorded_at": claim["proposal"]["submitted_at"],
                              "confidence": claim["proposal"]["confidence"]})
    return {"repository": m["repository"], "branch_id": branch_id, "tip": row["tip"],
            "source_head": source_head, "generated_at": generated_at, "coverage": "partial",
            "checks": checks, "attention": attention, "advisory_only": True,
            "retirement_clearance": False, "recommendation": "Inspect cited evidence and unresolved checks; no operation authorized."}

def collect_open_pr_pages(fetch_page, *, manifest, source_head, tip, recorded_at, max_pages=100):
    """Read-only callback returns (normalized list, has_next). No implicit coverage."""
    require(callable(fetch_page) and type(max_pages) is int and 0 < max_pages <= 10000, "invalid PR collector")
    require(sha(source_head) and sha(tip), "revision required")
    instant(recorded_at)
    items, seen, limitations = [], set(), []
    for page in range(1, max_pages + 1):
        try:
            batch, more = fetch_page(page)
            require(type(batch) is list and type(more) is bool and (not more or bool(batch)), "invalid page")
            local = set()
            for pr in batch:
                require(type(pr) is dict and set(pr) == {"number", "base", "head", "base_repository_id", "head_repository_id", "state", "reference"}
                        and type(pr["number"]) is int and pr["number"] > 0 and pr["number"] not in seen and pr["number"] not in local
                        and pr["state"] == "open" and _nonblank(pr["reference"])
                        and all(type(pr[k]) is int and pr[k] > 0 for k in ("base_repository_id", "head_repository_id")), "duplicate or invalid PR")
                branch_name(pr["base"]); branch_name(pr["head"])
                local.add(pr["number"])
            items.extend(deepcopy(batch)); seen.update(local)
            if not more:
                break
        except Exception:
            limitations.append("PR page unavailable or invalid: " + str(page))
            break
    else:
        limitations.append("PR page bound reached")
    return {"provider_id": manifest["provider_id"], "repository": manifest["repository"],
            "source_head": source_head, "tip": tip, "recorded_at": recorded_at,
            "coverage": "partial" if limitations else "complete", "limitations": limitations, "items": items}



def _context_data(data, records, bid, tip, when):
    require(_nonblank(data["description"]) and all(data[k] is None or _nonblank(data[k]) for k in ("what_happened","remaining","next_context")), "blank context")
    for ref in data["source_references"]:
        require(_nonblank(ref["reference"]) and (ref["path"] is None or _nonblank(ref["path"])), "blank source reference")
    for rel in data["relationships"]:
        require(rel["branch_id"] in records and rel["branch_id"] != bid, "invalid context relationship")
        _check_evidence([rel["evidence"]],when,tip)
    for pr in data["pull_requests"]:
        _check_evidence([pr["evidence"]],when,tip)

def validate_context_history(state, records, observations):
    for bid,row in records.items():
        history = sorted((e for _,e in entries(state,"history/events/") if e["branch_id"]==bid and e["kind"]=="context"),
                         key=lambda e:(instant(e["recorded_at"]),e["id"]))
        prev = None
        for e in history:
            when = instant(e["recorded_at"])
            require(not row["system_branch"] and when >= instant(row["first_seen"]), "invalid context target")
            require(prev is None or when > instant(prev["recorded_at"]), "ambiguous context history")
            require(e["previous_context_id"]==(prev["id"] if prev else None) and
                    e["before_context"]==(prev["after_context"] if prev else None), "context ancestry mismatch")
            require(e["before"]==e["after"], "context cannot change observed facts")
            facts=[f for _,f in entries(state,"history/events/") if f["branch_id"]==bid and
                   f["kind"] in ("discovered","tip_changed","absent","renamed") and instant(f["recorded_at"])<=when]
            latest=max(facts,key=lambda f:instant(f["recorded_at"]),default=None)
            require(latest is not None and latest["after"]==e["before"], "context target revision mismatch")
            obs=observations[e["observation_id"]]
            require(instant(obs["recorded_at"])<=when, "context receipt postdates decision")
            if e["before"]["presence"]=="present":
                require(obs["refs"].get(e["before"]["name"])==e["before"]["tip"], "context receipt mismatch")
            else:
                require(obs["coverage"]=="complete" and e["before"]["name"] not in obs["refs"], "context absence receipt mismatch")
            require(all(_nonblank(e[k]) for k in ("actor","authorization","authority_reference","reason")) and bool(e["evidence"]), "context provenance required")
            require(e["occurred_at"] is None or instant(e["occurred_at"])<=when, "context occurrence postdates record")
            _check_evidence(e["evidence"],when,e["before"]["tip"])
            _context_data(e["after_context"],records,bid,e["before"]["tip"],when)
            prev=e
        if prev:
            require(row.get("context")=={"event_id":prev["id"],"revision":prev["before"]["tip"],"data":prev["after_context"]},
                    "current context contradicts history")
        else:
            require("context" not in row,"context requires historical decision")

def prepare_context_decision(state, *, provider_id, repository, expected_head, branch_id, expected_tip,
                             expected_previous, data, actor, authorization, reason, evidence,
                             recorded_at, verifier, occurred_at=None):
    """Append attributable context to a stable branch identity, not a provider fact."""
    require(not pending_rename_requests(state) and not pending_metadata_requests(state), "prior operation requires reconciliation")
    m,row=_report_target(state,provider_id,repository,expected_head,branch_id,expected_tip,recorded_at)
    require(row["tip"]==expected_tip and not row["system_branch"], "context target mismatch")
    old=row.get("context")
    require(expected_previous==(old["event_id"] if old else None), "stale prior context")
    result=deepcopy(state)
    eid=allocate("evt",result)
    fact={k:row[k] for k in ("name","tip","presence")}
    event={"schema_version":1,"id":eid,"repository_id":m["id"],"branch_id":branch_id,
           "observation_id":row["last_observation"],"kind":"context","recorded_at":recorded_at,
           "before":fact,"after":deepcopy(fact),"actor":actor,"authorization":authorization,"reason":reason,
           "expected_head":expected_head,"occurred_at":occurred_at,
           "before_context":deepcopy(old["data"]) if old else None,"after_context":deepcopy(data),
           "previous_context_id":expected_previous,"evidence":deepcopy(evidence)}
    event["authority_reference"]=require_authority(verifier,operation="context_decision",manifest=m,
           actor=actor,authorization=authorization,expected_head=expected_head,branch_id=branch_id,
           expected_tip=expected_tip,recorded_at=recorded_at,payload={k:v for k,v in event.items() if k!="id"})
    result["history/events/"+eid+".json"]=event
    result["branches/records/"+branch_id+".json"]["context"]={"event_id":eid,"revision":expected_tip,"data":deepcopy(data)}
    validate(result)
    return result

OP_FIELDS = frozenset(("actor","authority_reference","expected_head","preflight_observation_id","reason","review"))

def _rename_names(manifest, old, new, refs):
    branch_name(old); branch_name(new)
    protected = ("a.r.c.h", manifest["default_branch"].casefold())
    require(old.casefold() not in protected and new.casefold() not in protected
            and not new.casefold().startswith("a.r.c.h/"), "protected rename target")
    require(old.casefold() != new.casefold(), "case-only rename unsupported")
    for name in refs:
        folded = name.casefold()
        require(folded != new.casefold() and not folded.startswith(new.casefold()+"/")
                and not new.casefold().startswith(folded+"/"), "destination collision")

def _operation_common(record):
    require(OP_FIELDS <= set(record) and record["kind"] == "rename" and
            all(_nonblank(record[k]) for k in ("actor","authorization","authority_reference","reason","preservation_plan")),
            "operation requires active contract and authority")
    require(record["coverage"] == "complete" and record["preflight"] == "passed", "operation preflight incomplete")
    _check_review(record["review"], record["expected_tip"], record["expected_tree"], instant(record["recorded_at"]))
    require(record["dependency_review"] == [{"reference":record["review"]["checks"][k]["reference"],
                "revision":record["expected_tip"]} for k in sorted(DEPENDENCY_CHECKS)], "dependency references mismatch")

def _rename_expected_refs(request, before, canonical_head):
    refs = deepcopy(before["refs"])
    refs["A.R.C.H"] = canonical_head
    refs[request["destination"]] = refs.pop(request["name"])
    return refs

def validate_operations(state, records, observations):
    m = state["manifest.json"]
    requests = {v["id"]:v for _,v in entries(state,"operations/requests/") if v["kind"]=="rename"}
    results = {}
    events = [e for _,e in entries(state,"history/events/") if e["kind"]=="renamed"]
    rename_events = {e["operation_receipt_id"]:e for e in events}
    require(len(rename_events)==len(events), "duplicate rename receipt event")
    for q in requests.values():
        _operation_common(q)
        require(q["record_type"]=="request" and q["branch_id"] in records, "invalid operation request")
        before = observations.get(q["preflight_observation_id"])
        require(before is not None and before["coverage"]=="complete" and before["refs"].get(q["name"])==q["expected_tip"]
                and instant(before["recorded_at"])<=instant(q["recorded_at"]), "request lacks complete preflight observation")
        require(instant(q["review"]["recorded_at"]) >= instant(before["recorded_at"]), "dependency review predates preflight")
        _rename_names(m,q["name"],q["destination"],before["refs"])
        facts = [e for _,e in entries(state,"history/events/") if e["branch_id"]==q["branch_id"]
                 and e["kind"] in ("discovered","tip_changed","absent","renamed")
                 and instant(e["recorded_at"])<=instant(q["recorded_at"])]
        latest = max(facts,key=lambda e:instant(e["recorded_at"]),default=None)
        require(latest is not None and latest["after"]=={"name":q["name"],"tip":q["expected_tip"],"presence":"present"},
                "request does not bind stable historical identity")
    for p in sorted((v for _,v in entries(state,"operations/receipts/") if v["kind"]=="rename"),key=lambda x:(instant(x["recorded_at"]),x["id"])):
        _operation_common(p)
        require(p["record_type"]=="receipt" and p["request_id"] in requests and {"previous_receipt_id","observed_refs","observed_coverage","observed_limitations"} <= set(p), "receipt requires active readback contract")
        previous=results.get(p["request_id"])
        require(p["previous_receipt_id"]==(previous["id"] if previous else None), "receipt ancestry mismatch")
        require(previous is None or (previous["outcome"]=="unresolved" and instant(p["recorded_at"])>instant(previous["recorded_at"]) and p["native_method"]==previous["native_method"] and (previous["native_reference"] is None or p["native_reference"]==previous["native_reference"])), "terminal receipt or conflicting native evidence")
        q = requests[p["request_id"]]
        shared = ("repository_id","branch_id","name","destination","expected_tip","expected_tree","kind","dependency_review",
                  "coverage","preservation_plan","expected_side_effects","authorization","actor","reason","review","preflight_observation_id")
        require(all(p[k]==q[k] for k in shared) and instant(p["recorded_at"])>instant(q["recorded_at"]), "receipt contradicts request")
        require(p["old_ref"]==q["name"] and p["old_tip"]==q["expected_tip"],"receipt old target mismatch")
        require(all(branch_name(n)==n and sha(t) for n,t in p["observed_refs"].items()),"invalid receipt observed refs")
        require((p["observed_coverage"]=="complete")== (not p["observed_limitations"]), "receipt coverage mismatch")
        require(p["observed_coverage"] not in ("failed","unavailable") or not p["observed_refs"], "unavailable receipt claims refs")
        require(p["new_ref"]==(q["destination"] if q["destination"] in p["observed_refs"] else None) and p["new_tip"]==p["observed_refs"].get(q["destination"]), "receipt observed destination mismatch")
        if p["outcome"]=="verified":
            require(p["provider_outcome"]=="succeeded" and p["side_effects_verified"] is True and _nonblank(p["native_reference"])
                    and p["new_ref"]==q["destination"] and p["new_tip"]==q["expected_tip"] and p["new_tree"]==q["expected_tree"]
                    and bool(p["readback"]), "unverified native outcome")
            obs = observations.get(p["result_observation_id"])
            require(obs is not None and obs["coverage"]=="complete" and obs["expected_head"]==p["expected_head"]
                    and obs["recorded_at"]==p["recorded_at"] and p["observed_coverage"]=="complete" and obs["refs"]==p["observed_refs"]==_rename_expected_refs(q,observations[q["preflight_observation_id"]],p["expected_head"]),
                    "rename post-operation inventory mismatch")
            require((p["native_method"]=="git:branch-m" and obs["source"]=="git:bare") or
                    (p["native_method"]=="github:branch-rename" and obs["source"]=="github:rest"), "native evidence transport mismatch")
            e = rename_events.pop(p["id"],None)
            require(e is not None and e["branch_id"]==q["branch_id"] and e["observation_id"]==obs["id"]
                    and e["before"]=={"name":q["name"],"tip":q["expected_tip"],"presence":"present"}
                    and e["after"]=={"name":q["destination"],"tip":q["expected_tip"],"presence":"present"},"rename history missing")
        else:
            require(p["result_observation_id"] is None and p["id"] not in rename_events, "failed/unresolved rename changes identity")
            require(p["outcome"]!="failed" or (p["provider_outcome"]=="failed" and p["observed_coverage"]=="complete"
                    and p["observed_refs"]=={**observations[q["preflight_observation_id"]]["refs"],"A.R.C.H":p["expected_head"]}
                    and p["new_tree"]==q["expected_tree"] and p["side_effects_verified"] and bool(p["readback"])), "failed outcome lacks unchanged readback")
        results[p["request_id"]]=p
    require(not rename_events,"rename event has no verified operation receipt")
    ordered=sorted(requests.values(),key=lambda q:instant(q["recorded_at"]))
    for old,new in zip(ordered,ordered[1:]):
        prior=results.get(old["id"])
        require(prior is not None and prior["outcome"]!="unresolved" and instant(prior["recorded_at"])<instant(new["recorded_at"]),"overlapping or unresolved operations")

def latest_operation_receipts(state):
    result={}
    for _,p in sorted(entries(state,"operations/receipts/"),key=lambda pair:(instant(pair[1]["recorded_at"]),pair[1]["id"])):
        result[p["request_id"]]=p
    return result

def pending_rename_requests(state):
    """Outstanding requests, including nonterminal readbacks; never infer success."""
    latest=latest_operation_receipts(state)
    return [q for _,q in entries(state,"operations/requests/")
            if q["kind"]=="rename" and (q["id"] not in latest or latest[q["id"]]["outcome"]=="unresolved")]

METADATA_OPERATIONS = frozenset(("lifecycle_decision","workspace_decision","context_decision",
                                  "submit_report","review_report","configure_observation","canonical_migration"))

def pending_metadata_requests(state):
    latest=latest_operation_receipts(state)
    return [q for _,q in entries(state,"operations/requests/") if q["kind"] in ("metadata","canonical_migration")
            and (q["id"] not in latest or latest[q["id"]]["outcome"]=="unresolved")]

def _validate_record_changes(changes):
    require(len({x["path"] for x in changes})==len(changes),"duplicate changed record")
    for change in changes:
        path=change["path"]
        schema_name(path)
        require(not path.startswith(("operations/requests/","operations/receipts/")) and change["before"]!=change["after"],
                "invalid operation record change")

def validate_metadata_operations(state, records):
    m=state["manifest.json"]
    requests={q["id"]:q for _,q in entries(state,"operations/requests/") if q["kind"] in ("metadata","canonical_migration")}
    latest={}
    for q in requests.values():
        require(q["operation"] in METADATA_OPERATIONS and q["branch_id"] in records and
                all(_nonblank(q[k]) for k in ("actor","authorization","authority_reference","reason","preservation_plan")),
                "invalid metadata operation request")
        require(q["expected_refs"].get("A.R.C.H")==q["expected_head"] and m["default_branch"] in q["expected_refs"] and
                all(branch_name(n)==n and sha(t) for n,t in q["expected_refs"].items()),"invalid metadata preflight refs")
        require((q["target_presence"]=="present" and q["expected_refs"].get(q["name"])==q["expected_tip"]) or
                (q["target_presence"]=="absent" and q["name"] not in q["expected_refs"]),"target presence mismatch")
        _validate_record_changes(q["planned_changes"])
        require(bool(q["planned_changes"]),"empty operation plan")
        if q["kind"]=="canonical_migration":
            ref=q["preservation_ref"]
            require(q["operation"]=="canonical_migration" and q["name"]=="A.R.C.H" and q["expected_tip"]==q["expected_head"]
                    and _nonblank(ref) and branch_name(ref)==ref and ref.startswith("arch-preserved/") and
                    ref not in q["expected_refs"] and {x["path"] for x in q["planned_changes"]}=={"manifest.json","repository/repository.json"},
                    "invalid canonical migration plan")
        else:
            require(q["operation"]!="canonical_migration" and q["preservation_ref"] is None and
                    not any(x["path"] in ("manifest.json","repository/repository.json") for x in q["planned_changes"]),
                    "ordinary metadata cannot migrate canonical identity")
    for p in sorted((p for _,p in entries(state,"operations/receipts/") if p["kind"] in ("metadata","canonical_migration")),
                    key=lambda p:(instant(p["recorded_at"]),p["id"])):
        q=requests.get(p["request_id"])
        require(q is not None and all(p[k]==q[k] for k in ("kind","operation","branch_id")) and
                instant(p["recorded_at"])>instant(q["recorded_at"]) and _nonblank(p["readback_reference"]),
                "metadata receipt request mismatch")
        prior=latest.get(q["id"])
        require(p["previous_receipt_id"]==(prior["id"] if prior else None) and
                (prior is None or (prior["outcome"]=="unresolved" and p["intent_head"]==prior["intent_head"] and
                                   instant(p["recorded_at"])>instant(prior["recorded_at"]))),"metadata receipt ancestry mismatch")
        require(p["observed_refs"].get("A.R.C.H")==p["observed_head"] and
                all(branch_name(n)==n and sha(t) for n,t in p["observed_refs"].items()),"invalid metadata readback refs")
        _validate_record_changes(p["changed_records"])
        expected={**q["expected_refs"],"A.R.C.H":p["observed_head"]}
        if p["outcome"]=="verified":
            if q["kind"]=="canonical_migration":
                expected[q["preservation_ref"]]=q["expected_head"]
            require(p["observed_head"]!=p["intent_head"] and p["changed_records"]==q["planned_changes"] and
                    p["observed_refs"]==expected and not p["limitations"],"verified metadata receipt lacks exact readback")
        elif p["outcome"]=="failed":
            require(p["observed_head"]==p["intent_head"] and not p["changed_records"] and
                    p["observed_refs"]==expected and not p["limitations"],"failed receipt lacks unchanged readback")
        else:
            require(bool(p["limitations"]),"unresolved metadata receipt requires limits")
        latest[q["id"]]=p
    generation=m.get("canonical_generation")
    if generation:
        q=requests.get(generation["migration_request_id"])
        require(q is not None and q["kind"]=="canonical_migration" and q["preservation_ref"]==generation["preserved_ref"]
                and q["expected_head"]==generation["preserved_head"],"canonical generation lacks migration request")
        receipt=latest.get(q["id"])
        require(receipt is None or receipt["outcome"]!="failed","failed migration cannot designate replacement")
    ordered=sorted(requests.values(),key=lambda q:instant(q["recorded_at"]))
    for old,new in zip(ordered,ordered[1:]):
        p=latest.get(old["id"])
        require(p is not None and p["outcome"]!="unresolved" and instant(p["recorded_at"])<=instant(new["recorded_at"]),
                "overlapping metadata operations")

def _rename_proposal(state, *, provider_id, repository, expected_head, branch_id, expected_tip,
                     expected_tree, destination, actor, authorization, reason, review,
                     preservation_plan, expected_side_effects, recorded_at):
    m,row = _report_target(state,provider_id,repository,expected_head,branch_id,expected_tip,recorded_at)
    require(row["tip"]==expected_tip and sha(expected_tree), "rename target drift")
    lib = repository_library(state,expected_head,recorded_at)
    projected = next(x for x in lib["branches"] if x["id"]==branch_id)
    require(lib["coverage"]=="complete" and projected["current_presence"]=="present" and projected["freshness"]=="fresh"
            and row["identity_state"]=="observed" and row["restrictions"] not in ("Frozen","Read-only","Protected"), "rename target unresolved or restricted")
    require(not pending_rename_requests(state) and not pending_metadata_requests(state),"prior operation requires reconciliation")
    before = state[lib["observation_path"]]
    _rename_names(m,row["name"],destination,before["refs"])
    _check_review(review,expected_tip,expected_tree,instant(recorded_at))
    require(instant(review["recorded_at"])>=instant(before["recorded_at"]), "stale dependency review")
    oid = allocate("op",state)
    q = {"schema_version":1,"id":oid,"repository_id":m["id"],"branch_id":branch_id,"record_type":"request",
         "name":row["name"],"expected_tip":expected_tip,"expected_tree":expected_tree,"kind":"rename","destination":destination,
         "dependency_review":[{"reference":review["checks"][k]["reference"],"revision":expected_tip} for k in sorted(DEPENDENCY_CHECKS)],
         "coverage":"complete","preservation_plan":preservation_plan,"expected_side_effects":deepcopy(expected_side_effects),
         "authorization":authorization,"recorded_at":recorded_at,"preflight":"passed","actor":actor,"expected_head":expected_head,
         "preflight_observation_id":before["id"],"reason":reason,"review":deepcopy(review)}
    require(all(_nonblank(v) for v in (actor, authorization, reason, preservation_plan)), "rename proposal provenance and preservation required")
    check_schema(review, strict_json(schema_documents()["schemas/v1/operation.schema.json"])["anyOf"][0]["properties"]["review"])
    require(type(expected_side_effects) is list and all(_nonblank(v) for v in expected_side_effects)
            and len(set(expected_side_effects)) == len(expected_side_effects), "invalid expected side effects")
    return q


def prepare_rename_request(state, *, provider_id, repository, expected_head, branch_id, expected_tip,
                           expected_tree, destination, actor, authorization, reason, review,
                           preservation_plan, expected_side_effects, recorded_at, verifier):
    q = _rename_proposal(state, provider_id=provider_id, repository=repository, expected_head=expected_head,
                         branch_id=branch_id, expected_tip=expected_tip, expected_tree=expected_tree,
                         destination=destination, actor=actor, authorization=authorization, reason=reason,
                         review=review, preservation_plan=preservation_plan,
                         expected_side_effects=expected_side_effects, recorded_at=recorded_at)
    m = state["manifest.json"]
    result = deepcopy(state)
    oid = q["id"]
    actor, authorization, expected_head, branch_id, expected_tip, recorded_at = (
        q[k] for k in ("actor", "authorization", "expected_head", "branch_id", "expected_tip", "recorded_at"))
    q["authority_reference"] = require_authority(verifier,operation="rename_request",manifest=m,actor=actor,
        authorization=authorization,expected_head=expected_head,branch_id=branch_id,expected_tip=expected_tip,
        recorded_at=recorded_at,payload={k:v for k,v in q.items() if k!="id"})
    result["operations/requests/"+oid+".json"]=q
    validate(result)
    return result

def prepare_rename_result(state, *, provider_id, repository, expected_head, request_id, recorded_at,
                          snapshot, native_method, native_reference, provider_outcome, new_tree,
                          side_effects_verified, readback, verifier, expected_previous_receipt=None):
    """Reconcile an externally executed native operation; never call a provider.

    The trusted verifier must independently check current authority, actual native
    operation evidence, complete refs/tree and provider-managed side effects.
    """
    validate(state)
    q=state.get("operations/requests/"+str(request_id)+".json")
    require(q is not None and ident(request_id,"op"),"unknown rename request")
    m,row=_report_target(state,provider_id,repository,expected_head,q["branch_id"],q["expected_tip"],recorded_at)
    previous=latest_operation_receipts(state).get(request_id)
    require(expected_previous_receipt==(previous["id"] if previous else None),"stale prior receipt")
    require(previous is None or (previous["outcome"]=="unresolved" and native_method==previous["native_method"] and (previous["native_reference"] is None or native_reference==previous["native_reference"])), "request already reconciled or different native evidence")
    require(type(side_effects_verified) is bool and type(snapshot) is dict and type(readback) is list, "invalid result evidence")
    before=state["observations/runs/"+q["preflight_observation_id"]+".json"]
    latest=max((v for _,v in entries(state,"observations/runs/")),key=lambda v:instant(v["recorded_at"]))
    refs=snapshot.get("refs",{})
    require(type(refs) is dict and all(branch_name(n)==n and sha(t) for n,t in refs.items()),"invalid readback refs")
    require(native_method in ("github:branch-rename","git:branch-m") and provider_outcome in ("succeeded","failed","unknown"), "invalid native outcome claim")
    coverage=snapshot.get("coverage")
    limits=snapshot.get("limitations")
    require(coverage in ("complete","partial","failed","unavailable") and type(limits) is list and (coverage=="complete")== (not limits) and (coverage not in ("failed","unavailable") or not refs),"invalid readback coverage")
    complete=coverage=="complete" and type(snapshot.get("pages")) is int and snapshot["pages"]>0
    verified=(provider_outcome=="succeeded" and complete and latest["id"]==before["id"]
              and row["name"]==q["name"] and row["tip"]==q["expected_tip"] and row["presence"]=="present"
              and refs==_rename_expected_refs(q,before,expected_head) and new_tree==q["expected_tree"]
              and side_effects_verified and _nonblank(native_reference) and bool(readback))
    # A failed provider response alone is not proof that no change happened.
    unchanged=complete and refs=={**before["refs"],"A.R.C.H":expected_head} and new_tree==q["expected_tree"]
    outcome="verified" if verified else "failed" if provider_outcome=="failed" and unchanged and side_effects_verified and bool(readback) else "unresolved"
    result=deepcopy(state)
    p={**deepcopy(q),"id":allocate("op",result),"record_type":"receipt","request_id":request_id,
       "recorded_at":recorded_at,"expected_head":expected_head,"outcome":outcome,"old_ref":q["name"],"old_tip":q["expected_tip"],
       "new_ref":q["destination"] if q["destination"] in refs else None,
       "new_tip":refs.get(q["destination"]),"new_tree":new_tree,"readback":deepcopy(readback),
       "native_method":native_method,"native_reference":native_reference,"provider_outcome":provider_outcome,
       "result_observation_id":None,"side_effects_verified":side_effects_verified,
       "previous_receipt_id":expected_previous_receipt,"observed_refs":deepcopy(refs),"observed_coverage":coverage,"observed_limitations":deepcopy(limits)}
    p["authority_reference"]=require_authority(verifier,operation="rename_result",manifest=m,actor=q["actor"],
       authorization=q["authorization"],expected_head=expected_head,branch_id=q["branch_id"],expected_tip=q["expected_tip"],
       recorded_at=recorded_at,payload={"receipt":{k:v for k,v in p.items() if k not in ("id","authority_reference")},"snapshot":snapshot})
    if verified:
        require((native_method=="git:branch-m" and snapshot.get("source")=="git:bare") or
                (native_method=="github:branch-rename" and snapshot.get("source")=="github:rest"), "native evidence transport mismatch")
        return prepare_observation(state,snapshot,provider_id,expected_head,recorded_at,_rename_receipt=p)
    result["operations/receipts/"+p["id"]+".json"]=p
    validate(result)
    return result

def _historical_revision_paths(row):
    """Only identity-bound observed facts establish selectable source revisions."""
    revisions = {row["tip"]: {row["record_path"]}}
    for event in row["history"]:
        for fact in (event["before"], event["after"]):
            if fact:
                revisions.setdefault(fact["tip"], set()).add(event["path"])
    return {revision: sorted(paths) for revision, paths in sorted(revisions.items())}


def historical_revisions(state, source_head, generated_at, branch_id, *, offset=0, limit=100):
    """Discover exact recorded revisions, not arbitrary referenced SHAs."""
    _history_window(offset, limit)
    row = inspect_library_record(state, source_head, generated_at, branch_id)
    values = [{"revision": revision, "evidence_paths": paths,
               "current_recorded_tip": revision == row["tip"],
               "source_availability": "unverified"}
              for revision, paths in _historical_revision_paths(row).items()]
    return {"source_head": source_head, "generated_at": generated_at, "branch_id": branch_id,
            "record_path": row["record_path"], "name": row["name"],
            "previous_names": deepcopy(row["previous_names"]),
            "match_count": len(values), "offset": offset, "limit": limit,
            "next_offset": offset+limit if offset+limit < len(values) else None,
            "revisions": values[offset:offset+limit], "advisory_only": True,
            "execution_authorized": False}


def _history_window(offset, limit):
    require(type(offset) is int and offset >= 0 and type(limit) is int and 1 <= limit <= 1000,
            "invalid historical result window")


def _history_fields(value, prefix=""):
    """Search recorded leaf values, not unrelated inventory or payload maps."""
    if isinstance(value, dict):
        for key, child in sorted(value.items()):
            if key in ("refs", "expected_refs", "observed_refs", "activity") and isinstance(child, dict):
                continue
            yield from _history_fields(child, prefix+"."+key if prefix else key)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from _history_fields(child, prefix+"["+str(i)+"]")
    elif isinstance(value, (str, int, bool)):
        yield prefix, str(value)



def lifecycle_preflight(state, *, operation, **proposal):
    """Explain recorded prerequisites only; neither stage nor publish a durable request.

    Metadata preview uses the same staging validator on a private copy; rename
    uses the same proposal builder as authorized staging, without a verifier.
    Actual host state, authority and provider exclusivity are separate checks.
    """
    require(operation in ("classification", "retirement", "reinstatement", "correction", "rename"),
            "unsupported lifecycle operation")
    validate(state)
    require(type(proposal) is dict and "verifier" not in proposal and "kind" not in proposal,
            "preflight does not accept authority callbacks or a second operation")
    m = state["manifest.json"]
    target = {k: deepcopy(proposal.get(k)) for k in
              ("provider_id", "repository", "expected_head", "branch_id", "expected_tip",
               "expected_tree", "recorded_at", "destination", "changes")}
    require(sha(target["expected_head"]) and sha(target["expected_tip"]) and sha(target["expected_tree"])
            and ident(target["branch_id"], "br"), "exact lifecycle target required")
    instant(target["recorded_at"])
    row = state.get("branches/records/" + target["branch_id"] + ".json")
    blockers = []
    if target["repository"] != m["repository"] or type(target["provider_id"]) is not int or target["provider_id"] != m["provider_id"]:
        blockers.append("repository identity mismatch")
    if row is None:
        blockers.append("unknown stable branch ID")
    if not blockers:
        try:
            if operation == "rename":
                _rename_proposal(state, **proposal)
            else:
                prepare_lifecycle_decision(state, kind=operation, **proposal)
        except ValueError as error:
            blockers.append(str(error))
        except (KeyError, TypeError):
            blockers.append("malformed or missing proposal fields")
    return {"operation": operation, "target": target,
            "recorded_name": row["name"] if row else None,
            "recorded_restrictions": row["restrictions"] if row else None,
            "canonical_digest": library_digest(state), "proposal_digest": library_digest(proposal),
            "status": "blocked" if blockers else "recorded_prerequisites_satisfied",
            "blockers": blockers, "blocker_coverage": "first_validator_failure_not_exhaustive",
            "host_readback": "not_established", "trusted_authority": "not_established",
            "provider_safety": "not_established", "execution_authorized": False,
            "advisory_only": True, "publication_performed": False}


def dependency_review_context(state, source_head, generated_at, branch_id, *, tree,
                              review=None, pull_requests=None, git_evidence=None):
    """Compare collected evidence and recorded formal review; never infer clearance."""
    require(sha(tree), "exact target tree required")
    analysis = dependency_analysis(state, source_head, generated_at, branch_id,
                                   pull_requests=pull_requests, git_evidence=git_evidence)
    row = inspect_library_record(state, source_head, generated_at, branch_id)
    review_status = "not_supplied"
    review_blockers = []
    if review is not None:
        try:
            check_schema(review, strict_json(schema_documents()["schemas/v1/operation.schema.json"])["anyOf"][0]["properties"]["review"])
            _check_review(review, analysis["tip"], tree, instant(generated_at))
            require(row["observation_recorded_at"] is not None and
                    instant(review["recorded_at"]) >= instant(row["observation_recorded_at"]),
                    "dependency review predates observation")
            review_status = "recorded_complete_claim"
        except ValueError as error:
            review_status = "blocked"
            review_blockers.append(str(error))
        except (KeyError, TypeError):
            review_status = "blocked"
            review_blockers.append("malformed dependency review")
    for name, check in analysis["checks"].items():
        item = review.get("checks", {}).get(name) if type(review) is dict and type(review.get("checks")) is dict else None
        check["formal_review_claim"] = deepcopy(item) if type(item) is dict else None
        check["clearance"] = "not_established"
        check["requires_evidence_reconciliation"] = bool(
            type(item) is dict and item.get("outcome") == "clear" and
            (check["coverage"] != "complete" or check["findings"]))
    analysis.update({"tree": tree, "formal_review_status": review_status,
                     "formal_review_blockers": review_blockers,
                     "formal_review_is_claim": True, "execution_authorized": False})
    return analysis


def operation_history(state, source_head, generated_at, *, branch_id=None, request_id=None,
                      outcomes=None, offset=0, limit=100):
    """Read-only, bounded navigation of durable requests and recorded receipt chains."""
    _history_window(offset, limit)
    index = repository_library(state, source_head, generated_at)
    require(branch_id is None or any(row["id"] == branch_id for row in index["branches"]),
            "unknown stable branch ID")
    require(request_id is None or ident(request_id, "op"), "invalid request ID")
    require(outcomes is None or (type(outcomes) in (list, tuple) and
            all(v in ("pending", "unresolved", "failed", "verified") for v in outcomes)),
            "unsupported operation outcome")
    requests = list(entries(state, "operations/requests/"))
    require(request_id is None or any(q["id"] == request_id for _, q in requests),
            "unknown operation request")
    receipts = {}
    for path, receipt in entries(state, "operations/receipts/"):
        receipts.setdefault(receipt["request_id"], []).append((path, receipt))
    rows = []
    for path, q in sorted(requests, key=lambda pair: (instant(pair[1]["recorded_at"]), pair[0])):
        if (branch_id is not None and q["branch_id"] != branch_id) or (request_id is not None and q["id"] != request_id):
            continue
        chain = sorted(receipts.get(q["id"], []), key=lambda pair: (instant(pair[1]["recorded_at"]), pair[0]))
        outcome = chain[-1][1]["outcome"] if chain else "pending"
        if outcomes is not None and outcome not in outcomes:
            continue
        rows.append({"request_id": q["id"], "request_path": path, "branch_id": q["branch_id"],
                     "kind": q["kind"], "operation": q.get("operation", q["kind"]),
                     "name": q["name"], "destination": q.get("destination"),
                     "expected_head": q["expected_head"], "expected_tip": q["expected_tip"],
                     "expected_tree": q["expected_tree"], "recorded_at": q["recorded_at"],
                     "outcome": outcome, "reconciliation_required": outcome in ("pending", "unresolved"),
                     "next_context": ("Inspect durable intent and actual readback; reconcile through the existing guarded operation protocol, never redispatch."
                                      if outcome in ("pending", "unresolved") else "Terminal recorded outcome; current host state not established."),
                     "receipts": [{"path": rp, "record": deepcopy(r)} for rp, r in chain],
                     "execution_authorized": False, "automatic_retry": False})
    return {"repository": index["repository"], "source_head": source_head, "generated_at": generated_at,
            "canonical_digest": index["canonical_digest"], "match_count": len(rows),
            "offset": offset, "limit": limit, "next_offset": offset + limit if offset + limit < len(rows) else None,
            "operations": rows[offset:offset+limit], "advisory_only": True,
            "execution_authorized": False, "automatic_retry": False}


def historical_timeline(state, source_head, generated_at, *, branch_id=None, kinds=None,
                        query="", offset=0, limit=100, explain=False, compact=True):
    """Read-only event/evidence timeline ordered by recording time, then path.

    Each match is one canonical record, not a cross-record inference. Repository
    observations are global; branch filtering includes only observations linked
    by recorded branch events. The timeline is not a complete Git commit log.
    """
    _history_window(offset, limit)
    require(type(query) is str and type(explain) is bool and type(compact) is bool, "invalid history presentation")
    index = repository_library(state, source_head, generated_at)
    by_id = {r["id"]:r for r in index["branches"]}
    require(branch_id is None or (type(branch_id) is str and branch_id in by_id), "unknown historical identity")
    supported = set(("discovered","tip_changed","absent","renamed","classification","retirement",
                     "reinstatement","correction","context","observation","membership","scope",
                     "report_proposal","report_review","operation_request","operation_receipt"))
    require(kinds is None or (type(kinds) in (list,tuple) and all(type(k) is str and k in supported for k in kinds)),
            "unsupported historical kind")
    terms = list(dict.fromkeys(query.casefold().split()))
    scope_rows = {s["id"]:s for rows in _scope_rows(_workspace_projection(state,index)).values() for s in rows}
    proposals, _ = _report_records(state)
    observations_by_branch = {}
    receipts_by_request = {}
    effects = {}
    for path, event in entries(state,"history/events/"):
        observations_by_branch.setdefault(event["branch_id"],set()).add(event["observation_id"])
    for path, receipt in entries(state,"operations/receipts/"):
        receipts_by_request.setdefault(receipt["request_id"],[]).append(path)
        for change in receipt.get("changed_records",[]):
            if change["path"] in state and not change["path"].startswith("branches/records/"):
                effects.setdefault(change["path"],[]).append(path)
    rows = []
    def add(path, record, kind, stamp, bid=None, time_basis="recorded_at"):
        if kinds is not None and kind not in kinds:
            return
        if branch_id is not None and bid != branch_id:
            if kind != "observation" or record["id"] not in observations_by_branch.get(branch_id,set()):
                return
        branch = by_id.get(bid)
        links = []
        def link(relation, target):
            if target in state and {"relation":relation,"path":target} not in links:
                links.append({"relation":relation,"path":target})
        if branch:
            link("stable_identity",branch["record_path"])
        for key, prefix, rel in (
                ("observation_id","observations/runs/","observation"),
                ("preflight_observation_id","observations/runs/","preflight_observation"),
                ("result_observation_id","observations/runs/","result_observation"),
                ("previous_context_id","history/events/","previous_context"),
                ("previous_lifecycle_id","history/events/","previous_lifecycle"),
                ("corrects","history/events/","corrects"),
                ("retirement_id","history/events/","prior_retirement"),
                ("replacement_branch_id","branches/records/","replacement"),
                ("previous_membership_id","workspace/memberships/","previous_membership"),
                ("workspace_membership_id","workspace/memberships/","retirement_withdrawal"),
                ("request_id","operations/requests/","request"),
                ("previous_receipt_id","operations/receipts/","previous_receipt"),
                ("operation_receipt_id","operations/receipts/","rename_receipt"),
                ("report_id","reports/proposals/","report_proposal"),
                ("previous_review_id","reports/proposals/","previous_review"),
                ("superseded_by","reports/proposals/","superseded_by")):
            if record.get(key):
                link(rel,prefix+record[key]+".json")
        for sid in record.get("scope_ids",[]):
            link("selected_scope","workspace/scopes/"+sid+".json")
        for field in ("after_context","before_context"):
            context = record.get(field) or {}
            for relation in context.get("relationships",[]):
                link(field+"."+relation["kind"],"branches/records/"+relation["branch_id"]+".json")
        for relation in record.get("relationships",[]):
            link(relation["kind"],"branches/records/"+relation["branch_id"]+".json")
        if record.get("decision_path"):
            link("accepted_decision",record["decision_path"])
        for target in sorted(receipts_by_request.get(record["id"],[])):
            link("recorded_receipt",target)
        for target in sorted(effects.get(path,[])):
            link("recorded_effect_receipt",target)
        for change in record.get("changed_records",[]):
            link("recorded_changed_path",change["path"])
        scope = scope_rows.get(record["id"]) if kind=="scope" else None
        if scope and scope.get("scope_status_decision_path"):
            link("scope_status_basis",scope["scope_status_decision_path"])
        # The stable ID/current name are navigation, not claims about event time.
        fields = list(_history_fields(record))
        fields += [("record_path",path),("event_kind",kind)]
        if branch:
            fields += [("identity.current_name",branch["name"]),("identity.id",bid)]
        if scope:
            fields.append(("derived.scope_status",scope["scope_status"]))
        hits = [{"field":field,"terms":[t for t in terms if t in value.casefold()]}
                for field,value in fields if any(t in value.casefold() for t in terms)]
        if not all(any(t in hit["terms"] for hit in hits) for t in terms):
            return
        observation_id = record.get("observation_id") or record.get("result_observation_id")
        observation_path = path if kind=="observation" else "observations/runs/"+str(observation_id)+".json" if observation_id else None
        observation = state.get(observation_path)
        # Explicit result observation, not a preflight timestamp or guessed occurrence.
        observed_at = observation["recorded_at"] if observation else None
        item = {"path":path,"id":record["id"],"kind":kind,"branch_id":bid,
                "current_recorded_name":branch["name"] if branch else None,
                "recorded_at":record.get("recorded_at"),
                "sort_time":stamp,"time_basis":time_basis,"observed_at":observed_at,
                "observation_path":observation_path if observation else None,
                "observation_source":observation["source"] if observation else None,
                "recorded_source":record.get("source"),
                "occurred_at":record.get("occurred_at"),
                "chronology":"occurrence_unavailable" if not record.get("occurred_at") else "occurrence_recorded_separately",
                "provenance":"observed_record" if kind in ("observation","discovered","tip_changed","absent","renamed") else "recorded_claim_or_decision",
                "links":sorted(links,key=lambda x:(x["relation"],x["path"])),
                "reason":record.get("reason"),"actor":record.get("actor") or record.get("reporter") or record.get("reviewer"),
                "before":deepcopy(record.get("before")),"after":deepcopy(record.get("after")),
                "recorded_revision":(record.get("after") or {}).get("tip") or record.get("expected_tip") or record.get("head"),
                "source_reachability":"unverified","execution_authorized":False}
        if "before_classification" in record:
            item["classification_before"] = deepcopy(record["before_classification"])
            item["classification_after"] = deepcopy(record["after_classification"])
        if scope:
            item["scope_status"] = scope["scope_status"]
            item["scope_status_as_of"] = generated_at
        if kind=="operation_receipt":
            item["recorded_outcome"] = record.get("outcome")
            request_path = "operations/requests/"+record["request_id"]+".json"
            request = state[request_path]
            item["request_expected_tip"] = request.get("expected_tip")
            item["request_path"] = request_path
        if not compact:
            item["record"] = deepcopy(record)
        if explain:
            item["match_explanation"] = {"terms":terms,"evidence":hits[:20],"evidence_count":len(hits),
                                         "truncated":len(hits)>20,"same_record":True}
        rows.append(item)
    for path, event in entries(state,"history/events/"):
        add(path,event,event["kind"],event["recorded_at"],event["branch_id"])
    for path, observation in entries(state,"observations/runs/"):
        add(path,observation,"observation",observation["recorded_at"])
    for path, member in entries(state,"workspace/memberships/"):
        add(path,member,"membership",member["recorded_at"],member["branch_id"])
    for path, scope in entries(state,"workspace/scopes/"):
        # Legacy scopes may omit their own recorded time. Use only an actual
        # selecting membership as an ordering basis; never invent an occurrence.
        stamp = scope.get("recorded_at")
        basis = "recorded_at"
        if stamp is None:
            selections = [m["recorded_at"] for _,m in entries(state,"workspace/memberships/") if scope["id"] in m["scope_ids"]]
            stamp = min(selections,key=instant) if selections else None
            basis = "first_recorded_selection" if selections else "unavailable"
        add(path,scope,"scope",stamp,scope["branch_id"],basis)
    for path, report in entries(state,"reports/proposals/"):
        bid = report.get("branch_id") or proposals[report["report_id"]]["branch_id"]
        add(path,report,"report_"+report["record_type"],report_time(report),bid,
            "submitted_at" if report["record_type"]=="proposal" else "reviewed_at")
    for prefix, kind in (("operations/requests/","operation_request"),("operations/receipts/","operation_receipt")):
        for path, record in entries(state,prefix):
            add(path,record,kind,record["recorded_at"],record.get("branch_id"))
    rows.sort(key=lambda x:(x["sort_time"] is None, instant(x["sort_time"]) if x["sort_time"] else instant(index["generated_at"]),x["path"]))
    return {"repository":index["repository"],"source_head":source_head,"generated_at":generated_at,
            "canonical_digest":index["canonical_digest"],"branch_id":branch_id,
            "observation_coverage":index["coverage"],"observation_limitations":deepcopy(index["limitations"]),
            "history_coverage":"recorded_metadata_only","source_reachability":"unverified",
            "ordering":"recorded_or_explicit_selection_time_then_path_unknown_last_not_occurrence_order",
            "match_count":len(rows),"offset":offset,"limit":limit,
            "next_offset":offset+limit if offset+limit<len(rows) else None,
            "events":rows[offset:offset+limit],"advisory_only":True,"execution_authorized":False}


def historical_context(state, source_head, generated_at, *, query="", offset=0, limit=100,
                       filters=None, explain=False, compact=False, evidence=False, branch_id=None, kinds=None):
    """Legacy branch search by default; opt into selective record-level evidence."""
    require(type(evidence) is bool,"invalid evidence mode")
    if evidence:
        require(filters is None,"branch dimension filters belong to branch search")
        return historical_timeline(state,source_head,generated_at,branch_id=branch_id,kinds=kinds,
                                   query=query,offset=offset,limit=limit,explain=explain,compact=compact)
    require(branch_id is None and kinds is None,"record filters require evidence mode")
    result = search_library(state, source_head, generated_at, query=query, offset=offset, limit=limit,
                            filters=filters,explain=explain,compact=compact)
    return {**result, "advisory_only": True, "source_reachability": "unverified",
            "historical_evidence_is_not_current_authority": True}

def latest_memberships(state):
    result = {}
    for _, member in entries(state, "workspace/memberships/"):
        prev = result.get(member["branch_id"])
        if prev is None or instant(prev["recorded_at"]) < instant(member["recorded_at"]):
            result[member["branch_id"]] = member
    return result

def prepare_workspace_decision(state, *, provider_id, repository, expected_head, branch_id,
                               expected_tip, expected_previous, membership, scopes,
                               actor, authorization, reason, evidence, recorded_at, basis=None,
                               stale_after_seconds=604800):
    """Stage append-only scope and decision records, never authenticate authority.

    Caller independently verifies owner/delegate approval for this exact input,
    repository, source head, branch tip and decision. No report is auto-accepted.
    """
    require(not pending_rename_requests(state) and not pending_metadata_requests(state), "prior operation requires reconciliation")
    validate(state)
    m = state["manifest.json"]
    require(type(provider_id) is int and provider_id == m["provider_id"] and repository == m["repository"], "repository identity mismatch")
    require(sha(expected_head) and sha(expected_tip) and ident(branch_id, "br"), "invalid target")
    require(membership in ("Participating", "Not Participating", "Unresolved"), "invalid membership")
    require(all(_nonblank(x) for x in (actor, authorization, reason)), "explicit decision provenance required")
    if basis is None:
        basis = {"Participating": "current_work", "Unresolved": "uncertainty"}.get(membership)
    require(basis in ("current_work", "uncertainty", "released", "withdrawn", "excluded"), "explicit exclusion basis required")
    require(type(scopes) is list and type(evidence) is list, "invalid decision input")
    when = instant(recorded_at)
    require(all(when >= instant(d["recorded_at"]) for _, d in entries(state, "workspace/memberships/")), "decision predates existing workspace history")
    library = repository_library(state, expected_head, recorded_at, stale_after_seconds)
    row = next((r for r in library["branches"] if r["id"] == branch_id), None)
    require(row is not None and row["tip"] == expected_tip, "branch identity or tip drift")
    old = latest_memberships(state).get(branch_id)
    require(expected_previous == (old["id"] if old else None), "stale prior membership")
    require(old is None or when > instant(old["recorded_at"]), "decision time must advance")
    result = deepcopy(state)
    selected = []
    # Existing scope IDs retain exact history; new scopes are immutable records.
    for item in scopes:
        if isinstance(item, str):
            scope = result.get("workspace/scopes/" + item + ".json")
            require(scope is not None and scope["branch_id"] == branch_id, "foreign scope")
            selected.append(item)
        else:
            require(type(item) is dict and set(item) == (WORK_SCOPE_FIELDS - {"recorded_at"}) | {"base", "head", "description", "release_condition"}, "invalid scope input")
            sid = allocate("scope", result)
            scope = {**deepcopy(item), "schema_version": 1, "id": sid, "repository_id": m["id"],
                     "branch_id": branch_id, "recorded_at": recorded_at}
            result["workspace/scopes/" + sid + ".json"] = scope
            selected.append(sid)
    mid = allocate("mem", result)
    decision = {"schema_version": 1, "id": mid, "repository_id": m["id"], "workspace_id": m["workspace_id"],
                "branch_id": branch_id, "state": membership, "decision_status": "accepted",
                "authorization": authorization, "scope_ids": selected, "recorded_at": recorded_at,
                "actor": actor, "reason": reason, "expected_head": expected_head, "expected_tip": expected_tip,
                "previous_membership_id": expected_previous, "evidence": deepcopy(evidence), "basis": basis}
    result["workspace/memberships/" + mid + ".json"] = decision
    validate(result)
    if membership == "Participating":
        projected = _workspace_projection(result, library)
        require(any(r["branch_id"] == branch_id for r in projected["participating"]), "participation unresolved or ineligible")
    return result

def _scope_continuation(row, scope, coverage):
    """Derived navigation, not an assignment, permission or inferred decision."""
    condition = scope.get("work_condition", "Unknown")
    if scope["scope_status"] in ("historical", "released", "withdrawn"):
        status = "historical_only"
    elif coverage != "complete" or row["effective_membership"] != "Participating" or scope["scope_status"] != "current":
        status = "reconcile_prior_or_unresolved"
    elif condition == "Complete":
        status = "completed_checkpoint"
    elif condition == "Blocked":
        status = "review_recorded_blockers"
    elif condition == "Paused":
        status = "paused_review_resume_conditions"
    elif condition == "Awaiting Review":
        status = "review_required"
    elif scope.get("blockers"):
        status = "review_recorded_blockers"
    elif condition in ("In Progress", "Incomplete") and scope.get("next_context"):
        status = "recorded_continuation"
    else:
        status = "no_actionable_context_established"
    return {"status": status, "branch_id": row["branch_id"], "revision": scope["head"],
            "scope_path": scope["path"], "decision_path": scope["scope_status_decision_path"],
            "observation_path": row["observation_path"], "work_condition": condition,
            "next_context": scope.get("next_context"), "blockers": deepcopy(scope.get("blockers", [])),
            "evidence": deepcopy(scope.get("context_evidence", [])),
            "authorization_required": True, "execution_authorized": False}


def _workspace_projection(state, library):
    scopes = {r["id"]: r for _, r in entries(state, "workspace/scopes/")}
    outstanding, dispositions, members, last_selected, last_participating, history = _workspace_scope_history(state, scopes)
    scopes_by_branch = {}
    for sid, scope in scopes.items():
        scopes_by_branch.setdefault(scope["branch_id"], []).append(sid)
    when = instant(library["generated_at"])
    scope_evidence = {}
    for obs in sorted((o for _,o in entries(state,"observations/runs/")),key=lambda o:instant(o["recorded_at"])):
        for item in obs.get("provenance",{}).get("work_scopes",[]):
            scope_evidence[item["scope_id"]] = {"observation_id":obs["id"],"coverage":obs["coverage"],"data":deepcopy(item)}
    groups = {"participating": [], "not_participating": [], "unresolved": []}
    for row in library["branches"]:
        bid = row["id"]
        decision = members.get(bid)
        selected = [deepcopy(scopes[s]) for s in decision["scope_ids"]] if decision else []
        recorded = decision["state"] if decision else "Unresolved"
        effective = recorded
        gaps = []
        if not decision or not _extended(decision, WORKSPACE_DECISION_FIELDS):
            gaps.append("membership_not_evidenced")
        elif instant(decision["recorded_at"]) > when:
            gaps.append("decision_postdates_view")
        if decision and _extended(decision, WORKSPACE_DECISION_FIELDS):
            if decision["expected_tip"] != row["tip"]:
                gaps.append("decision_tip_changed")
            if row["current_presence"] != "present" or row["freshness"] != "fresh":
                gaps.append("current_ref_unverified")
            conditions = {}
            for s in selected:
                conditions.setdefault((s["base"], s["head"]), set()).add(s["release_condition"])
            if any(len(v) > 1 for v in conditions.values()):
                gaps.append("conflicting_scope_release_conditions")
        if recorded == "Participating":
            if row["disposition"] == "Retired":
                gaps.append("retired_requires_reinstatement")
            if row["system_branch"]:
                gaps.append("system_branch_not_project_work")
            if row["identity_state"] == "unresolved":
                gaps.append("identity_unresolved")
            current_scopes = [s for s in selected if _extended(s, WORK_SCOPE_FIELDS)
                              and instant(s["recorded_at"]) <= when and s["head"] == row["tip"]
                              and s["release_condition"] in ("Unreleased", "Mixed")]
            if not current_scopes:
                gaps.append("no_current_evidenced_unreleased_scope")

        outstanding_ids = set(outstanding.get(bid, {}).values())
        relevant_ids = set(decision["scope_ids"] if decision else ()) | outstanding_ids
        for sid in sorted(relevant_ids):
            scope = scopes[sid]
            evidence = scope_evidence.get(sid)
            basis_member = last_participating.get(sid) if sid in outstanding_ids else last_selected.get(sid)
            if evidence and recorded == "Participating" and scope["release_condition"] == "Unreleased" and basis_member and instant(evidence["data"]["recorded_at"]) >= instant(basis_member["recorded_at"]) and any(not rel["prerelease"] and rel["relation"] == "base_ancestor_or_equal" for rel in evidence["data"]["releases"]):
                if "release_evidence_requires_reconciliation" not in gaps:
                    gaps.append("release_evidence_requires_reconciliation")
        if row.get("pending_operation_path"):
            gaps.append("native_rename_reconciliation_required")
        if row.get("pending_metadata_operation_path"):
            gaps.append("metadata_operation_reconciliation_required")
        if gaps:
            effective = "Unresolved"
        decision_path = "workspace/memberships/" + decision["id"] + ".json" if decision else None
        selected_ids = [s["id"] for s in selected]
        visible_ids = list(dict.fromkeys(selected_ids + sorted(outstanding_ids)))
        def decorate_scope(sid):
            s = deepcopy(scopes[sid])
            is_current = (effective == "Participating" and sid in selected_ids
                          and sid in outstanding_ids and s["head"] == row["tip"]
                          and s["release_condition"] in ("Unreleased", "Mixed"))
            selected_member = last_participating.get(sid) if sid in outstanding_ids else last_selected.get(sid)
            selected_path = "workspace/memberships/" + selected_member["id"] + ".json" if selected_member else None
            if is_current or sid in outstanding_ids:
                status, status_path = ("current" if is_current else "outstanding"), selected_path
            else:
                status, status_path = dispositions.get(sid, ("unresolved" if effective == "Unresolved" and sid in selected_ids else "historical", selected_path))
            return {**s, "path": "workspace/scopes/" + sid + ".json", "scope_status": status,
                    "scope_status_decision_path": status_path,
                    "outstanding": sid in outstanding_ids, "selected": sid in selected_ids,
                    "provider_evidence": deepcopy(scope_evidence.get(sid)),
                    "provider_evidence_status": "current_attempt" if sid in scope_evidence and scope_evidence[sid]["observation_id"] == library["observation_id"] else "prior_observation" if sid in scope_evidence else "unavailable"}
        item = {"branch_id": bid, "name": row["name"], "record_path": row["record_path"],
                "tip": row["tip"], "purpose": row["purpose"], "activity": row["activity"],
                "completion": row["completion"], "disposition": row["disposition"],
                "integration": row["integration"], "current_presence": row["current_presence"],
                "freshness": row["freshness"], "recorded_membership": recorded,
                "effective_membership": effective, "uncertainty": gaps,
                "decision_path": decision_path, "decision": deepcopy(decision),
                "scopes": [decorate_scope(sid) for sid in visible_ids],
                "historical_scopes": [decorate_scope(sid) for sid in sorted(scopes_by_branch.get(bid, [])) if sid not in visible_ids],
                "observation_path": row["observation_path"],
                "membership_history": list(history.get(bid, [])),
                "authority_status": "external_verification_required", "reports": deepcopy(row["reports"]),
                "branch_context": deepcopy(row.get("context")), "context_status": row["context_status"]}
        item["continuation"] = [_scope_continuation(item, s, library["coverage"]) for s in item["scopes"]]
        groups[{"Participating": "participating", "Not Participating": "not_participating", "Unresolved": "unresolved"}[effective]].append(item)
    return {**{k: deepcopy(library[k]) for k in ("repository", "repository_id", "source_head", "generated_at",
                     "canonical_digest", "coverage", "freshness", "stale_after_seconds", "observation_id",
                     "last_observed_at", "observation_source", "observation_path", "limitations", "observation_provenance",
                     "last_successful_observation_id", "last_successful_observation_at", "observation_configuration", "operational_status",
                     "installed_source_revision", "investigation")},
            "view_version": 2, "workspace_id": state["manifest.json"]["workspace_id"],
            **groups, "counts": {k: len(v) for k, v in groups.items()},
            "dependency_coverage": "recorded_scope_relationships_only"}

def workspace_view(state, source_head, generated_at, stale_after_seconds=604800):
    return _workspace_projection(state, repository_library(state, source_head, generated_at, stale_after_seconds))

def route_workspace(state, source_head, generated_at, *, query="", include_unresolved=False, offset=0, library_offset=0, limit=100,
                    stale_after_seconds=604800, compact=False, explain=False):
    """Advisory route to current scope context; never grants authority."""
    require(type(query) is str and type(include_unresolved) is bool and type(limit) is int and 1 <= limit <= 1000
            and type(offset) is int and offset >= 0 and type(library_offset) is int and library_offset >= 0, "invalid route request")
    require(type(compact) is bool and type(explain) is bool, "invalid route presentation options")
    library = repository_library(state, source_head, generated_at, stale_after_seconds)
    view = _workspace_projection(state,library)
    terms = query.casefold().split()
    candidates = view["participating"] + (view["unresolved"] if include_unresolved else [])
    matched = []
    for row in candidates:
        groups = [("branch", "recorded_projection", row["record_path"], [row["name"], row["branch_id"], row["purpose"], row["activity"]])]
        for scope in row["scopes"]:
            if scope["scope_status"] in ("current", "outstanding", "unresolved"):
                groups.append(("scope", scope["scope_status"], scope["path"], _scope_search_values(scope)))
        if row["branch_context"]:
            groups.append(("context", row["context_status"], "history/events/" + row["branch_context"]["event_id"] + ".json",
                           [row["branch_context"]["data"][k] or "" for k in ("description","what_happened","remaining","next_context")]))
        for claim in row["reports"]:
            groups.append(("report", "recorded_claim", claim["proposal_path"],
                           [claim["proposal"][k] for k in ("proposed_field", "proposed_value", "reason")]))
        values = [value for _, _, _, group in groups for value in group]
        if all(t in "\n".join(values).casefold() for t in terms):
            result = row
            if compact:
                result = {k: deepcopy(row[k]) for k in ("branch_id","name","record_path","tip","purpose","activity",
                          "completion","disposition","integration","current_presence","freshness","recorded_membership",
                          "effective_membership","uncertainty","decision_path","observation_path","context_status")}
                result["context_path"] = "history/events/" + row["branch_context"]["event_id"] + ".json" if row["branch_context"] else None
                result["description"] = row["branch_context"]["data"]["description"] if row["branch_context"] else None
                result["scopes"] = [{k: deepcopy(sc[k]) for k in ("path","head","scope_status","release_condition","integration","scope_status_decision_path")} for sc in row["scopes"]]
                result["historical_scope_paths"] = [sc["path"] for sc in row["historical_scopes"]]
                result["continuation"] = [{k: deepcopy(e[k]) for k in ("status","revision","scope_path","decision_path","next_context","blockers","execution_authorized")} for e in row["continuation"]]
                result["report_paths"] = [c["proposal_path"] for c in row["reports"]]
                result["execution_authorized"] = False
            if explain:
                hits = []
                for field,status,path,items in groups:
                    found = list(dict.fromkeys(t for t in terms if t in "\n".join(items).casefold()))
                    if found:
                        hits.append({"field":field,"status":status,"path":path,"terms":found})
                result = {**result, "match_explanation":{"terms":list(dict.fromkeys(terms)),
                    "evidence":hits[:20],"evidence_count":len(hits),"truncated":len(hits)>20,"advisory_only":True}}
            matched.append(result)
    historical = _search_projection(library,query=query,offset=library_offset,limit=limit,scope_rows=_scope_rows(view), compact=compact, explain=explain)
    return {"advisory_only": True, "coverage": view["coverage"], "match_count": len(matched),
            "offset": offset, "limit": limit, "next_offset": offset + limit if offset + limit < len(matched) else None,
            "branches": matched[offset:offset+limit], "library_matches": historical["branches"],
            "library_match_count": historical["match_count"], "library_offset": library_offset,
            "library_next_offset": historical["next_offset"]}


def workspace_relationship_analysis(state, source_head, generated_at):
    """Advisory graph of currently supported work; no inferred execution order.

    A scope declaration is not a proven integration dependency. Unresolved
    targets and historical scopes remain visible, not silently promoted.
    """
    view = workspace_view(state, source_head, generated_at)
    return _workspace_relationships(view)


def _workspace_relationships(view):
    current = {r["branch_id"]: r for r in view["participating"]}
    by_id = {r["branch_id"]: r for group in ("participating", "unresolved", "not_participating") for r in view[group]}
    edges = []
    adjacency = {bid: set() for bid in current}
    for row in view["participating"] + view["unresolved"] + view["not_participating"]:
        for scope in row["scopes"] + row["historical_scopes"]:
            active = row["branch_id"] in current and scope["scope_status"] == "current"
            for relation in scope.get("relationships", []):
                target = relation["branch_id"]
                supported = active and target in current
                edge = {"from": row["branch_id"], "to": target, "kind": relation["kind"],
                        "scope_path": scope["path"], "scope_status": scope["scope_status"], "evidence": deepcopy(relation["evidence"]),
                        "target_name": by_id[target]["name"], "target_membership": by_id[target]["effective_membership"],
                        "target_record_path": by_id[target]["record_path"], "source_revision": scope["head"],
                        "status": "current_recorded_claim" if supported else "requires_reconciliation"}
                edges.append(edge)
                if supported and relation["kind"] == "depends_on":
                    adjacency[row["branch_id"]].add(target)
    # Iterative traversal avoids recursion on long branch chains.
    cycles = []
    for start in sorted(adjacency):
        seen = set()
        todo = list(adjacency[start])
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            todo.extend(adjacency[node] - seen)
        if start in seen:
            cycles.append(start)
    return {"source_head": view["source_head"], "generated_at": view["generated_at"], "coverage": "recorded_claims_only",
            "edges": sorted(edges, key=lambda e: (e["from"], e["to"], e["kind"], e["scope_path"])),
            "possible_cycle_branch_ids": cycles, "advisory_only": True,
            "integration_order": "not_established", "execution_authorized": False}

def render_workspace(view):
    lines = ["# Workspace Branch Coordination", "", "Derived navigation; one current unreleased workspace per repository.",
             "", "[Repository Branch Library](REPOSITORY-OVERVIEW.md) · [Machine-readable workspace](workspace-index.json)",
             "", "Projection input head: " + view["source_head"],
             "", "Installed source revision: " + view.get("installed_source_revision", "see manifest"), "", "Generated: " + markdown_literal(view["generated_at"]),
             "", "Coverage: " + view["coverage"] + " | Freshness: " + view["freshness"],
             "", "Last attempted observation: " + markdown_literal(view["last_observed_at"] or "unavailable"),
             "", "Last complete observation: " + markdown_literal(view["last_successful_observation_at"] or "unavailable"),
             "", "Observation source: " + markdown_literal(view["observation_source"] or "unavailable"),
             "", "Live inventory: unverified by saved view | Observation mode: " + view["observation_configuration"]["mode"] + " | Pending operations: " + str(view["operational_status"]["pending_operations"]),
             "", "Recorded acceptance references are not independently authenticated. Integration is not release. Relationships are recorded claims, not an exhaustive dependency scan.", ""]
    lines += _reader_navigation(view)
    lines += ["## Lifecycle investigation", "", "Follow retirement_withdrawal links in historical_timeline to the explicit membership decision; reinstatement does not restore participation. Use operation_history for recorded outcomes, never automatic retries.", ""]
    lines += ["## Historical investigation", "", "Follow canonical scope/decision and prior context links. Use historical_timeline for recorded events and historical_revisions for exact selectable source revisions; historical evidence is not a current assignment.", "", "## Resume work", "",
              "Start with a supported participating decision and its current scope. Confirm the exact observed tip against the host before acting.",
              "", "Earlier outstanding scopes retain obligations at their recorded revision. Their blockers are not automatically current blockers; consult the latest branch context and authorized scope evidence. Unknown membership does not mean active work, retirement or exclusion.",
              "", "Participating: " + str(view["counts"]["participating"]) + " | Recorded exclusions: " + str(view["counts"]["not_participating"]) + " | Unresolved membership: " + str(view["counts"]["unresolved"]), ""]
    actionable = [(row, entry) for row in view["participating"] for entry in row.get("continuation", [])
                  if entry["status"] == "recorded_continuation"]
    if not actionable:
        lines += ["No actionable implementation continuation is established by current recorded scopes.", ""]
    for row in view["participating"]:
        for entry in sorted(row.get("continuation", []), key=lambda e: (e["status"] != "recorded_continuation", e["status"], e["scope_path"])):
            if entry["status"] in ("reconcile_prior_or_unresolved", "historical_only"):
                continue
            lines.append("- [" + markdown_literal(row["name"]) + "](../" + row["record_path"] + ") — " +
                         markdown_literal(entry["status"].replace("_", " ")) + "; [scope](../" + entry["scope_path"] +
                         "); exact recorded revision " + entry["revision"] + "; verify current host state and authority before acting.")
            if entry["next_context"]:
                lines.append("  - Recorded context (not permission): " + markdown_literal(entry["next_context"]))
    prior = [(row, entry) for group in ("participating", "unresolved", "not_participating")
             for row in view[group] for entry in row.get("continuation", [])
             if entry["status"] == "reconcile_prior_or_unresolved"]
    if prior:
        lines += ["", "### Earlier obligations requiring reconciliation", ""]
        for row, entry in prior:
            lines.append("- [" + markdown_literal(row["name"]) + "](../" + row["record_path"] +
                         ") · [Earlier scope](../" + entry["scope_path"] + ") · revision " + entry["revision"] +
                         " — not a current assignment.")
    lines += ["", "## Recorded relationships", "", "Current and historical claims only; no execution order or clearance.", ""]
    graph = _workspace_relationships(view)
    by_id = {r["branch_id"]: r for group in ("participating", "unresolved", "not_participating") for r in view[group]}
    for edge in graph["edges"]:
        lines.append("- [" + markdown_literal(by_id[edge["from"]]["name"]) + "](../" + by_id[edge["from"]]["record_path"] +
                     ") — " + markdown_literal(edge["kind"]) + " — [" + markdown_literal(edge["target_name"]) +
                     "](../" + edge["target_record_path"] + "); " + markdown_literal(edge["status"].replace("_", " ")) +
                     "; target " + markdown_literal(edge["target_membership"]) + "; [source scope and evidence](../" + edge["scope_path"] + ")")
    if not graph["edges"]:
        lines.append("None recorded.")
    if graph["possible_cycle_branch_ids"]:
        lines.append("Possible recorded dependency cycles (not proven blockers): " +
                     ", ".join(markdown_literal(by_id[bid]["name"]) for bid in graph["possible_cycle_branch_ids"]))
    lines += [""]
    for group, title in (("participating", "Supported participating decisions"), ("not_participating", "Recorded exclusions"), ("unresolved", "Unresolved or requiring reconciliation")):
        lines += ["## " + title + " (" + str(view["counts"][group]) + ")", ""]
        for row in view[group]:
            lines += ["- [" + markdown_literal(row["name"]) + "](../" + row["record_path"] + ") — " + row["effective_membership"] +
                      "; recorded membership " + row["recorded_membership"] + "; " + markdown_literal(row["activity"]) + "; " + row["current_presence"] +
                      "; purpose " + markdown_literal(row["purpose"]) + "; disposition " + markdown_literal(row["disposition"]) +
                      "; completion " + markdown_literal(row["completion"]) + "; integration " + markdown_literal(row["integration"]) + "; tip " + row["tip"]]
            if row["branch_context"]:
                lines.append("  - [Branch context](../history/events/" + row["branch_context"]["event_id"] + ".json): " + markdown_literal(row["branch_context"]["data"]["description"]) + " (" + row["context_status"] + ")")
            if row["branch_context"]:
                data = row["branch_context"]["data"]
                remaining, continuation = data.get("remaining"), data.get("next_context")
                label = "Recorded continuation at current revision" if row["context_status"] == "recorded_current_revision" else "Prior-revision continuation (reconcile before use)"
                if remaining and remaining == continuation:
                    lines.append("  - " + label + " / recorded remaining context (does not discharge scope obligations): " + markdown_literal(remaining))
                else:
                    if remaining:
                        lines.append("  - Recorded remaining context (does not discharge scope obligations): " + markdown_literal(remaining))
                    if continuation:
                        lines.append("  - " + label + ": " + markdown_literal(continuation))
            if row["decision_path"]:
                lines.append("  - [Latest decision](../" + row["decision_path"] + ") · basis " + markdown_literal(row["decision"].get("basis", "legacy/unverified")))
            if row["uncertainty"]:
                lines.append("  - Uncertainty: " + ", ".join(row["uncertainty"]))
            for claim in row["reports"]:
                lines.append("  - [Report](../" + claim["proposal_path"] + "): " + markdown_literal(claim["proposal"]["proposed_value"]) + " — " + claim["effective_status"] + " (source claim)")
            for scope in row["scopes"]:
                lines.append("  - [Scope](../" + scope["path"] + "): " + markdown_literal(scope["description"]) +
                             "; scope status " + scope["scope_status"] + "; work " + markdown_literal(scope.get("work_condition", "Unknown")) +
                             "; integration " + markdown_literal(scope.get("integration", "Unknown")) +
                             "; release " + markdown_literal(scope["release_condition"]) + "; revision " + scope["head"])
                if scope["scope_status_decision_path"]:
                    lines.append("    - [Scope status decision](../" + scope["scope_status_decision_path"] + ")")
                if scope.get("provider_evidence"):
                    ev=scope["provider_evidence"]
                    lines.append("    - [Provider integration/release evidence](../observations/runs/" + ev["observation_id"] + ".json): " + scope["provider_evidence_status"] + " (ancestry and current tag targets, not a release decision)")
                for blocker in scope.get("blockers", []):
                    label = "Current scope recorded blocker" if scope["scope_status"] == "current" else "Earlier or unresolved scope recorded blocker (reconcile)"
                    if scope["scope_status"] != "current":
                        label += " — not a current assignment; consult evidence and later authorized context"
                    lines.append("    - " + label + ": " + markdown_literal(blocker))
                if scope.get("next_context"):
                    label = "Current scope next context" if scope["scope_status"] == "current" else "Earlier or unresolved scope next context"
                    lines.append("    - " + label + ": " + markdown_literal(scope["next_context"]))
                for relation in scope.get("relationships", []):
                    lines.append("    - Recorded " + relation["kind"] + ": [branch](../branches/records/" + relation["branch_id"] + ".json)")
            if row["historical_scopes"]:
                lines.append("  - Historical scope records (not current assignments):")
                for scope in row["historical_scopes"]:
                    lines.append("    - [Scope](../" + scope["path"] + "): " + markdown_literal(scope["description"]) +
                                 "; " + scope["scope_status"] + "; revision " + scope["head"] +
                                 (" · [Status decision](../" + scope["scope_status_decision_path"] + ")" if scope["scope_status_decision_path"] else ""))
        if not view[group]:
            lines.append("None recorded.")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def check_workspace_views(state, source_head, as_of, stored_index, stored_markdown,
                          stale_after_seconds=604800):
    current = workspace_view(state, source_head, as_of, stale_after_seconds)
    result = {"integrity": "invalid", "coverage": current["coverage"],
              "freshness": current["freshness"], "regeneration_required": True}
    if stored_index is None or stored_markdown is None:
        result["integrity"] = "missing"
        return result
    if type(stored_index) is not dict or type(stored_markdown) is not str:
        return result
    try:
        if instant(stored_index.get("generated_at")) > instant(as_of):
            return result
        if stored_index.get("source_head") != source_head or stored_index.get("canonical_digest") != current["canonical_digest"]:
            result["integrity"] = "outdated"
            return result
        if stored_index.get("view_version") == 1:
            result["integrity"] = "outdated"
            return result
        expected = workspace_view(state, source_head, stored_index["generated_at"], stale_after_seconds)
        if json_text(stored_index) != json_text(expected) or stored_markdown != render_workspace(expected):
            return result
    except (TypeError, ValueError, OverflowError):
        return result
    result["integrity"] = "valid"
    result["regeneration_required"] = any(expected[k] != current[k] for k in ("freshness", "participating", "not_participating", "unresolved"))
    return result

def generate_views(state, source_head, generated_at):
    library = repository_library(state, source_head, generated_at)
    workspace = _workspace_projection(state, library)
    return {"views/branch-index.json": json_text(library),
            "views/workspace-index.json": json_text(workspace),
            "views/REPOSITORY-OVERVIEW.md": render_repository_library(library),
            "views/WORKSPACE.md": render_workspace(workspace)}

def prepare_files(state, source_head, generated_at):
    """Serialize an atomic candidate; never write or delete any files or refs."""
    views = generate_views(state, source_head, generated_at)
    return {**{p: json_text(v) for p, v in state.items()}, **views}

# Exact consumer tree allowlist; development records and workflows never ship.
PACKAGE_PATHS = frozenset(("README.md", "AGENTS.md", "LICENSE", "tools/README.md", "tools/arch_core.py", "tools/arch_storage.py")) | SCHEMA_PATHS
LICENSE_BLOB = "90abd0e6c64a135f42451762337a397bf27f4862"

def git_blob_sha(text):
    data = text.encode("utf-8")
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()

def prepare_installation(provider_id, repository, default_branch, default_head,
                         source_revision, snapshot, package_files, source_blobs, recorded_at):
    """Stage a fresh consumer tree without creating a ref or claiming installation.

    Source content and source_blobs must be obtained from the independently pinned
    distribution commit by the authorized caller. A source digest alone is not
    proof of authority or source provenance. The consumer default head is only
    the bootstrap parent; no A.R.C.H head exists until publication.
    """
    require(sha(default_head), "expected consumer default head required")
    require(isinstance(snapshot, dict) and snapshot.get("coverage") == "complete"
            and isinstance(snapshot.get("pages"), int) and not isinstance(snapshot["pages"], bool)
            and snapshot["pages"] > 0 and snapshot.get("limitations") == []
            and isinstance(snapshot.get("refs"), dict), "complete inventory required")
    for name, tip in snapshot["refs"].items():
        branch_name(name); require(sha(tip), "malformed ref")
        folded = name.casefold()
        require(folded != "a.r.c.h" and not folded.startswith("a.r.c.h/"), "canonical branch collision")
    require(snapshot["refs"].get(default_branch) == default_head, "default head drift")
    require(isinstance(package_files, dict) and isinstance(source_blobs, dict)
            and set(package_files) == PACKAGE_PATHS and set(source_blobs) == PACKAGE_PATHS,
            "unexpected or missing distribution files")
    for path, content in package_files.items():
        require(isinstance(content, str) and sha(source_blobs[path])
                and git_blob_sha(content) == source_blobs[path], "distribution digest mismatch")
    require(source_blobs["LICENSE"] == LICENSE_BLOB, "unexpected license")
    require(all(package_files[p] == content for p, content in schema_documents().items()), "schema package mismatch")
    state = initial_state(provider_id, repository, default_branch, source_revision, recorded_at)
    # Bootstrap does not invent the not-yet-created system ref or an observation
    # receipt tied to a nonexistent A.R.C.H head. Observe after verified readback.
    return {"expected_parent": default_head, "target_branch": "A.R.C.H",
            "files": {**package_files, **prepare_files(state, default_head, recorded_at)}}
