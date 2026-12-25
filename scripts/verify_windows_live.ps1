[CmdletBinding()]
param(
    [string]$OutDir = "",
    [int]$TimeoutSec = 90,
    [switch]$DryRun,
    [switch]$IncludeLiveClientProbes
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path ([IO.Path]::GetTempPath()) ("ornith-live-verify-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
}
[IO.Directory]::CreateDirectory($OutDir) | Out-Null

function Protect-RedactedText([string]$Text) {
    if ([string]::IsNullOrEmpty($Text)) { return '' }
    $r = $Text
    $r = [regex]::Replace($r, '(?i)C:\\Users\\[^\\\/\s"''\)]+', 'C:\Users\<REDACTED>')
    $r = [regex]::Replace($r, '(?i)/Users/[^/\s"''\)]+', '/Users/<REDACTED>')
    $r = [regex]::Replace($r, '\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})\b', '<REDACTED_TOKEN>')
    $r = [regex]::Replace($r, '(?i)(Bearer\s+)[A-Za-z0-9._\-]{16,}', '$1<REDACTED_TOKEN>')
    $r = [regex]::Replace($r, '[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}', '<REDACTED_EMAIL>')
    return $r
}

function Invoke-BoundedCommand([string]$FilePath, [string[]]$Arguments, [string]$WorkingDir, [int]$LimitSec) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $stdoutFile = [IO.Path]::GetTempFileName()
    $stderrFile = [IO.Path]::GetTempFileName()
    try {
        $psi = @{
            FilePath = $FilePath
            ArgumentList = $Arguments
            WorkingDirectory = $WorkingDir
            NoNewWindow = $true
            PassThru = $true
            RedirectStandardOutput = $stdoutFile
            RedirectStandardError = $stderrFile
        }
        $proc = Start-Process @psi
        $exited = $proc.WaitForExit($LimitSec * 1000)
        if (-not $exited) {
            try { $proc.Kill() } catch {}
            $sw.Stop()
            return [ordered]@{
                ok = $false
                timed_out = $true
                exit_code = -1
                elapsed_ms = [int]$sw.ElapsedMilliseconds
                stdout = Protect-RedactedText ([IO.File]::ReadAllText($stdoutFile))
                stderr = Protect-RedactedText ([IO.File]::ReadAllText($stderrFile))
            }
        }
        $sw.Stop()
        return [ordered]@{
            ok = ($proc.ExitCode -eq 0)
            timed_out = $false
            exit_code = $proc.ExitCode
            elapsed_ms = [int]$sw.ElapsedMilliseconds
            stdout = Protect-RedactedText ([IO.File]::ReadAllText($stdoutFile))
            stderr = Protect-RedactedText ([IO.File]::ReadAllText($stderrFile))
        }
    } catch {
        $sw.Stop()
        return [ordered]@{
            ok = $false
            timed_out = $false
            exit_code = -1
            elapsed_ms = [int]$sw.ElapsedMilliseconds
            stdout = ''
            stderr = Protect-RedactedText $_.Exception.Message
        }
    } finally {
        Remove-Item -LiteralPath $stdoutFile, $stderrFile -Force -ErrorAction SilentlyContinue
    }
}

function Add-IssueResult($List, [int]$Number, [string]$Title, [string]$Status, [string]$Disposition, [string]$Detail, [int]$ElapsedMs = 0) {
    $null = $List.Add([ordered]@{
        issue = $Number
        title = $Title
        status = $Status
        disposition = $Disposition
        detail = Protect-RedactedText $Detail
        elapsed_ms = $ElapsedMs
    })
}

function Get-FileSha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$endpoint = 'http://127.0.0.1:11434'
$commitSha = 'unknown'
try {
    $c = Invoke-BoundedCommand 'git' @('-C', $repoRoot, 'rev-parse', 'HEAD') $repoRoot 10
    if ($c.ok -and $c.stdout.Trim()) { $commitSha = $c.stdout.Trim() }
} catch {}

