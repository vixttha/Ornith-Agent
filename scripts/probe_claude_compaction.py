#!/usr/bin/env python3
"""Bounded loopback mock Anthropic probe for Claude Code compaction (#4).

Uses only Python stdlib, binds exclusively to 127.0.0.1:0, uses a disposable
temporary CLAUDE_CONFIG_DIR (never touches user profiles or sessions), and
records the exact payload sizes observed from `claude.exe --bare`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def _build_handler(records: list[dict], lock: threading.Lock, filler_chars: int):
    class MockAnthropicHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                payload = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:
                payload = {}

            messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
            tools = payload.get("tools") if isinstance(payload.get("tools"), list) else []
            est_tokens = max(1, len(raw) // 4)
            is_compact = any(
                "summarize" in str(m.get("content", "")).lower() or "compact" in str(m.get("content", "")).lower()
                for m in messages
                if isinstance(m, dict)
            )
            with lock:
                idx = len(records) + 1
                records.append({
                    "request_index": idx,
                    "path": self.path,
                    "payload_bytes": len(raw),
                    "estimated_tokens": est_tokens,
                    "message_count": len(messages),
                    "tool_count": len(tools),
                    "compaction_hint": is_compact,
                    "model": payload.get("model"),
                })

            reply_text = "OK"
            if filler_chars > 0 and idx == 1:
                reply_text = "OK " + ("alpha beta gamma delta " * max(1, filler_chars // 23))[:filler_chars]

            body = json.dumps({
                "id": f"msg_mock_{idx}",
                "type": "message",
                "role": "assistant",
                "model": payload.get("model") or "ornith-local:9b",
                "content": [{"type": "text", "text": reply_text}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {
                    "input_tokens": est_tokens,
                    "output_tokens": max(1, len(reply_text) // 4),
                },
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return MockAnthropicHandler


def run_probe(timeout_sec: int = 30, filler_chars: int = 0) -> dict:
    claude = shutil.which("claude.exe") or shutil.which("claude")
    if not claude:
        return {
            "ok": False,
            "reason": "claude_not_found",
            "exit_code": None,
            "timed_out": False,
            "requests_observed": 0,
            "max_payload_bytes": 0,
            "max_estimated_tokens": 0,
            "compaction_trigger_observed": False,
            "records": [],
        }

    records: list[dict] = []
    lock = threading.Lock()
    server = HTTPServer(("127.0.0.1", 0), _build_handler(records, lock, filler_chars))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    start = time.monotonic()
    timed_out = False
    exit_code: int | None = None
    stderr_text = ""
    try:
        with tempfile.TemporaryDirectory(prefix="ornith-compact-probe-") as tmpdir:
            env = os.environ.copy()
            env["CLAUDE_CONFIG_DIR"] = str(Path(tmpdir) / "claude")
            env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{port}"
            env["ANTHROPIC_AUTH_TOKEN"] = "ollama"
            env["ANTHROPIC_API_KEY"] = ""
            env["ANTHROPIC_MODEL"] = "ornith-local:9b"
            env["ANTHROPIC_SMALL_FAST_MODEL"] = "ornith-local:9b"
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = "4096"
            env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "100000"
            env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = "11"
            Path(env["CLAUDE_CONFIG_DIR"]).mkdir(parents=True, exist_ok=True)

            cmd = [
                claude,
                "--bare",
                "--strict-mcp-config",
                "--model", "ornith-local:9b",
                "--tools", "Read,Glob,Grep,Edit,Write,Bash",
                "-p", "Reply with exactly OK.",
            ]
            try:
                res = subprocess.run(
                    cmd,
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                )
                exit_code = res.returncode
                stderr_text = (res.stderr or "")[:500]
            except subprocess.TimeoutExpired:
                timed_out = True
                exit_code = -1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    elapsed_ms = int((time.monotonic() - start) * 1000)
    max_bytes = max((r["payload_bytes"] for r in records), default=0)
    max_tokens = max((r["estimated_tokens"] for r in records), default=0)
    compaction_seen = any(r["compaction_hint"] for r in records)
    return {
        "ok": (not timed_out and exit_code == 0 and len(records) > 0),
        "reason": "ok" if (not timed_out and exit_code == 0 and records) else "probe_incomplete",
        "exit_code": exit_code,
        "timed_out": timed_out,
        "elapsed_ms": elapsed_ms,
        "endpoint": f"http://127.0.0.1:{port}",
        "configured_trigger_tokens": 11000,
        "configured_max_output_tokens": 4096,
        "context_window": 16384,
        "requests_observed": len(records),
        "max_payload_bytes": max_bytes,
        "max_estimated_tokens": max_tokens,
        "compaction_trigger_observed": compaction_seen,
        "stderr": stderr_text,
        "records": records,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bounded mock Anthropic probe for Claude Code compaction (#4).")
    parser.add_argument("--timeout-sec", type=int, default=30)
    parser.add_argument("--filler-chars", type=int, default=0)
    args = parser.parse_args(argv)
    result = run_probe(timeout_sec=args.timeout_sec, filler_chars=args.filler_chars)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
