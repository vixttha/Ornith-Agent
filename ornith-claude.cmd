@echo off
setlocal
set "CLAUDE_CONFIG_DIR=%LOCALAPPDATA%\Ornith\Claude"
set "ANTHROPIC_BASE_URL=http://127.0.0.1:11434"
set "ANTHROPIC_AUTH_TOKEN=ollama"
set "ANTHROPIC_API_KEY="
set "ANTHROPIC_MODEL=ornith-local:9b"
set "ANTHROPIC_SMALL_FAST_MODEL=ornith-local:9b"
set "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1"
set "CLAUDE_CODE_MAX_OUTPUT_TOKENS=4096"
set "CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000"
set "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=11"
claude.exe --bare --strict-mcp-config --model ornith-local:9b --tools "Read,Glob,Grep,Edit,Write,Bash" --system-prompt "You are a local coding assistant. Read relevant project instructions first. Inspect only relevant files and small excerpts. Use skills only when needed. Keep tool output short. Verify edits." %*
exit /b %errorlevel%