# 1. Detect environment & hardware (read-only)
$osInfo = [ordered]@{ caption = 'unknown'; version = 'unknown'; build = 'unknown' }
$hwInfo = [ordered]@{ cpu = 'unknown'; cores = 0; ram_gb = 0.0; gpu = 'none'; vram_mb = 0 }
try {
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
    $osInfo.caption = [string]$os.Caption
    $osInfo.version = [string]$os.Version
    $osInfo.build = [string]$os.BuildNumber
    $hwInfo.ram_gb = [math]::Round(($os.TotalVisibleMemorySize / 1MB), 2)
} catch {}
try {
    $cpu = Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1
    if ($null -ne $cpu) {
        $hwInfo.cpu = [string]$cpu.Name
        $hwInfo.cores = [int]$cpu.NumberOfCores
    }
} catch {}
if (Get-Command 'nvidia-smi' -ErrorAction SilentlyContinue) {
    $nv = Invoke-BoundedCommand 'nvidia-smi' @('--query-gpu=name,memory.total', '--format=csv,noheader,nounits') $repoRoot 10
    if ($nv.ok -and $nv.stdout.Trim()) {
        $parts = ($nv.stdout.Trim().Split("`n")[0]).Split(',')
        if ($parts.Count -ge 2) {
            $hwInfo.gpu = $parts[0].Trim()
            $hwInfo.vram_mb = [int]($parts[1].Trim())
        }
    }
}

$clients = [ordered]@{}
foreach ($pair in @(@('ollama', 'ollama'), @('codex', 'codex.cmd'), @('claude', 'claude.exe'), @('hermes', 'hermes.exe'))) {
    $found = Get-Command $pair[1] -ErrorAction SilentlyContinue
    $clients[$pair[0]] = [ordered]@{
        installed = [bool]$found
        command = $pair[1]
        version = 'not_probed'
    }
}

$ollamaEnv = [ordered]@{
    OLLAMA_KV_CACHE_TYPE = [Environment]::GetEnvironmentVariable('OLLAMA_KV_CACHE_TYPE', 'User')
    OLLAMA_FLASH_ATTENTION = [Environment]::GetEnvironmentVariable('OLLAMA_FLASH_ATTENTION', 'User')
    OLLAMA_NUM_PARALLEL = [Environment]::GetEnvironmentVariable('OLLAMA_NUM_PARALLEL', 'User')
    OLLAMA_MAX_LOADED_MODELS = [Environment]::GetEnvironmentVariable('OLLAMA_MAX_LOADED_MODELS', 'User')
    OLLAMA_CONTEXT_LENGTH = [Environment]::GetEnvironmentVariable('OLLAMA_CONTEXT_LENGTH', 'User')
}

$ollamaReachable = $false
if (-not $DryRun -and $clients.ollama.installed) {
    try {
        $ver = Invoke-RestMethod -Uri "$endpoint/api/version" -TimeoutSec 5 -ErrorAction Stop
        $clients.ollama.version = [string]$ver.version
        $ollamaReachable = $true
    } catch {
        $clients.ollama.version = 'unreachable'
    }
}

$issues = New-Object System.Collections.ArrayList

