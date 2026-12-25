#!/usr/bin/env python3
"""Offline poly-strict policy verifier for Ornith-Agent.

Validates repository hygiene, privacy/secret exclusions, client profile
schemas, cross-file context/endpoint agreement, launcher guardrails, and
GitHub Actions pinning using only the Python 3.12 standard library.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LOOPBACK_ORIGIN = "http://127.0.0.1:11434"
EXPECTED_BASE_MODEL = "ornith-1.5:9b"
EXPECTED_LOCAL_ALIAS = "ornith-local:9b"
EXPECTED_HERMES_ALIAS = "ornith-hermes:9b"

FORBIDDEN_NAME_PATTERNS = (
    re.compile(r"(^|/)\.env(\..+)?$"),
    re.compile(r"\.log$"),
    re.compile(r"\.jsonl$"),
    re.compile(r"(^|/)cache-.*\.json$"),
    re.compile(r"\.local\."),
    re.compile(r"(^|/)sessions/"),
    re.compile(r"\.(gguf|bin|safetensors|pt|pth|ckpt)$"),
)

PRIVATE_CONTENT_PATTERNS = (
    ("windows_user_path", re.compile(r"C:\\Users\\(?!<REDACTED>)", re.IGNORECASE)),
    ("macos_user_path", re.compile(r"/Users/(?!<REDACTED>)[A-Za-z0-9._-]+/")),
    ("ollama_home_path", re.compile(r"\\\.ollama\\|/\.(?:ollama)/", re.IGNORECASE)),
    ("github_token", re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("openai_like_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)


class PolicyError(Exception):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise PolicyError(message)


def parse_simple_yaml(text: str) -> dict:
    """Parse the constrained two-to-three level YAML subset used in profiles/config.yaml."""
    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]

    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        require("\t" not in raw[:indent], f"config.yaml:{lineno}: tabs are forbidden")
        require(indent % 2 == 0, f"config.yaml:{lineno}: odd indentation ({indent})")
        require(":" in stripped, f"config.yaml:{lineno}: expected key: value")

        key, value_part = stripped.split(":", 1)
        key = key.strip()
        value_str = value_part.strip()

        while stack and indent <= stack[-1][0]:
            stack.pop()
        require(bool(stack), f"config.yaml:{lineno}: invalid indentation")
        parent = stack[-1][1]
        require(key not in parent, f"config.yaml:{lineno}: duplicate key '{key}'")

        if value_str == "":
            node: dict = {}
            parent[key] = node
            stack.append((indent, node))
        elif value_str == "[]":
            parent[key] = []
        elif value_str.startswith("[") and value_str.endswith("]"):
            inner = value_str[1:-1].strip()
            parent[key] = [item.strip() for item in inner.split(",") if item.strip()]
        elif value_str in ("true", "false"):
            parent[key] = value_str == "true"
        elif re.fullmatch(r"-?\d+", value_str):
            parent[key] = int(value_str)
        elif re.fullmatch(r"-?\d+\.\d+", value_str):
            parent[key] = float(value_str)
        else:
            parent[key] = value_str.strip("'\"")

    return root


def tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def check_repo_hygiene() -> None:
    files = tracked_files()
    for rel in files:
        if rel == ".env.example":
            continue
        for pat in FORBIDDEN_NAME_PATTERNS:
            require(not pat.search(rel), f"Forbidden tracked file: {rel}")

        # Skip this script's own pattern definitions.
        if rel == "scripts/check_policy.py":
            continue

        path = ROOT / rel
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for label, pat in PRIVATE_CONTENT_PATTERNS:
            match = pat.search(content)
            require(match is None, f"Potential secret/path leak ({label}) in {rel}")


def check_ornith_ps1() -> dict[str, int]:
    text = (ROOT / "Ornith.ps1").read_text(encoding="utf-8")
    require(
        f"$endpoint = '{LOOPBACK_ORIGIN}/api'" in text,
        "Ornith.ps1 must pin endpoint to loopback 127.0.0.1:11434/api",
    )
    require(
        f"$base = '{EXPECTED_BASE_MODEL}'" in text,
        f"Ornith.ps1 must use base model {EXPECTED_BASE_MODEL}",
    )

    m_local = re.search(r"'ornith-local:9b'\s*=\s*(\d+)", text)
    m_hermes = re.search(r"'ornith-hermes:9b'\s*=\s*(\d+)", text)
    require(m_local is not None and m_hermes is not None, "Ornith.ps1 missing alias context definitions")
    return {
        EXPECTED_LOCAL_ALIAS: int(m_local.group(1)),
        EXPECTED_HERMES_ALIAS: int(m_hermes.group(1)),
    }


def check_codex_profiles(expected_ctx: int) -> None:
    catalog = json.loads((ROOT / "profiles" / "models.json").read_text(encoding="utf-8"))
    models = catalog.get("models")
    require(isinstance(models, list) and len(models) == 1, "models.json must define exactly one lean model entry")
    entry = models[0]
    require(entry.get("slug") == EXPECTED_LOCAL_ALIAS, "models.json slug mismatch")
    require(entry.get("context_window") == expected_ctx, "models.json context_window != Ornith.ps1")
    require(entry.get("input_modalities") == ["text"], "models.json must restrict input_modalities to text")
    require(entry.get("supports_parallel_tool_calls") is False, "models.json must disable parallel tool calls")
    trunc = entry.get("truncation_policy", {})
    require(isinstance(trunc.get("limit"), int) and 0 < trunc["limit"] <= 8192, "models.json truncation limit out of range")

    with (ROOT / "profiles" / "config.toml").open("rb") as f:
        cfg = tomllib.load(f)

    require(cfg.get("model") == EXPECTED_LOCAL_ALIAS, "config.toml model mismatch")
    require(cfg.get("model_provider") == "ornith", "config.toml model_provider must be 'ornith'")
    require(cfg.get("model_catalog_json") == "models.json", "config.toml must reference models.json")
    require(cfg.get("model_context_window") == expected_ctx, "config.toml model_context_window != Ornith.ps1")

    compact = cfg.get("model_auto_compact_token_limit")
    require(isinstance(compact, int) and 0 < compact < expected_ctx, "config.toml compact limit must be below context window")

    tool_limit = cfg.get("tool_output_token_limit")
    require(isinstance(tool_limit, int) and 0 < tool_limit <= 2048, "config.toml tool_output_token_limit must be <= 2048")
    require(cfg.get("web_search") == "disabled", "config.toml must disable web_search")
    require(cfg.get("sandbox_mode") == "workspace-write", "config.toml must keep workspace-write sandbox")
    require(cfg.get("approval_policy") == "on-request", "config.toml must require on-request approval")

    provider = cfg.get("model_providers", {}).get("ornith", {})
    require(provider.get("base_url") == f"{LOOPBACK_ORIGIN}/v1", "config.toml provider must use loopback /v1")
    require(provider.get("supports_websockets") is False, "config.toml must disable websockets")

    features = cfg.get("features", {})
    for flag in ("apps", "plugins", "hooks", "memories", "goals", "multi_agent_v2", "js_repl", "daemon_auto_start"):
        require(features.get(flag) is False, f"config.toml [features].{flag} must be false")

    require(cfg.get("agents", {}).get("enabled") is False, "config.toml [agents].enabled must be false")
    require(cfg.get("windows", {}).get("sandbox") == "unelevated", "config.toml [windows].sandbox must be unelevated")


def check_hermes_profile(expected_ctx: int) -> None:
    cfg = parse_simple_yaml((ROOT / "profiles" / "config.yaml").read_text(encoding="utf-8"))
    model = cfg.get("model", {})
    require(model.get("provider") == "custom", "config.yaml model.provider must be custom")
    require(model.get("default") == EXPECTED_HERMES_ALIAS, "config.yaml model.default mismatch")
    require(model.get("base_url") == f"{LOOPBACK_ORIGIN}/v1", "config.yaml must use loopback /v1")
    require(model.get("context_length") == expected_ctx, "config.yaml context_length != Ornith.ps1")
    require(model.get("ollama_num_ctx") == expected_ctx, "config.yaml ollama_num_ctx != Ornith.ps1")

    require(cfg.get("plugins", {}).get("enabled") == [], "config.yaml plugins.enabled must be empty")
    skills = cfg.get("skills", {})
    require(skills.get("auto_load") == [], "config.yaml skills.auto_load must be empty")
    require(skills.get("external_dirs") == [], "config.yaml skills.external_dirs must be empty")
    require(skills.get("project_discovery") is False, "config.yaml skills.project_discovery must be false")

    comp = cfg.get("compression", {})
    require(comp.get("enabled") is True, "config.yaml compression.enabled must be true")
    threshold = comp.get("threshold_tokens")
    require(isinstance(threshold, int) and 0 < threshold < expected_ctx, "config.yaml compression threshold out of bounds")

    aux = cfg.get("auxiliary", {}).get("compression", {})
    require(aux.get("provider") == "main", "config.yaml auxiliary.compression.provider must be 'main' (no cloud fallback)")


def check_launchers() -> None:
    codex_cmd = (ROOT / "ornith-codex.cmd").read_text(encoding="utf-8")
    require(r'CODEX_HOME=%LOCALAPPDATA%\Ornith\Codex' in codex_cmd, "ornith-codex.cmd must isolate CODEX_HOME")
    require('if not exist "%CODEX_HOME%\\config.toml"' in codex_cmd, "ornith-codex.cmd must verify config.toml")
    require('if not exist "%CODEX_HOME%\\models.json"' in codex_cmd, "ornith-codex.cmd must verify models.json")

    claude_cmd = (ROOT / "ornith-claude.cmd").read_text(encoding="utf-8")
    require(r'CLAUDE_CONFIG_DIR=%LOCALAPPDATA%\Ornith\Claude' in claude_cmd, "ornith-claude.cmd must isolate CLAUDE_CONFIG_DIR")
    require(f"ANTHROPIC_BASE_URL={LOOPBACK_ORIGIN}" in claude_cmd, "ornith-claude.cmd must pin loopback URL")
    require('ANTHROPIC_API_KEY="' in claude_cmd, "ornith-claude.cmd must clear ANTHROPIC_API_KEY")
    require("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1" in claude_cmd, "ornith-claude.cmd must disable nonessential traffic")

    m_out = re.search(r"CLAUDE_CODE_MAX_OUTPUT_TOKENS=(\d+)", claude_cmd)
    require(m_out is not None and 0 < int(m_out.group(1)) <= 4096, "ornith-claude.cmd must cap output tokens <= 4096")
    m_win = re.search(r"CLAUDE_CODE_AUTO_COMPACT_WINDOW=(\d+)", claude_cmd)
    m_pct = re.search(r"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=(\d+)", claude_cmd)
    require(m_win is not None and m_pct is not None, "ornith-claude.cmd must set auto-compact window and pct override")
    compact_trigger = (int(m_win.group(1)) * int(m_pct.group(1))) // 100
    require(
        compact_trigger + int(m_out.group(1)) < 16384,
        "ornith-claude.cmd compact trigger + max output must stay strictly below 16384",
    )
    require("--bare" in claude_cmd, "ornith-claude.cmd must pass --bare")
    require("--strict-mcp-config" in claude_cmd, "ornith-claude.cmd must pass --strict-mcp-config")
    require(f"--model {EXPECTED_LOCAL_ALIAS}" in claude_cmd, "ornith-claude.cmd must pin local alias")
    require("--tools " in claude_cmd, "ornith-claude.cmd must pass an explicit tool allowlist")

    codex_sh = (ROOT / "ornith-codex.sh").read_text(encoding="utf-8")
    require("CODEX_HOME=" in codex_sh, "ornith-codex.sh must isolate CODEX_HOME")
    require("config.toml" in codex_sh and "models.json" in codex_sh, "ornith-codex.sh must verify profile files")

    claude_sh = (ROOT / "ornith-claude.sh").read_text(encoding="utf-8")
    require(f'ANTHROPIC_BASE_URL="{LOOPBACK_ORIGIN}"' in claude_sh, "ornith-claude.sh must pin loopback URL")
    require('ANTHROPIC_API_KEY=""' in claude_sh, "ornith-claude.sh must clear ANTHROPIC_API_KEY")
    require("--bare" in claude_sh and "--strict-mcp-config" in claude_sh, "ornith-claude.sh must stay lean")
    require('CLAUDE_CODE_MAX_OUTPUT_TOKENS="4096"' in claude_sh, "ornith-claude.sh must cap output tokens at 4096")


def check_workflows() -> None:
    wf_dir = ROOT / ".github" / "workflows"
    workflows = sorted(wf_dir.glob("*.yml"))
    require(bool(workflows), "No GitHub Actions workflows found")
    for wf in workflows:
        text = wf.read_text(encoding="utf-8")
        require("contents: read" in text, f"{wf.name}: must declare read-only contents permission")
        for match in re.finditer(r"uses:\s*([^\s@]+)@([^\s#]+)", text):
            action, ref = match.group(1), match.group(2)
            require(
                re.fullmatch(r"[0-9a-f]{40}", ref) is not None,
                f"{wf.name}: action {action}@{ref} must be pinned to a full 40-char commit SHA",
            )
        require("persist-credentials: false" in text, f"{wf.name}: checkout must set persist-credentials: false")


def check_tools_budget_policy() -> None:
    tools_dir = ROOT / "tools"
    require(tools_dir.is_dir(), "tools/ directory missing")
    registry_text = (tools_dir / "registry.py").read_text(encoding="utf-8")
    m_frac = re.search(r"BUDGET_FRACTION\s*=\s*([0-9.]+)", registry_text)
    require(m_frac is not None, "tools/registry.py must define BUDGET_FRACTION")
    require(0.0 < float(m_frac.group(1)) <= 0.25, "BUDGET_FRACTION must stay <= 0.25")
    forbidden_imports = re.compile(
        r"^\s*(?:import|from)\s+(urllib|http|socket|requests|subprocess|shutil|ctypes|multiprocessing)\b",
        re.MULTILINE,
    )
    forbidden_calls = re.compile(r"\b(eval|exec|__import__|os\.system|os\.popen)\s*\(")
    for py_file in sorted(tools_dir.glob("*.py")):
        content = py_file.read_text(encoding="utf-8")
        require(
            forbidden_imports.search(content) is None,
            f"{py_file.name}: network/execution imports are forbidden in offline tools/",
        )
        require(
            forbidden_calls.search(content) is None,
            f"{py_file.name}: dynamic execution calls are forbidden in offline tools/",
        )


def check_compaction_guard_policy() -> None:
    guard_path = ROOT / "tools" / "compaction_guard.py"
    require(guard_path.is_file(), "tools/compaction_guard.py missing")
    text = guard_path.read_text(encoding="utf-8")
    require(
        'ENFORCEMENT_MODE = "offline_simulation_only"' in text,
        "tools/compaction_guard.py must declare ENFORCEMENT_MODE = 'offline_simulation_only'",
    )
    m_attempts = re.search(r"MAX_COMPACTION_ATTEMPTS\s*=\s*(\d+)", text)
    require(m_attempts is not None and 1 <= int(m_attempts.group(1)) <= 2, "MAX_COMPACTION_ATTEMPTS must be 1..2")
    m_elapsed = re.search(r"MAX_ELAPSED_SECONDS\s*=\s*([0-9.]+)", text)
    require(m_elapsed is not None and 0.0 < float(m_elapsed.group(1)) <= 120.0, "MAX_ELAPSED_SECONDS must be <= 120")


def main() -> int:
    try:
        check_repo_hygiene()
        contexts = check_ornith_ps1()
        check_codex_profiles(contexts[EXPECTED_LOCAL_ALIAS])
        check_hermes_profile(contexts[EXPECTED_HERMES_ALIAS])
        check_launchers()
        check_workflows()
        check_tools_budget_policy()
        check_compaction_guard_policy()
    except PolicyError as exc:
        print(f"POLICY CHECK FAILED: {exc}", file=sys.stderr)
        return 1

    print("Poly-strict policy checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
