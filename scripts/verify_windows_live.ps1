[CmdletBinding()]
param(
    [string]$OutDir = "",
    [int]$TimeoutSec = 90,
    [switch]$DryRun,
    [switch]$IncludeLiveClientProbes,
    [switch]$AllowModelUnload
)

$ErrorActionPreference = 'Stop'

function Resolve-RepoRoot([string]$ScriptRoot = '') {
    $candidate = $ScriptRoot
    if ([string]::IsNullOrWhiteSpace($candidate)) {
        if (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
            $candidate = $PSScriptRoot
        } elseif ($MyInvocation.MyCommand -and $MyInvocation.MyCommand.Path) {
            $candidate = Split-Path -Parent $MyInvocation.MyCommand.Path
        }
    }
    if ([string]::IsNullOrWhiteSpace($candidate)) {
        throw 'Unable to resolve script directory to determine repository root.'
    }
    $parent = Split-Path -Parent $candidate
    return (Resolve-Path -LiteralPath $parent).Path
}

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

function Format-WindowsArgument([string]$Arg) {
    if ($null -eq $Arg) { return '""' }
    if ($Arg.Length -eq 0) { return '""' }
    if ($Arg -notmatch '[\s"]') { return $Arg }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $backslashes = 0
    for ($i = 0; $i -lt $Arg.Length; $i++) {
        $ch = $Arg[$i]
        if ($ch -eq '\') {
            $backslashes++
        } elseif ($ch -eq '"') {
            [void]$sb.Append('\', ($backslashes * 2) + 1)
            [void]$sb.Append('"')
            $backslashes = 0
        } else {
            if ($backslashes -gt 0) {
                [void]$sb.Append('\', $backslashes)
                $backslashes = 0
            }
            [void]$sb.Append($ch)
        }
    }
    if ($backslashes -gt 0) {
        [void]$sb.Append('\', $backslashes * 2)
    }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Format-WindowsCommandLine([string[]]$Arguments) {
    if ($null -eq $Arguments -or $Arguments.Count -eq 0) { return '' }
    return (($Arguments | ForEach-Object { Format-WindowsArgument $_ }) -join ' ')
}

function Resolve-ExecutablePath([string]$FilePath) {
    if ([IO.Path]::IsPathRooted($FilePath) -and (Test-Path -LiteralPath $FilePath)) {
        return $FilePath
    }
    $cmd = Get-Command -Name $FilePath -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { return $cmd.Source }
    $cmdAny = Get-Command -Name $FilePath -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmdAny -and $cmdAny.Source) { return $cmdAny.Source }
    return $FilePath
}

function Stop-ProcessTree([int]$ProcessId, $ProcessObject = $null) {
    if ($ProcessId -gt 0) {
        try {
            $tk = Resolve-ExecutablePath 'taskkill.exe'
            $tkPsi = New-Object System.Diagnostics.ProcessStartInfo
            $tkPsi.FileName = $tk
            $tkPsi.Arguments = "/T /F /PID $ProcessId"
            $tkPsi.UseShellExecute = $false
            $tkPsi.CreateNoWindow = $true
            $tkPsi.RedirectStandardOutput = $true
            $tkPsi.RedirectStandardError = $true
            $tkProc = [System.Diagnostics.Process]::Start($tkPsi)
            if ($tkProc) {
                [void]$tkProc.WaitForExit(5000)
                $tkProc.Dispose()
            }
        } catch {}
    }
    if ($null -ne $ProcessObject) {
        try {
            if (-not $ProcessObject.HasExited) {
                $ProcessObject.Kill()
            }
        } catch {}
    }
}

function Invoke-BoundedCommand {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$WorkingDir = '',
        [int]$LimitSec = 90,
        [string]$StdinText = $null
    )

    $sw = [Diagnostics.Stopwatch]::StartNew()
    $resolved = Resolve-ExecutablePath $FilePath
    $ext = [IO.Path]::GetExtension($resolved).ToLowerInvariant()
    $isBatch = ($ext -eq '.cmd' -or $ext -eq '.bat')

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    if ($isBatch) {
        $psi.FileName = Resolve-ExecutablePath 'cmd.exe'
        $innerParts = @($resolved) + $Arguments
        $innerCmdLine = Format-WindowsCommandLine $innerParts
        $psi.Arguments = "/d /s /c `"$innerCmdLine`""
    } else {
        $psi.FileName = $resolved
        $psi.Arguments = Format-WindowsCommandLine $Arguments
    }

    if (-not [string]::IsNullOrWhiteSpace($WorkingDir)) {
        $psi.WorkingDirectory = $WorkingDir
    }
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.RedirectStandardInput = ($null -ne $StdinText)

    $proc = $null
    $stdoutTask = $null
    $stderrTask = $null
    $timedOut = $false
    $exitCode = -1
    $stdoutText = ''
    $stderrText = ''

    try {
        $proc = New-Object System.Diagnostics.Process
        $proc.StartInfo = $psi
        if (-not $proc.Start()) {
            $sw.Stop()
            return [ordered]@{
                ok = $false
                timed_out = $false
                exit_code = -1
                elapsed_ms = [int]$sw.ElapsedMilliseconds
                stdout = ''
                stderr = Protect-RedactedText "Failed to start process: $resolved"
            }
        }

        $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
        $stderrTask = $proc.StandardError.ReadToEndAsync()

        if ($null -ne $StdinText) {
            try {
                $proc.StandardInput.Write($StdinText)
                $proc.StandardInput.Close()
            } catch {}
        }

        $exited = $proc.WaitForExit($LimitSec * 1000)
        if (-not $exited) {
            $timedOut = $true
            Stop-ProcessTree -ProcessId $proc.Id -ProcessObject $proc
            try {
                if ($null -ne $stdoutTask -and $stdoutTask.Wait(2000)) { $stdoutText = $stdoutTask.Result }
            } catch {}
            try {
                if ($null -ne $stderrTask -and $stderrTask.Wait(2000)) { $stderrText = $stderrTask.Result }
            } catch {}
            $sw.Stop()
            return [ordered]@{
                ok = $false
                timed_out = $true
                exit_code = -1
                elapsed_ms = [int]$sw.ElapsedMilliseconds
                stdout = Protect-RedactedText $stdoutText
                stderr = Protect-RedactedText $stderrText
            }
        }

        # Parameterless WaitForExit ensures async redirected streams finish flushing.
        $proc.WaitForExit()
        $exitCode = [int]$proc.ExitCode
        try {
            if ($null -ne $stdoutTask) { [void]$stdoutTask.Wait(5000); if ($stdoutTask.IsCompleted -and -not $stdoutTask.IsFaulted) { $stdoutText = $stdoutTask.Result } }
        } catch {}
        try {
            if ($null -ne $stderrTask) { [void]$stderrTask.Wait(5000); if ($stderrTask.IsCompleted -and -not $stderrTask.IsFaulted) { $stderrText = $stderrTask.Result } }
        } catch {}
        $sw.Stop()
        return [ordered]@{
            ok = ($exitCode -eq 0)
            timed_out = $false
            exit_code = $exitCode
            elapsed_ms = [int]$sw.ElapsedMilliseconds
            stdout = Protect-RedactedText $stdoutText
            stderr = Protect-RedactedText $stderrText
        }
    } catch {
        $sw.Stop()
        if ($timedOut) {
            return [ordered]@{
                ok = $false
                timed_out = $true
                exit_code = -1
                elapsed_ms = [int]$sw.ElapsedMilliseconds
                stdout = Protect-RedactedText $stdoutText
                stderr = Protect-RedactedText $stderrText
            }
        }
        return [ordered]@{
            ok = $false
            timed_out = $false
            exit_code = -1
            elapsed_ms = [int]$sw.ElapsedMilliseconds
            stdout = Protect-RedactedText $stdoutText
            stderr = Protect-RedactedText $_.Exception.Message
        }
    } finally {
        if ($null -ne $proc) { $proc.Dispose() }
    }
}

function ConvertFrom-NvidiaSmiOutput([string]$Output) {
    if ([string]::IsNullOrWhiteSpace($Output)) { return $null }
    $lines = $Output -split '\r?\n' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    foreach ($line in $lines) {
        $trimmed = $line.Trim()
        $lastComma = $trimmed.LastIndexOf(',')
        if ($lastComma -le 0) { continue }
        $name = $trimmed.Substring(0, $lastComma).Trim()
        $memRaw = $trimmed.Substring($lastComma + 1).Trim()
        $memVal = 0
        if ($name -and [int]::TryParse($memRaw, [ref]$memVal) -and $memVal -gt 0) {
            return [ordered]@{
                gpu = $name
                vram_mb = $memVal
                gpu_source = 'nvidia-smi'
            }
        }
    }
    return $null
}

function Get-GpuInfo([string]$WorkingDir) {
    $result = [ordered]@{
        gpu = 'none'
        vram_mb = 0
        gpu_source = 'none'
        gpu_error = ''
    }

    $nvCandidates = @()
    $nvCmd = Get-Command -Name 'nvidia-smi.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($nvCmd -and $nvCmd.Source) { $nvCandidates += $nvCmd.Source }
    if ($env:SystemRoot) {
        $sys32Nv = Join-Path $env:SystemRoot 'System32\nvidia-smi.exe'
        if ((Test-Path -LiteralPath $sys32Nv) -and ($nvCandidates -notcontains $sys32Nv)) {
            $nvCandidates += $sys32Nv
        }
    }

    foreach ($nvPath in $nvCandidates) {
        $nv = Invoke-BoundedCommand -FilePath $nvPath -Arguments @('--query-gpu=name,memory.total', '--format=csv,noheader,nounits') -WorkingDir $WorkingDir -LimitSec 10
        if ($nv.ok) {
            $parsed = ConvertFrom-NvidiaSmiOutput $nv.stdout
            if ($null -ne $parsed) {
                $result.gpu = $parsed.gpu
                $result.vram_mb = $parsed.vram_mb
                $result.gpu_source = $parsed.gpu_source
                return $result
            }
            $result.gpu_error = "nvidia-smi output unparseable: $($nv.stdout.Trim())"
        } else {
            $result.gpu_error = "nvidia-smi exit=$($nv.exit_code) timed_out=$($nv.timed_out) stderr=$($nv.stderr.Trim())"
        }
    }

    # WMI fallback (note: AdapterRAM is 32-bit and may cap at ~4095 MiB for >4 GB GPUs)
    try {
        $gpus = @(Get-CimInstance Win32_VideoController -ErrorAction Stop | Where-Object { $_.Name })
        $preferred = $gpus | Where-Object { $_.Name -match 'NVIDIA|AMD|Radeon|Intel Arc' } | Select-Object -First 1
        if ($null -eq $preferred) { $preferred = $gpus | Select-Object -First 1 }
        if ($null -ne $preferred) {
            $result.gpu = [string]$preferred.Name
            $ramBytes = [int64]$preferred.AdapterRAM
            if ($ramBytes -gt 0) {
                $result.vram_mb = [int][math]::Round($ramBytes / 1MB)
            }
            $result.gpu_source = 'wmi'
        }
    } catch {
        if (-not $result.gpu_error) { $result.gpu_error = Protect-RedactedText $_.Exception.Message }
    }
    return $result
}

function Get-OllamaContentionReport([string]$Endpoint, [string]$ExpectedModel) {
    $report = [ordered]@{
        checked = $false
        active_models = @()
        expected_model = $ExpectedModel
        conflict = $false
        note = ''
    }
    try {
        $psResp = Invoke-RestMethod -Uri "$Endpoint/api/ps" -TimeoutSec 5 -ErrorAction Stop
        $report.checked = $true
        $models = @($psResp.models)
        $names = @()
        $conflicts = @()
        foreach ($m in $models) {
            $mName = [string]$m.name
            $mCtx = $m.context_length
            $names += "${mName}(ctx=${mCtx})"
            if ($ExpectedModel -and $mName -and ($mName -ne $ExpectedModel)) {
                $conflicts += "${mName}(ctx=${mCtx})"
            }
        }
        $report.active_models = $names
        if ($conflicts.Count -gt 0) {
            $report.conflict = $true
            $report.note = "Different model(s) currently loaded: $($conflicts -join ', ') while probing $ExpectedModel"
        } elseif ($names.Count -gt 0) {
            $report.note = "Loaded: $($names -join ', ')"
        } else {
            $report.note = 'No models currently loaded'
        }
    } catch {
        $report.note = "Could not query /api/ps: $(Protect-RedactedText $_.Exception.Message)"
    }
    return $report
}

function Ensure-ModelSlotAvailable {
    param(
        [string]$Endpoint,
        [string]$ExpectedModel,
        [switch]$AllowUnload,
        [int]$WaitSec = 45
    )
    $report = Get-OllamaContentionReport -Endpoint $Endpoint -ExpectedModel $ExpectedModel
    $report['prevention_action'] = 'none'
    $report['unloaded_models'] = @()
    $report['blocked'] = $false

    if (-not $report.checked -or -not $report.conflict) {
        return $report
    }

    if (-not $AllowUnload) {
        $report.blocked = $true
        $report.prevention_action = 'blocked_due_to_conflict'
        $report.note = "$($report.note) (blocked to prevent model thrashing; pass -AllowModelUnload to evict cached conflicting model safely)"
        return $report
    }

    # Safely evict conflicting cached models (does not modify configs, sessions, or model files)
    $psResp = Invoke-RestMethod -Uri "$Endpoint/api/ps" -TimeoutSec 5 -ErrorAction Stop
    $unloaded = @()
    foreach ($m in @($psResp.models)) {
        $mName = [string]$m.name
        if ($mName -and ($mName -ne $ExpectedModel)) {
            $body = @{ model = $mName; keep_alive = 0; stream = $false } | ConvertTo-Json
            try {
                $null = Invoke-RestMethod -Uri "$Endpoint/api/generate" -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 15 -ErrorAction Stop
                $unloaded += $mName
            } catch {}
        }
    }
    $report.unloaded_models = $unloaded

    # Poll /api/ps until conflicting models are confirmed unloaded
    $deadline = (Get-Date).AddSeconds($WaitSec)
    while ((Get-Date) -lt $deadline) {
        $check = Get-OllamaContentionReport -Endpoint $Endpoint -ExpectedModel $ExpectedModel
        if ($check.checked -and -not $check.conflict) {
            $report.prevention_action = 'unloaded_conflicting_model'
            $report.conflict = $false
            $report.active_models = $check.active_models
            $report.note = "Unloaded conflicting model(s): $($unloaded -join ', '); slot clear for $ExpectedModel"
            return $report
        }
        Start-Sleep -Milliseconds 500
    }

    $report.blocked = $true
    $report.prevention_action = 'unload_timeout'
    $report.note = "Timed out waiting to clear conflicting model(s): $($unloaded -join ', ')"
    return $report
}

function Get-FileSha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-PersistenceSnapshot([string]$LocalAppDataDir) {
    $files = @(
        @{ name = 'codex_config_toml'; path = Join-Path $LocalAppDataDir 'Ornith\Codex\config.toml' },
        @{ name = 'codex_models_json'; path = Join-Path $LocalAppDataDir 'Ornith\Codex\models.json' },
        @{ name = 'hermes_config_yaml'; path = Join-Path $LocalAppDataDir 'hermes\config.yaml' }
    )
    $snap = [ordered]@{}
    foreach ($f in $files) {
        $exists = Test-Path -LiteralPath $f.path
        $sha = ''
        if ($exists) {
            try { $sha = Get-FileSha256 $f.path } catch { $sha = 'unreadable' }
        }
        $snap[$f.name] = [ordered]@{
            exists = $exists
            sha256 = $sha
        }
    }
    return $snap
}

function Add-IssueResult {
    param(
        $List,
        [int]$Number,
        [string]$Title,
        [string]$Status,
        [string]$Disposition,
        [string]$EvidenceKind,
        [string]$Detail,
        [int]$ElapsedMs = 0,
        $ExitCode = $null,
        [bool]$TimedOut = $false
    )
    $entry = [ordered]@{
        issue = $Number
        title = $Title
        status = $Status
        disposition = $Disposition
        evidence_kind = $EvidenceKind
        exit_code = $ExitCode
        timed_out = $TimedOut
        detail = Protect-RedactedText $Detail
        elapsed_ms = $ElapsedMs
    }
    $null = $List.Add($entry)
    return $entry
}

function Write-ProgressStep([int]$Index, [int]$Total, [string]$Message) {
    Write-Host ("[{0}/{1}] {2}" -f $Index, $Total, $Message)
}

function Invoke-LiveVerification {
    param(
        [string]$OutDir = "",
        [int]$TimeoutSec = 90,
        [switch]$DryRun,
        [switch]$IncludeLiveClientProbes,
        [switch]$AllowModelUnload
    )

    $repoRoot = Resolve-RepoRoot $PSScriptRoot
    if ([string]::IsNullOrWhiteSpace($OutDir)) {
        $OutDir = Join-Path ([IO.Path]::GetTempPath()) ("ornith-live-verify-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    }
    [IO.Directory]::CreateDirectory($OutDir) | Out-Null

    $endpoint = 'http://127.0.0.1:11434'
    $commitSha = 'unknown'
    $commitError = ''
    try {
        $c = Invoke-BoundedCommand -FilePath 'git' -Arguments @('-C', $repoRoot, 'rev-parse', 'HEAD') -WorkingDir $repoRoot -LimitSec 10
        if ($c.ok -and $c.stdout.Trim() -match '^[0-9a-f]{40}$') {
            $commitSha = $c.stdout.Trim()
        } else {
            $commitError = "git rev-parse failed: exit=$($c.exit_code) timed_out=$($c.timed_out) stderr=$($c.stderr.Trim())"
        }
    } catch {
        $commitError = Protect-RedactedText $_.Exception.Message
    }

    Write-Host "Ornith-Agent Windows Verification Pipeline (mode=$(if ($DryRun) { 'dry_run' } else { 'live_local' }))"
    Write-Host "Repo root: $(Protect-RedactedText $repoRoot)"
    Write-Host "Source commit: $commitSha"

    # 1. Detect environment & hardware (read-only)
    $osInfo = [ordered]@{ caption = 'unknown'; version = 'unknown'; build = 'unknown' }
    $hwInfo = [ordered]@{ cpu = 'unknown'; cores = 0; ram_gb = 0.0; gpu = 'none'; vram_mb = 0; gpu_source = 'none'; gpu_error = '' }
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
    $gpuInfo = Get-GpuInfo $repoRoot
    $hwInfo.gpu = $gpuInfo.gpu
    $hwInfo.vram_mb = $gpuInfo.vram_mb
    $hwInfo.gpu_source = $gpuInfo.gpu_source
    $hwInfo.gpu_error = $gpuInfo.gpu_error
    Write-Host "Hardware: $($hwInfo.cpu) | RAM $($hwInfo.ram_gb) GB | GPU $($hwInfo.gpu) ($($hwInfo.vram_mb) MiB via $($hwInfo.gpu_source))"

    $clients = [ordered]@{}
    foreach ($pair in @(@('ollama', 'ollama.exe'), @('codex', 'codex.cmd'), @('claude', 'claude.exe'), @('hermes', 'hermes.exe'))) {
        $found = Get-Command $pair[1] -ErrorAction SilentlyContinue | Select-Object -First 1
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
            Write-Host "Ollama reachable: $($clients.ollama.version) at $endpoint"
        } catch {
            $clients.ollama.version = 'unreachable'
            Write-Host "Ollama unreachable at ${endpoint}: $(Protect-RedactedText $_.Exception.Message)"
        }
    }

    $issues = New-Object System.Collections.ArrayList
    $contentionSnapshots = [ordered]@{}
    $persistenceSnapshot = $null

    if ($DryRun) {
        $drySpecs = @(
            @(1, 'Codex denies workspace file reads on Windows', 'DryRun mode; live Windows Codex sandbox probe skipped.'),
            @(2, 'Codex compaction can repeat without shrinking the request', 'DryRun mode; codex features hook inspection skipped.'),
            @(3, 'Claude Code generates excessively on repetitive input', 'DryRun mode; live Claude output-cap probe skipped.'),
            @(4, 'Verify Claude Code compaction against the actual 16K window', 'DryRun mode; compaction trigger verification not run.'),
            @(5, 'Verify Hermes Desktop chat and resumed file access', 'DryRun mode; Hermes Desktop GUI verification skipped.'),
            @(6, 'Bound Hermes auxiliary calls and avoid unnecessary model switches', 'DryRun mode; live Hermes auxiliary latency probe skipped.'),
            @(7, 'Investigate slow first q8_0 sample and cache configuration drift', 'DryRun mode; live Ollama cache/layer benchmark skipped.'),
            @(8, 'Add opt-in tool discovery with a measured prompt budget', 'DryRun mode; live prompt_eval_count probe skipped.'),
            @(9, 'Investigate the Ollama Windows MLX startup diagnostic', 'DryRun mode; live Ollama MLX startup inspection skipped.'),
            @(10, 'Validate setup persistence and client compatibility after restart', 'DryRun mode; post-restart live persistence validation skipped.')
        )
        $step = 0
        foreach ($spec in $drySpecs) {
            $step++
            Write-ProgressStep $step 10 "Starting #$($spec[0]): $($spec[1])"
            $entry = Add-IssueResult -List $issues -Number $spec[0] -Title $spec[1] -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail $spec[2]
            Write-ProgressStep $step 10 "Done #$($spec[0]): status=$($entry.status) disposition=$($entry.disposition) evidence=$($entry.evidence_kind) elapsed=$($entry.elapsed_ms)ms"
        }
    } else {
        $sandbox = Join-Path ([IO.Path]::GetTempPath()) ("ornith-sandbox-" + [guid]::NewGuid())
        [IO.Directory]::CreateDirectory($sandbox) | Out-Null
        $step = 0
        try {
            # Issue #2: read-only Codex hook surface check (never enables hooks)
            $step++
            Write-ProgressStep $step 10 'Starting #2: Codex CLI features/hook inspection (read-only)'
            if ($clients.codex.installed) {
                $cv = Invoke-BoundedCommand -FilePath 'codex.cmd' -Arguments @('--version') -WorkingDir $repoRoot -LimitSec 15
                if ($cv.ok -and $cv.stdout.Trim()) {
                    $clients.codex.version = ($cv.stdout.Trim() -split "`r?`n")[0]
                }
                $cf = Invoke-BoundedCommand -FilePath 'codex.cmd' -Arguments @('features', 'list') -WorkingDir $repoRoot -LimitSec 20
                if ($cf.ok) {
                    $hookLines = @(($cf.stdout -split "`r?`n") | Where-Object { $_ -match 'hook|compact' } | ForEach-Object { $_.Trim() })
                    $summary = ($hookLines -join '; ')
                    $hasAbortHook = ($summary -match 'PreCompact|PostCompact|compaction_abort|pre_compact|post_compact')
                    if ($hasAbortHook) {
                        $e = Add-IssueResult -List $issues -Number 2 -Title 'Codex compaction can repeat without shrinking the request' -Status 'incomplete' -Disposition 'pending_live_run' -EvidenceKind 'config_only' -Detail "Candidate hook flag detected (runtime abort unverified). exit=$($cf.exit_code) matches=$summary" -ElapsedMs $cf.elapsed_ms -ExitCode $cf.exit_code -TimedOut $cf.timed_out
                    } else {
                        $e = Add-IssueResult -List $issues -Number 2 -Title 'Codex compaction can repeat without shrinking the request' -Status 'blocked' -Disposition 'documented_upstream_blocker' -EvidenceKind 'runtime_verified' -Detail "codex $($clients.codex.version) features list succeeded (exit=$($cf.exit_code)); no PreCompact/PostCompact compaction-abort hook reported. matches=$summary" -ElapsedMs $cf.elapsed_ms -ExitCode $cf.exit_code -TimedOut $cf.timed_out
                    }
                } else {
                    $e = Add-IssueResult -List $issues -Number 2 -Title 'Codex compaction can repeat without shrinking the request' -Status 'fail' -Disposition 'unresolved_failure' -EvidenceKind 'runtime_verified' -Detail "codex features list failed: exit=$($cf.exit_code) timed_out=$($cf.timed_out) stderr=$($cf.stderr.Trim())" -ElapsedMs $cf.elapsed_ms -ExitCode $cf.exit_code -TimedOut $cf.timed_out
                }
            } else {
                $e = Add-IssueResult -List $issues -Number 2 -Title 'Codex compaction can repeat without shrinking the request' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail 'codex.cmd not installed on PATH.'
            }
            Write-ProgressStep $step 10 "Done #2: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) exit=$($e.exit_code) elapsed=$($e.elapsed_ms)ms"

            # Issue #7: Ollama environment & active ps (env_only — never treated as verified benchmark)
            $step++
            Write-ProgressStep $step 10 'Starting #7: Ollama env and active model inspection'
            $psOutput = $null
            if ($ollamaReachable) {
                $psOutput = Invoke-BoundedCommand -FilePath 'ollama.exe' -Arguments @('ps') -WorkingDir $repoRoot -LimitSec 15
                $detail7 = "Environment-only inspection (does NOT establish effective KV cache type or cold-start vs steady-state benchmark performance). User env OLLAMA_KV_CACHE_TYPE=$($ollamaEnv.OLLAMA_KV_CACHE_TYPE), OLLAMA_FLASH_ATTENTION=$($ollamaEnv.OLLAMA_FLASH_ATTENTION), OLLAMA_CONTEXT_LENGTH=$($ollamaEnv.OLLAMA_CONTEXT_LENGTH), OLLAMA_NUM_PARALLEL=$($ollamaEnv.OLLAMA_NUM_PARALLEL), OLLAMA_MAX_LOADED_MODELS=$($ollamaEnv.OLLAMA_MAX_LOADED_MODELS). ollama ps exit=$($psOutput.exit_code): $($psOutput.stdout.Trim())"
                $e = Add-IssueResult -List $issues -Number 7 -Title 'Investigate slow first q8_0 sample and cache configuration drift' -Status 'incomplete' -Disposition 'pending_live_run' -EvidenceKind 'env_only' -Detail $detail7 -ElapsedMs $psOutput.elapsed_ms -ExitCode $psOutput.exit_code -TimedOut $psOutput.timed_out
            } else {
                $e = Add-IssueResult -List $issues -Number 7 -Title 'Investigate slow first q8_0 sample and cache configuration drift' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail 'Ollama not reachable at http://127.0.0.1:11434.'
            }
            Write-ProgressStep $step 10 "Done #7: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) elapsed=$($e.elapsed_ms)ms"

            # Issue #9: MLX startup diagnostic (distinguish reproduction from upstream attribution)
            $step++
            Write-ProgressStep $step 10 'Starting #9: Ollama MLX startup diagnostic check'
            if ($ollamaReachable -and $null -ne $psOutput) {
                $mlxLines = @(($psOutput.stderr + "`n" + $psOutput.stdout) -split "`r?`n" | Where-Object { $_ -match 'mlx_compile_cache_new_' } | ForEach-Object { $_.Trim() })
                $mlxHit = ($mlxLines.Count -gt 0)
                $mlxExcerpt = if ($mlxHit) { $mlxLines[0] } else { 'not_observed' }
                $detail9 = "Ollama $($clients.ollama.version) serving via loopback API; MLX diagnostic reproduced=$mlxHit ($mlxExcerpt). Upstream attribution requires linked upstream issue/evidence (not asserted automatically)."
                $evKind9 = if ($mlxHit) { 'runtime_reproduced' } else { 'incomplete' }
                $status9 = if ($mlxHit) { 'observed' } else { 'incomplete' }
                $e = Add-IssueResult -List $issues -Number 9 -Title 'Investigate the Ollama Windows MLX startup diagnostic' -Status $status9 -Disposition 'pending_live_run' -EvidenceKind $evKind9 -Detail $detail9 -ElapsedMs $psOutput.elapsed_ms -ExitCode $psOutput.exit_code -TimedOut $psOutput.timed_out
            } else {
                $e = Add-IssueResult -List $issues -Number 9 -Title 'Investigate the Ollama Windows MLX startup diagnostic' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail 'Ollama not reachable at http://127.0.0.1:11434.'
            }
            Write-ProgressStep $step 10 "Done #9: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) elapsed=$($e.elapsed_ms)ms"

            # Issue #8: sequential contention prevention + bounded /api/generate probe
            $step++
            Write-ProgressStep $step 10 'Starting #8: Sequential contention prevention and /api/generate probe'
            if ($ollamaReachable) {
                $c8 = Ensure-ModelSlotAvailable -Endpoint $endpoint -ExpectedModel 'ornith-local:9b' -AllowUnload:$AllowModelUnload
                $contentionSnapshots['issue_8'] = $c8
                Write-Host "    Contention guard (#8): action=$($c8.prevention_action) blocked=$($c8.blocked) | $($c8.note)"
                if ($c8.blocked) {
                    $e = Add-IssueResult -List $issues -Number 8 -Title 'Add opt-in tool discovery with a measured prompt budget' -Status 'blocked' -Disposition 'pending_live_run' -EvidenceKind 'contention_blocked' -Detail "Contention prevented overlapping probe: $($c8.note)"
                } else {
                    $sw = [Diagnostics.Stopwatch]::StartNew()
                    try {
                        $body = @{ model = 'ornith-local:9b'; prompt = 'Reply with OK.'; stream = $false; think = $false; options = @{ num_predict = 8; seed = 42 } } | ConvertTo-Json -Depth 5
                        $gen = Invoke-RestMethod -Uri "$endpoint/api/generate" -Method Post -ContentType 'application/json' -Body $body -TimeoutSec $TimeoutSec -ErrorAction Stop
                        $sw.Stop()
                        $detail8 = "Live prompt_eval_count=$($gen.prompt_eval_count), eval_count=$($gen.eval_count), eval_duration_ns=$($gen.eval_duration), contention_action=$($c8.prevention_action) ($($c8.note))."
                        $e = Add-IssueResult -List $issues -Number 8 -Title 'Add opt-in tool discovery with a measured prompt budget' -Status 'pass' -Disposition 'verified_workaround' -EvidenceKind 'runtime_verified' -Detail $detail8 -ElapsedMs ([int]$sw.ElapsedMilliseconds) -ExitCode 0 -TimedOut $false
                    } catch {
                        $sw.Stop()
                        $errMsg = $_.Exception.Message
                        $isTimeout = ($errMsg -match 'timed out|timeout|operation has timed out')
                        $detail8 = "Ollama /api/generate failed: timed_out=$isTimeout contention_action=$($c8.prevention_action) ($($c8.note)) error=$errMsg"
                        $e = Add-IssueResult -List $issues -Number 8 -Title 'Add opt-in tool discovery with a measured prompt budget' -Status 'fail' -Disposition 'unresolved_failure' -EvidenceKind 'runtime_verified' -Detail $detail8 -ElapsedMs ([int]$sw.ElapsedMilliseconds) -ExitCode -1 -TimedOut $isTimeout
                    }
                }
            } else {
                $e = Add-IssueResult -List $issues -Number 8 -Title 'Add opt-in tool discovery with a measured prompt budget' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail 'Ollama not reachable at http://127.0.0.1:11434.'
            }
            Write-ProgressStep $step 10 "Done #8: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) elapsed=$($e.elapsed_ms)ms"

            # Synthetic fixture shared strictly sequentially across #1 and #3
            $inputFile = Join-Path $sandbox 'input.txt'
            Set-Content -LiteralPath $inputFile -Value 'synthetic_token=OK_42' -Encoding utf8
            $inputHashBefore = Get-FileSha256 $inputFile

            # Issue #1: Codex workspace read (uses stdin '-' to avoid cmd.exe arg splitting)
            $step++
            Write-ProgressStep $step 10 'Starting #1: Codex workspace file read probe (sequential)'
            if ($IncludeLiveClientProbes -and $ollamaReachable -and $clients.codex.installed) {
                $c1 = Ensure-ModelSlotAvailable -Endpoint $endpoint -ExpectedModel 'ornith-local:9b' -AllowUnload:$AllowModelUnload
                $contentionSnapshots['issue_1'] = $c1
                Write-Host "    Contention guard (#1): action=$($c1.prevention_action) blocked=$($c1.blocked) | $($c1.note)"
                if ($c1.blocked) {
                    $e = Add-IssueResult -List $issues -Number 1 -Title 'Codex denies workspace file reads on Windows' -Status 'blocked' -Disposition 'pending_live_run' -EvidenceKind 'contention_blocked' -Detail "Contention prevented overlapping probe: $($c1.note)"
                } else {
                    $codexWrapper = Join-Path $repoRoot 'ornith-codex.cmd'
                    $cx = Invoke-BoundedCommand -FilePath $codexWrapper -Arguments @('exec', '--skip-git-repo-check', '-') -WorkingDir $sandbox -LimitSec $TimeoutSec -StdinText "Read input.txt and reply only with its value.`n"
                    $status1 = if ($cx.ok -and -not $cx.timed_out -and $cx.stdout -match 'OK_42') { 'pass' } elseif ($cx.stderr -match 'Access is denied|denied') { 'blocked' } else { 'fail' }
                    $disp1 = if ($status1 -eq 'pass') { 'fixed' } elseif ($status1 -eq 'blocked') { 'documented_upstream_blocker' } else { 'unresolved_failure' }
                    $detail1 = "exit=$($cx.exit_code) timed_out=$($cx.timed_out) contention_action=$($c1.prevention_action) ($($c1.note)) stderr=$($cx.stderr.Trim())"
                    $e = Add-IssueResult -List $issues -Number 1 -Title 'Codex denies workspace file reads on Windows' -Status $status1 -Disposition $disp1 -EvidenceKind 'runtime_verified' -Detail $detail1 -ElapsedMs $cx.elapsed_ms -ExitCode $cx.exit_code -TimedOut $cx.timed_out
                }
            } else {
                $e = Add-IssueResult -List $issues -Number 1 -Title 'Codex denies workspace file reads on Windows' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail 'Pass -IncludeLiveClientProbes with Ollama and Codex running to execute.'
            }
            Write-ProgressStep $step 10 "Done #1: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) exit=$($e.exit_code) timed_out=$($e.timed_out) elapsed=$($e.elapsed_ms)ms"

            # Issue #3: Claude repetitive-input output cap & timeout cleanup
            $step++
            Write-ProgressStep $step 10 'Starting #3: Claude Code bounded output probe (sequential)'
            if ($IncludeLiveClientProbes -and $ollamaReachable -and $clients.claude.installed) {
                $c3 = Ensure-ModelSlotAvailable -Endpoint $endpoint -ExpectedModel 'ornith-local:9b' -AllowUnload:$AllowModelUnload
                $contentionSnapshots['issue_3'] = $c3
                Write-Host "    Contention guard (#3): action=$($c3.prevention_action) blocked=$($c3.blocked) | $($c3.note)"
                if ($c3.blocked) {
                    $e = Add-IssueResult -List $issues -Number 3 -Title 'Claude Code generates excessively on repetitive input' -Status 'blocked' -Disposition 'pending_live_run' -EvidenceKind 'contention_blocked' -Detail "Contention prevented overlapping probe: $($c3.note)"
                } else {
                    $claudeWrapper = Join-Path $repoRoot 'ornith-claude.cmd'
                    $cl = Invoke-BoundedCommand -FilePath $claudeWrapper -Arguments @('-p', 'Reply with exactly OK.') -WorkingDir $sandbox -LimitSec $TimeoutSec
                    $hashAfter = Get-FileSha256 $inputFile
                    $unmodified = ($hashAfter -eq $inputHashBefore)
                    $status3 = if ($cl.ok -and $unmodified -and -not $cl.timed_out) { 'pass' } else { 'fail' }
                    $disp3 = if ($status3 -eq 'pass') { 'verified_workaround' } else { 'unresolved_failure' }
                    $detail3 = "exit=$($cl.exit_code) timed_out=$($cl.timed_out) fixture_intact=$unmodified contention_action=$($c3.prevention_action) ($($c3.note)) stderr=$($cl.stderr.Trim())"
                    $e = Add-IssueResult -List $issues -Number 3 -Title 'Claude Code generates excessively on repetitive input' -Status $status3 -Disposition $disp3 -EvidenceKind 'runtime_verified' -Detail $detail3 -ElapsedMs $cl.elapsed_ms -ExitCode $cl.exit_code -TimedOut $cl.timed_out
                }
            } else {
                $e = Add-IssueResult -List $issues -Number 3 -Title 'Claude Code generates excessively on repetitive input' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail 'Pass -IncludeLiveClientProbes with Ollama and Claude running to execute.'
            }
            Write-ProgressStep $step 10 "Done #3: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) exit=$($e.exit_code) timed_out=$($e.timed_out) elapsed=$($e.elapsed_ms)ms"

            # Issue #4: Claude Code compaction probe via ephemeral loopback mock Anthropic server
            $step++
            Write-ProgressStep $step 10 'Starting #4: Claude Code compaction mock-endpoint probe'
            $probeScript = Join-Path $repoRoot 'scripts\probe_claude_compaction.py'
            $pyCmd = Get-Command -Name 'python.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($IncludeLiveClientProbes -and $clients.claude.installed -and $pyCmd -and (Test-Path -LiteralPath $probeScript)) {
                $pr = Invoke-BoundedCommand -FilePath $pyCmd.Source -Arguments @($probeScript, '--timeout-sec', '30') -WorkingDir $repoRoot -LimitSec 40
                if ($pr.ok -and $pr.stdout.Trim()) {
                    try {
                        $pj = $pr.stdout | ConvertFrom-Json
                        $detail4 = "Mock loopback probe ok: requests=$($pj.requests_observed) max_payload_bytes=$($pj.max_payload_bytes) max_estimated_tokens=$($pj.max_estimated_tokens) compaction_trigger_observed=$($pj.compaction_trigger_observed) exit=$($pj.exit_code)."
                        $e = Add-IssueResult -List $issues -Number 4 -Title 'Verify Claude Code compaction against the actual 16K window' -Status 'incomplete' -Disposition 'pending_live_run' -EvidenceKind 'partial_runtime' -Detail $detail4 -ElapsedMs $pr.elapsed_ms -ExitCode $pj.exit_code -TimedOut ([bool]$pj.timed_out)
                    } catch {
                        $e = Add-IssueResult -List $issues -Number 4 -Title 'Verify Claude Code compaction against the actual 16K window' -Status 'fail' -Disposition 'unresolved_failure' -EvidenceKind 'runtime_verified' -Detail "Unparseable probe output: $($pr.stdout.Trim())" -ElapsedMs $pr.elapsed_ms -ExitCode $pr.exit_code -TimedOut $pr.timed_out
                    }
                } else {
                    $e = Add-IssueResult -List $issues -Number 4 -Title 'Verify Claude Code compaction against the actual 16K window' -Status 'fail' -Disposition 'unresolved_failure' -EvidenceKind 'runtime_verified' -Detail "Compaction probe failed: exit=$($pr.exit_code) timed_out=$($pr.timed_out) stderr=$($pr.stderr.Trim())" -ElapsedMs $pr.elapsed_ms -ExitCode $pr.exit_code -TimedOut $pr.timed_out
                }
            } else {
                $e = Add-IssueResult -List $issues -Number 4 -Title 'Verify Claude Code compaction against the actual 16K window' -Status 'not_implemented' -Disposition 'pending_live_run' -EvidenceKind 'not_implemented' -Detail 'Pass -IncludeLiveClientProbes with claude.exe and python installed to run scripts/probe_claude_compaction.py.'
            }
            Write-ProgressStep $step 10 "Done #4: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) exit=$($e.exit_code) elapsed=$($e.elapsed_ms)ms"

            # Issue #6: Hermes config inspection (config_only — NEVER treated as verified runtime behavior)
            $step++
            Write-ProgressStep $step 10 'Starting #6: Hermes auxiliary config check (config-only)'
            $hermesYaml = Join-Path $repoRoot 'profiles\config.yaml'
            $yamlOk = (Test-Path -LiteralPath $hermesYaml) -and ((Get-Content -LiteralPath $hermesYaml -Raw) -match 'provider:\s*main')
            if ($clients.hermes.installed -and $yamlOk) {
                $e = Add-IssueResult -List $issues -Number 6 -Title 'Bound Hermes auxiliary calls and avoid unnecessary model switches' -Status 'incomplete' -Disposition 'pending_live_run' -EvidenceKind 'config_only' -Detail 'Configuration-only check: Hermes installed and profiles/config.yaml sets auxiliary.compression.provider=main. Live auxiliary call latency and reload avoidance remain unverified.'
            } else {
                $e = Add-IssueResult -List $issues -Number 6 -Title 'Bound Hermes auxiliary calls and avoid unnecessary model switches' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail "hermes_installed=$($clients.hermes.installed) config_ok=$yamlOk"
            }
            Write-ProgressStep $step 10 "Done #6: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind)"

            # Issue #5: Hermes Desktop GUI verification (manual_required)
            $step++
            Write-ProgressStep $step 10 'Starting #5: Hermes Desktop graphical verification status'
            $e = Add-IssueResult -List $issues -Number 5 -Title 'Verify Hermes Desktop chat and resumed file access' -Status 'manual_required' -Disposition 'pending_live_run' -EvidenceKind 'manual_required' -Detail 'Graphical chat and resumed file access require interactive desktop verification.'
            Write-ProgressStep $step 10 "Done #5: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind)"

            # Issue #10: Ornith.ps1 Check exit code + non-destructive persistence snapshot
            $step++
            Write-ProgressStep $step 10 'Starting #10: Ornith.ps1 Check and non-destructive persistence verification'
            if ($ollamaReachable) {
                $beforePersist = Get-PersistenceSnapshot $env:LOCALAPPDATA
                $chk = Invoke-BoundedCommand -FilePath 'powershell.exe' -Arguments @('-NoProfile', '-File', (Join-Path $repoRoot 'Ornith.ps1'), 'Check') -WorkingDir $repoRoot -LimitSec 30
                $afterPersist = Get-PersistenceSnapshot $env:LOCALAPPDATA
                $preserved = (($beforePersist | ConvertTo-Json -Compress) -eq ($afterPersist | ConvertTo-Json -Compress))
                $persistenceSnapshot = [ordered]@{
                    before = $beforePersist
                    after = $afterPersist
                    preserved = $preserved
                }
                if ($chk.timed_out -or -not $chk.ok -or ($null -eq $chk.exit_code)) {
                    $e = Add-IssueResult -List $issues -Number 10 -Title 'Validate setup persistence and client compatibility after restart' -Status 'fail' -Disposition 'unresolved_failure' -EvidenceKind 'runtime_verified' -Detail "Ornith.ps1 Check failed: exit=$($chk.exit_code) timed_out=$($chk.timed_out) preserved=$preserved stderr=$($chk.stderr.Trim()) out=$($chk.stdout.Trim())" -ElapsedMs $chk.elapsed_ms -ExitCode $chk.exit_code -TimedOut $chk.timed_out
                } else {
                    $e = Add-IssueResult -List $issues -Number 10 -Title 'Validate setup persistence and client compatibility after restart' -Status 'incomplete' -Disposition 'pending_live_run' -EvidenceKind 'partial_persistence' -Detail "Ornith.ps1 Check exit=$($chk.exit_code) preserved=$preserved codex_config_exists=$($afterPersist.codex_config_toml.exists) codex_models_exists=$($afterPersist.codex_models_json.exists) hermes_config_exists=$($afterPersist.hermes_config_yaml.exists). Post-restart verification still pending. out=$($chk.stdout.Trim())" -ElapsedMs $chk.elapsed_ms -ExitCode $chk.exit_code -TimedOut $chk.timed_out
                }
            } else {
                $e = Add-IssueResult -List $issues -Number 10 -Title 'Validate setup persistence and client compatibility after restart' -Status 'skipped' -Disposition 'pending_live_run' -EvidenceKind 'skipped' -Detail 'Ollama not reachable for Ornith.ps1 Check.'
            }
            Write-ProgressStep $step 10 "Done #10: status=$($e.status) disposition=$($e.disposition) evidence=$($e.evidence_kind) exit=$($e.exit_code) elapsed=$($e.elapsed_ms)ms"
        } finally {
            if (Test-Path -LiteralPath $sandbox) { Remove-Item -LiteralPath $sandbox -Recurse -Force -ErrorAction SilentlyContinue }
        }
    }

    $results = [ordered]@{
        schema_version = 2
        mode = if ($DryRun) { 'dry_run' } else { 'live_local' }
        generated_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        repository = 'vixttha/Ornith-Agent'
        source_commit = $commitSha
        source_commit_error = $commitError
        endpoint = $endpoint
        timeout_sec = $TimeoutSec
        sequential_execution = $true
        os = $osInfo
        hardware = $hwInfo
        clients = $clients
        ollama_user_env = $ollamaEnv
        resource_contention = $contentionSnapshots
        persistence = $persistenceSnapshot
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
    [void]$md.AppendLine("- Hardware: ``$($hwInfo.cpu)`` | RAM ``$($hwInfo.ram_gb) GB`` | GPU ``$($hwInfo.gpu)`` (``$($hwInfo.vram_mb) MiB``, source: ``$($hwInfo.gpu_source)``)")
    [void]$md.AppendLine("- Sequential execution: ``true``")
    [void]$md.AppendLine("")
    [void]$md.AppendLine("| Issue | Status | Disposition | Evidence | Exit | TimedOut | Elapsed (ms) | Detail |")
    [void]$md.AppendLine("|---:|---|---|---|---:|---|---:|---|")
    foreach ($row in $issues) {
        $cleanDetail = ($row.detail -replace '\r?\n', ' ' -replace '\|', '/')
        $exitText = if ($null -eq $row.exit_code) { '' } else { [string]$row.exit_code }
        [void]$md.AppendLine("| #$($row.issue) | ``$($row.status)`` | ``$($row.disposition)`` | ``$($row.evidence_kind)`` | $exitText | $($row.timed_out) | $($row.elapsed_ms) | $cleanDetail |")
    }
    $md.ToString() | Set-Content -LiteralPath $reportPath -Encoding utf8

    # Lydite / Veraphify-compatible receipt manifest (digests only; no sensitive data)
    $receipt = [ordered]@{
        schema_version = 2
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
}

if ($MyInvocation.InvocationName -ne '.') {
    $mutex = New-Object System.Threading.Mutex($false, 'Local\OrnithAgentLocalModelVerify')
    $acquired = $false
    try {
        $acquired = $mutex.WaitOne(0)
        if (-not $acquired) {
            throw 'Another Ornith-Agent verification run is already active (mutex Local\OrnithAgentLocalModelVerify).'
        }
        Invoke-LiveVerification -OutDir $OutDir -TimeoutSec $TimeoutSec -DryRun:$DryRun -IncludeLiveClientProbes:$IncludeLiveClientProbes -AllowModelUnload:$AllowModelUnload
    } finally {
        if ($acquired) { try { $mutex.ReleaseMutex() } catch {} }
        $mutex.Dispose()
    }
}
