[CmdletBinding()]
param(
    [ValidateSet('Check', 'Setup', 'ConfigureHermes')]
    [string]$Action = 'Check'
)

$ErrorActionPreference = 'Stop'
$endpoint = 'http://127.0.0.1:11434/api'
$base = 'ornith-1.5:9b'
$profiles = [ordered]@{'ornith-local:9b' = 16384; 'ornith-hermes:9b' = 65536}
$parameters = [ordered]@{
    num_thread = 8
    num_batch = 256
    temperature = 0.6
    top_k = 20
    top_p = 0.95
    min_p = 0.0
    repeat_penalty = 1.0
}

function Invoke-Ollama([string]$Route, $Body) {
    $request = @{Uri = "$endpoint/$Route"; TimeoutSec = 30; ErrorAction = 'Stop'}
    if ($null -ne $Body) {
        $request.Method = 'Post'
        $request.ContentType = 'application/json'
        $request.Body = ConvertTo-Json -InputObject $Body -Depth 5
    }
    Invoke-RestMethod @request
}

function Assert-Profile($Model, [int]$Context) {
    if ($Model.details.parent_model -ne $base) {
        throw "$($Model.name) has an unexpected parent. Existing models are preserved."
    }
    $details = Invoke-Ollama 'show' @{model = $Model.name}
    $actual = @{}
    foreach ($line in ($details.parameters -split '\r?\n')) {
        if ($line -match '^\s*(\w+)\s+([^\s]+)') {
            $actual[$Matches[1]] = $Matches[2]
        }
    }
    $expected = $parameters + @{num_ctx = $Context}
    foreach ($key in $expected.Keys) {
        if (!$actual.ContainsKey($key) -or
            [double]::Parse($actual[$key], [Globalization.CultureInfo]::InvariantCulture) -ne $expected[$key]) {
            throw "$($Model.name) has a different $key. Existing models are preserved."
        }
    }
}

function Initialize-Profile([string]$Destination, [string[]]$Files) {
    [IO.Directory]::CreateDirectory($Destination) | Out-Null
    foreach ($file in $Files) {
        $target = Join-Path $Destination $file
        if (Test-Path -LiteralPath $target) {
            Write-Host "Preserved $target"
        } else {
            [IO.File]::Copy((Join-Path $PSScriptRoot "profiles/$file"), $target, $false)
            Write-Host "Created $target"
        }
    }
}

function Start-OrnithSetup {
    $version = Invoke-Ollama 'version'
    Write-Host "Ollama $($version.version) at $endpoint"
    $models = @((Invoke-Ollama 'tags').models)
    if ($base -notin $models.name) {
        throw "Missing $base. Run ollama pull $base first."
    }
    $missing = @()
    foreach ($name in $profiles.Keys) {
        $model = $models | Where-Object name -eq $name
        if ($null -ne $model) {
            Assert-Profile $model $profiles[$name]
            Write-Host "$name verified ($($profiles[$name]) tokens)"
        } else {
            $missing += $name
            Write-Host "$name missing"
        }
    }
    if ($Action -eq 'Check') {
        foreach ($client in 'codex.cmd', 'claude.exe', 'hermes.exe') {
            $installed = [bool](Get-Command $client -ErrorAction SilentlyContinue)
            Write-Host "$client available = $installed"
        }
        foreach ($running in (Invoke-Ollama 'ps').models) {
            Write-Host "$($running.name) active context $($running.context_length)"
        }
        return
    }
    if ($Action -eq 'ConfigureHermes') {
        if ('ornith-hermes:9b' -in $missing) { throw 'Run Setup first.' }
        if ($env:HERMES_HOME -or $env:HERMES_DATA_DIR_SUFFIX) {
            throw 'Custom Hermes data directory detected. Review profiles/config.yaml manually.'
        }
        Initialize-Profile (Join-Path $env:LOCALAPPDATA 'hermes') @('config.yaml')
        return
    }
    foreach ($name in $missing) {
        $request = @{
            model = $name
            from = $base
            stream = $false
            parameters = $parameters + @{num_ctx = $profiles[$name]}
        }
        $result = Invoke-Ollama 'create' $request
        if ($result.status -ne 'success') { throw "Could not create $name" }
        $model = (Invoke-Ollama 'tags').models | Where-Object name -eq $name
        Assert-Profile $model $profiles[$name]
        Write-Host "Created $name"
    }
    Initialize-Profile (Join-Path $env:LOCALAPPDATA 'Ornith/Codex') @('config.toml', 'models.json')
}

if ($MyInvocation.InvocationName -ne '.') {
    Start-OrnithSetup
}