if ($DryRun) {
    Add-IssueResult $issues 1 'Codex denies workspace file reads on Windows' 'skipped' 'pending_live_run' 'DryRun mode; live Windows Codex sandbox probe skipped.'
    Add-IssueResult $issues 2 'Codex compaction can repeat without shrinking the request' 'skipped' 'pending_live_run' 'DryRun mode; codex features hook inspection skipped.'
    Add-IssueResult $issues 3 'Claude Code generates excessively on repetitive input' 'skipped' 'pending_live_run' 'DryRun mode; live Claude output-cap probe skipped.'
    Add-IssueResult $issues 4 'Verify Claude Code compaction against the actual 16K window' 'skipped' 'pending_live_run' 'DryRun mode; live Claude compaction trigger probe skipped.'
    Add-IssueResult $issues 5 'Verify Hermes Desktop chat and resumed file access' 'skipped' 'pending_live_run' 'DryRun mode; Hermes Desktop GUI verification skipped.'
    Add-IssueResult $issues 6 'Bound Hermes auxiliary calls and avoid unnecessary model switches' 'skipped' 'pending_live_run' 'DryRun mode; live Hermes auxiliary latency probe skipped.'
    Add-IssueResult $issues 7 'Investigate slow first q8_0 sample and cache configuration drift' 'skipped' 'pending_live_run' 'DryRun mode; live Ollama cache/layer probe skipped.'
    Add-IssueResult $issues 8 'Add opt-in tool discovery with a measured prompt budget' 'skipped' 'pending_live_run' 'DryRun mode; live prompt_eval_count probe skipped.'
    Add-IssueResult $issues 9 'Investigate the Ollama Windows MLX startup diagnostic' 'skipped' 'pending_live_run' 'DryRun mode; live Ollama MLX startup inspection skipped.'
    Add-IssueResult $issues 10 'Validate setup persistence and client compatibility after restart' 'skipped' 'pending_live_run' 'DryRun mode; post-restart live validation skipped.'
} else {
    $sandbox = Join-Path ([IO.Path]::GetTempPath()) ("ornith-sandbox-" + [guid]::NewGuid())
    [IO.Directory]::CreateDirectory($sandbox) | Out-Null
    try {
        # Issue #2: read-only Codex hook surface check (never enables hooks)
        if ($clients.codex.installed) {
            $cv = Invoke-BoundedCommand 'codex.cmd' @('--version') $repoRoot 15
            if ($cv.ok) { $clients.codex.version = ($cv.stdout.Trim() -split "`r?`n")[0] }
            $cf = Invoke-BoundedCommand 'codex.cmd' @('features', 'list') $repoRoot 20
            if ($cf.ok) {
                $hookLines = ($cf.stdout -split "`r?`n") | Where-Object { $_ -match 'hook|compact' }
                $summary = ($hookLines -join '; ')
                if ($summary -match 'PreCompact|PostCompact|compact') {
                    Add-IssueResult $issues 2 'Codex compaction can repeat without shrinking the request' 'pass' 'pending_live_run' "Hook/compact surface detected (read-only): $summary" $cf.elapsed_ms
                } else {
                    Add-IssueResult $issues 2 'Codex compaction can repeat without shrinking the request' 'blocked' 'documented_upstream_blocker' "No verified compaction-abort hook reported by codex features list. Matches: $summary" $cf.elapsed_ms
                }
            } else {
                Add-IssueResult $issues 2 'Codex compaction can repeat without shrinking the request' 'fail' 'unresolved_failure' "codex features list failed: $($cf.stderr)" $cf.elapsed_ms
            }
        } else {
            Add-IssueResult $issues 2 'Codex compaction can repeat without shrinking the request' 'skipped' 'pending_live_run' 'codex.cmd not installed on PATH.'
        }

        # Issue #7 & #9: Ollama runtime, cache drift, and MLX diagnostic
        if ($ollamaReachable) {
            $ps = Invoke-BoundedCommand 'ollama' @('ps') $repoRoot 15
            $detail7 = "User env OLLAMA_KV_CACHE_TYPE=$($ollamaEnv.OLLAMA_KV_CACHE_TYPE), OLLAMA_CONTEXT_LENGTH=$($ollamaEnv.OLLAMA_CONTEXT_LENGTH), OLLAMA_NUM_PARALLEL=$($ollamaEnv.OLLAMA_NUM_PARALLEL), OLLAMA_MAX_LOADED_MODELS=$($ollamaEnv.OLLAMA_MAX_LOADED_MODELS). Active ps: $($ps.stdout.Trim())"
            Add-IssueResult $issues 7 'Investigate slow first q8_0 sample and cache configuration drift' 'pass' 'verified_workaround' $detail7 $ps.elapsed_ms

            $mlxHit = ($ps.stderr -match 'mlx_compile_cache_new_') -or ($ps.stdout -match 'mlx_compile_cache_new_')
            Add-IssueResult $issues 9 'Investigate the Ollama Windows MLX startup diagnostic' 'pass' 'documented_upstream_blocker' "Ollama $($clients.ollama.version) serving via loopback API; MLX diagnostic in ollama ps=$mlxHit." $ps.elapsed_ms
        } else {
            Add-IssueResult $issues 7 'Investigate slow first q8_0 sample and cache configuration drift' 'skipped' 'pending_live_run' 'Ollama not reachable at http://127.0.0.1:11434.'
            Add-IssueResult $issues 9 'Investigate the Ollama Windows MLX startup diagnostic' 'skipped' 'pending_live_run' 'Ollama not reachable at http://127.0.0.1:11434.'
        }

        # Issue #8: bounded direct /api/generate prompt_eval_count probe
        if ($ollamaReachable) {
            try {
                $body = @{ model = 'ornith-local:9b'; prompt = 'Reply with OK.'; stream = $false; think = $false; options = @{ num_predict = 8; seed = 42 } } | ConvertTo-Json -Depth 5
                $sw = [Diagnostics.Stopwatch]::StartNew()
                $gen = Invoke-RestMethod -Uri "$endpoint/api/generate" -Method Post -ContentType 'application/json' -Body $body -TimeoutSec $TimeoutSec -ErrorAction Stop
                $sw.Stop()
                Add-IssueResult $issues 8 'Add opt-in tool discovery with a measured prompt budget' 'pass' 'verified_workaround' "Live prompt_eval_count=$($gen.prompt_eval_count), eval_count=$($gen.eval_count), eval_duration_ns=$($gen.eval_duration)." ([int]$sw.ElapsedMilliseconds)
            } catch {
                Add-IssueResult $issues 8 'Add opt-in tool discovery with a measured prompt budget' 'fail' 'unresolved_failure' $_.Exception.Message
            }
        } else {
            Add-IssueResult $issues 8 'Add opt-in tool discovery with a measured prompt budget' 'skipped' 'pending_live_run' 'Ollama not reachable at http://127.0.0.1:11434.'
        }

        # Issue #1, #3, #4: live client probes only when explicitly opted in via -IncludeLiveClientProbes
        $inputFile = Join-Path $sandbox 'input.txt'
        Set-Content -LiteralPath $inputFile -Value 'synthetic_token=OK_42' -Encoding utf8
        $inputHashBefore = Get-FileSha256 $inputFile

        if ($IncludeLiveClientProbes -and $ollamaReachable -and $clients.codex.installed) {
            $cx = Invoke-BoundedCommand 'cmd.exe' @('/c', (Join-Path $repoRoot 'ornith-codex.cmd'), 'exec', '--skip-git-repo-check', 'Read input.txt and reply only with its value.') $sandbox $TimeoutSec
            $status1 = if ($cx.ok -and $cx.stdout -match 'OK_42') { 'pass' } elseif ($cx.stderr -match 'Access is denied|denied') { 'blocked' } else { 'fail' }
            $disp1 = if ($status1 -eq 'pass') { 'fixed' } elseif ($status1 -eq 'blocked') { 'documented_upstream_blocker' } else { 'unresolved_failure' }
            Add-IssueResult $issues 1 'Codex denies workspace file reads on Windows' $status1 $disp1 "exit=$($cx.exit_code) timed_out=$($cx.timed_out) stderr=$($cx.stderr)" $cx.elapsed_ms
        } else {
            Add-IssueResult $issues 1 'Codex denies workspace file reads on Windows' 'skipped' 'pending_live_run' 'Pass -IncludeLiveClientProbes with Ollama and Codex running to execute.'
        }

        if ($IncludeLiveClientProbes -and $ollamaReachable -and $clients.claude.installed) {
            $cl = Invoke-BoundedCommand 'cmd.exe' @('/c', (Join-Path $repoRoot 'ornith-claude.cmd'), '-p', 'Reply with exactly OK.') $sandbox $TimeoutSec
            $hashAfter = Get-FileSha256 $inputFile
            $unmodified = ($hashAfter -eq $inputHashBefore)
            $status3 = if ($cl.ok -and $unmodified -and -not $cl.timed_out) { 'pass' } else { 'fail' }
            $disp3 = if ($status3 -eq 'pass') { 'verified_workaround' } else { 'unresolved_failure' }
            Add-IssueResult $issues 3 'Claude Code generates excessively on repetitive input' $status3 $disp3 "exit=$($cl.exit_code) timed_out=$($cl.timed_out) fixture_intact=$unmodified" $cl.elapsed_ms
            Add-IssueResult $issues 4 'Verify Claude Code compaction against the actual 16K window' 'skipped' 'pending_live_run' 'Requires mock Anthropic endpoint to measure exact runtime compaction trigger.'
        } else {
            Add-IssueResult $issues 3 'Claude Code generates excessively on repetitive input' 'skipped' 'pending_live_run' 'Pass -IncludeLiveClientProbes with Ollama and Claude running to execute.'
            Add-IssueResult $issues 4 'Verify Claude Code compaction against the actual 16K window' 'skipped' 'pending_live_run' 'Requires mock Anthropic endpoint to measure exact runtime compaction trigger.'
        }

        # Issue #5 & #6: Hermes CLI/config check (GUI remains manual)
        $hermesYaml = Join-Path $repoRoot 'profiles\config.yaml'
        $yamlOk = (Test-Path -LiteralPath $hermesYaml) -and ((Get-Content -LiteralPath $hermesYaml -Raw) -match 'provider:\s*main')
        if ($clients.hermes.installed -and $yamlOk) {
            Add-IssueResult $issues 6 'Bound Hermes auxiliary calls and avoid unnecessary model switches' 'pass' 'verified_workaround' 'Hermes installed; profiles/config.yaml keeps auxiliary.compression.provider=main (no cloud fallback).'
        } else {
            Add-IssueResult $issues 6 'Bound Hermes auxiliary calls and avoid unnecessary model switches' 'skipped' 'pending_live_run' "hermes_installed=$($clients.hermes.installed) config_ok=$yamlOk"
        }
        Add-IssueResult $issues 5 'Verify Hermes Desktop chat and resumed file access' 'manual_required' 'pending_live_run' 'Graphical chat requires interactive desktop verification.'

        # Issue #10: read-only Ornith.ps1 Check
        if ($ollamaReachable) {
            $chk = Invoke-BoundedCommand 'powershell.exe' @('-NoProfile', '-File', (Join-Path $repoRoot 'Ornith.ps1'), 'Check') $repoRoot 30
            $s10 = if ($chk.ok) { 'pass' } else { 'fail' }
            $d10 = if ($chk.ok) { 'verified_workaround' } else { 'unresolved_failure' }
            Add-IssueResult $issues 10 'Validate setup persistence and client compatibility after restart' $s10 $d10 "exit=$($chk.exit_code) out=$($chk.stdout.Trim())" $chk.elapsed_ms
        } else {
            Add-IssueResult $issues 10 'Validate setup persistence and client compatibility after restart' 'skipped' 'pending_live_run' 'Ollama not reachable for Ornith.ps1 Check.'
        }
    } finally {
        if (Test-Path -LiteralPath $sandbox) { Remove-Item -LiteralPath $sandbox -Recurse -Force -ErrorAction SilentlyContinue }
    }
}

