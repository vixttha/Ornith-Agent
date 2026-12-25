@echo off
setlocal
set "CODEX_HOME=%LOCALAPPDATA%\Ornith\Codex"
if not exist "%CODEX_HOME%\config.toml" goto missing
if not exist "%CODEX_HOME%\models.json" goto missing
call codex.cmd %*
exit /b %errorlevel%
:missing
echo Run Ornith.ps1 Setup first. 1>&2
exit /b 1
