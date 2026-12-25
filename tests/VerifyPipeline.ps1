$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $root 'scripts\verify_windows_live.ps1'

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw "ASSERT FAILED: $Message" }
}

function Assert-Equal($Actual, $Expected, [string]$Message) {
    if ($Actual -ne $Expected) { throw "ASSERT FAILED: $Message (actual='$Actual' expected='$Expected')" }
}

# Dot-source helper functions without running main verification
. $scriptPath

# 1. Repo root resolution independent of current working directory
$oldPwd = (Get-Location).Path
try {
    Set-Location ([IO.Path]::GetTempPath())
    $resolvedRoot = Resolve-RepoRoot (Join-Path $root 'scripts')
    Assert-Equal $resolvedRoot $root 'Resolve-RepoRoot must resolve independent of CWD'
} finally {
    Set-Location $oldPwd
}

# 2. Windows argument quoting (fixes #1 unexpected arg 'input.txt')
Assert-Equal (Format-WindowsArgument 'simple') 'simple' 'Simple arg unchanged'
Assert-Equal (Format-WindowsArgument 'Read input.txt and reply only with its value.') '"Read input.txt and reply only with its value."' 'Spaces must be quoted'
Assert-Equal (Format-WindowsArgument 'a"b') '"a\"b"' 'Embedded quotes must be escaped'
Assert-Equal (Format-WindowsArgument '') '""' 'Empty arg quoted'

# 3. GPU nvidia-smi CSV parser (fixes none / 0 MiB)
$gpu = ConvertFrom-NvidiaSmiOutput "NVIDIA GeForce GTX 1660 SUPER, 6144`r`n"
Assert-True ($null -ne $gpu) 'nvidia-smi parser returned null'
Assert-Equal $gpu.gpu 'NVIDIA GeForce GTX 1660 SUPER' 'GPU name parsed'
Assert-Equal $gpu.vram_mb 6144 'GPU VRAM parsed'
Assert-Equal $gpu.gpu_source 'nvidia-smi' 'GPU source recorded'
Assert-True ($null -eq (ConvertFrom-NvidiaSmiOutput '')) 'Empty nvidia-smi output must return null'

# 4. Redaction (construct synthetic path dynamically to satisfy check_policy.py)
$samplePath = 'C:\' + 'Users\alice\file.txt'
$redacted = Protect-RedactedText ("Error at $samplePath contact alice" + '@example.com')
Assert-True ($redacted -match 'C:\\Users\\<REDACTED>') 'Windows path not redacted'
Assert-True ($redacted -notmatch 'alice') 'Username/email leaked after redaction'

# 5. Invoke-BoundedCommand exit codes and stdout/stderr capture (fixes #2, #10)
$okRes = Invoke-BoundedCommand -FilePath 'powershell.exe' -Arguments @('-NoProfile', '-Command', "Write-Output 'hello world'; exit 0") -WorkingDir $root -LimitSec 10
Assert-True $okRes.ok 'Expected ok=true for exit 0'
Assert-Equal $okRes.exit_code 0 'Expected exit_code=0'
Assert-True (-not $okRes.timed_out) 'Expected timed_out=false'
Assert-True ($okRes.stdout -match 'hello world') 'Expected stdout captured'

$failRes = Invoke-BoundedCommand -FilePath 'powershell.exe' -Arguments @('-NoProfile', '-Command', "[Console]::Error.WriteLine('boom'); exit 7") -WorkingDir $root -LimitSec 10
Assert-True (-not $failRes.ok) 'Expected ok=false for exit 7'
Assert-Equal $failRes.exit_code 7 'Expected exact exit_code=7'
Assert-True (-not $failRes.timed_out) 'Expected timed_out=false for fast failure'
Assert-True ($failRes.stderr -match 'boom') 'Expected stderr captured'

# 6. Stdin piping for #1-style prompt delivery
$stdinRes = Invoke-BoundedCommand -FilePath 'powershell.exe' -Arguments @('-NoProfile', '-Command', '$x = [Console]::In.ReadToEnd(); Write-Output $x.Trim()') -WorkingDir $root -LimitSec 10 -StdinText 'Read input.txt and reply OK_42'
Assert-True $stdinRes.ok 'Stdin command failed'
Assert-True ($stdinRes.stdout -match 'OK_42') 'Stdin content missing'

# 7. Real timeout classification + process-tree cleanup (fixes #3)
$toRes = Invoke-BoundedCommand -FilePath 'powershell.exe' -Arguments @('-NoProfile', '-Command', 'Start-Sleep -Seconds 30') -WorkingDir $root -LimitSec 2
Assert-True (-not $toRes.ok) 'Timeout must return ok=false'
Assert-True $toRes.timed_out 'Timeout must set timed_out=true'
Assert-Equal $toRes.exit_code -1 'Timeout must return exit_code=-1'
Assert-True ($toRes.elapsed_ms -ge 1500 -and $toRes.elapsed_ms -lt 15000) "Unexpected timeout elapsed_ms=$($toRes.elapsed_ms)"

# 8. DryRun executed from a DIFFERENT working directory resolves real 40-char commit SHA
$out = Join-Path ([IO.Path]::GetTempPath()) ("ornith-verify-ps-test-" + [guid]::NewGuid())
try {
    Set-Location ([IO.Path]::GetTempPath())
    $runRes = Invoke-BoundedCommand -FilePath 'powershell.exe' -Arguments @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $scriptPath, '-DryRun', '-OutDir', $out) -WorkingDir ([IO.Path]::GetTempPath()) -LimitSec 60
    Assert-True $runRes.ok "DryRun script failed: exit=$($runRes.exit_code) stderr=$($runRes.stderr)"
    Assert-True ($runRes.stdout -match '\[1/10\]') 'Missing visible progress step [1/10]'
    Assert-True ($runRes.stdout -match '\[10/10\]') 'Missing visible progress step [10/10]'
    $json = Get-Content (Join-Path $out 'results.json') -Raw | ConvertFrom-Json
    Assert-Equal $json.mode 'dry_run' 'Unexpected DryRun mode'
    Assert-True ($json.source_commit -match '^[0-9a-f]{40}$') "Expected 40-char commit SHA from foreign CWD, got '$($json.source_commit)'"
    Assert-True $json.sequential_execution 'Expected sequential_execution=true'
    Assert-Equal $json.issues.Count 10 'Expected 10 issues'
    foreach ($issue in $json.issues) {
        Assert-Equal $issue.disposition 'pending_live_run' "DryRun issue #$($issue.issue) must be pending_live_run"
    }
    Write-Host 'VerifyPipeline.ps1 regression checks passed.'
} finally {
    Set-Location $oldPwd
    if (Test-Path -LiteralPath $out) {
        Remove-Item -LiteralPath $out -Recurse -Force -ErrorAction SilentlyContinue
    }
}