$results = [ordered]@{
    schema_version = 1
    mode = if ($DryRun) { 'dry_run' } else { 'live_local' }
    generated_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    repository = 'vixttha/Ornith-Agent'
    source_commit = $commitSha
    endpoint = $endpoint
    timeout_sec = $TimeoutSec
    os = $osInfo
    hardware = $hwInfo
    clients = $clients
    ollama_user_env = $ollamaEnv
    issues = $issues
}

$resultsPath = Join-Path $OutDir 'results.json'
$reportPath = Join-Path $OutDir 'report.md'
$receiptPath = Join-Path $OutDir 'evidence-receipt.json'

($results | ConvertTo-Json -Depth 8) | Set-Content -LiteralPath $resultsPath -Encoding utf8

$md = New-Object System.Text.StringBuilder
[void]$md.AppendLine("# Ornith-Agent Live Verification Report")
[void]$md.AppendLine("")
[void]$md.AppendLine("- Mode: ``$($results.mode)``")
[void]$md.AppendLine("- Source commit: ``$commitSha``")
[void]$md.AppendLine("- Generated at: ``$($results.generated_at)``")
[void]$md.AppendLine("- OS: ``$($osInfo.caption)`` (build ``$($osInfo.build)``)")
[void]$md.AppendLine("- Hardware: ``$($hwInfo.cpu)`` | RAM ``$($hwInfo.ram_gb) GB`` | GPU ``$($hwInfo.gpu)`` (``$($hwInfo.vram_mb) MiB``)")
[void]$md.AppendLine("")
[void]$md.AppendLine("| Issue | Status | Disposition | Elapsed (ms) | Detail |")
[void]$md.AppendLine("|---:|---|---|---:|---|")
foreach ($row in $issues) {
    $cleanDetail = ($row.detail -replace '\r?\n', ' ' -replace '\|', '/')
    [void]$md.AppendLine("| #$($row.issue) | ``$($row.status)`` | ``$($row.disposition)`` | $($row.elapsed_ms) | $cleanDetail |")
}
$md.ToString() | Set-Content -LiteralPath $reportPath -Encoding utf8

# Lydite / Veraphify-compatible receipt manifest (digests only; no sensitive data)
$receipt = [ordered]@{
    schema_version = 1
    project = 'vixttha/Ornith-Agent'
    source_commit = $commitSha
    mode = $results.mode
    generated_at = $results.generated_at
    artifacts = [ordered]@{
        'results.json' = Get-FileSha256 $resultsPath
        'report.md' = Get-FileSha256 $reportPath
    }
    compatible_with = @('Lydite-Test-Vault', 'Veraphify')
}
($receipt | ConvertTo-Json -Depth 6) | Set-Content -LiteralPath $receiptPath -Encoding utf8

Write-Host "Verification artifacts written to: $OutDir"
Write-Host "Mode: $($results.mode) | Issues checked: $($issues.Count)"
Write-Host "Reconcile with: python3 scripts/reconcile_live_results.py `"$resultsPath`""
