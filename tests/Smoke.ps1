$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$sandbox = Join-Path ([IO.Path]::GetTempPath()) ("Ornith smoke " + [guid]::NewGuid())
$oldAppData = $env:LOCALAPPDATA
$oldHermes = $env:HERMES_HOME
$oldSuffix = $env:HERMES_DATA_DIR_SUFFIX

function Assert-True([bool]$Condition, [string]$Message) {
    if (!$Condition) { throw $Message }
}

try {
    $env:LOCALAPPDATA = $sandbox
    $env:HERMES_HOME = $null
    $env:HERMES_DATA_DIR_SUFFIX = $null
    . "$root/Ornith.ps1"
    $script:models = @([pscustomobject]@{name = $base})
    $script:created = @{}
    function Invoke-Ollama([string]$Route, $Body) {
        switch ($Route) {
            'version' { @{version = 'mock'} }
            'tags' { @{models = $script:models} }
            'ps' { @{models = @()} }
            'create' {
                Assert-True ($Body.from -eq 'ornith-1.5:9b') 'Wrong source'
                Assert-True (!$script:created.ContainsKey($Body.model)) 'Duplicate alias'
                $script:created[$Body.model] = $Body.parameters
                $script:models += [pscustomobject]@{name = $Body.model; details = @{parent_model = $Body.from}}
                @{status = 'success'}
            }
            'show' {
                $lines = foreach ($pair in $script:created[$Body.model].GetEnumerator()) {
                    [string]::Format([Globalization.CultureInfo]::InvariantCulture, '{0} {1}', $pair.Key, $pair.Value)
                }
                @{parameters = $lines -join "`n"}
            }
            default { throw "Unexpected route $Route" }
        }
    }
    Start-OrnithSetup
    Assert-True (!$script:created.Count -and !(Test-Path $sandbox)) 'Check wrote state'
    $Action = 'Setup'
    Start-OrnithSetup
    Assert-True ($script:created.Count -eq 2) 'Expected two aliases'
    $local = $script:created['ornith-local:9b']
    Assert-True ($local.num_ctx -eq 16384 -and $local.num_thread -eq 8 -and $local.num_batch -eq 256) 'Wrong local profile'
    Assert-True ($script:created['ornith-hermes:9b'].num_ctx -eq 65536) 'Wrong Hermes context'
    $config = Join-Path $sandbox 'Ornith/Codex/config.toml'
    $catalog = Get-Content "$sandbox/Ornith/Codex/models.json" -Raw | ConvertFrom-Json
    Assert-True ($catalog.models[0].context_window -eq $local.num_ctx) 'Catalog context mismatch'
    Assert-True ((Get-Content $config -Raw) -match 'model_context_window = 16384') 'Codex context mismatch'
    Assert-True (!(Test-Path "$sandbox/hermes")) 'Setup touched Hermes'
    Set-Content $config 'keep this profile'
    Start-OrnithSetup
    Assert-True ((Get-Content $config) -eq 'keep this profile') 'Codex overwritten'
    $Action = 'ConfigureHermes'
    Start-OrnithSetup
    $hermes = Join-Path $sandbox 'hermes/config.yaml'
    Assert-True ((Get-Content $hermes -Raw) -match 'context_length: 65536') 'Hermes config missing'
    Set-Content $hermes 'keep this profile'
    Start-OrnithSetup
    Assert-True ((Get-Content $hermes) -eq 'keep this profile') 'Hermes overwritten'
    $Action = 'Setup'
    $local.num_ctx = 4096
    $rejected = $false
    try { Start-OrnithSetup } catch { $rejected = $_.Exception.Message -match 'different num_ctx' }
    Assert-True $rejected 'Conflicting alias accepted'
    $script:models = @()
    $rejected = $false
    try { Start-OrnithSetup } catch { $rejected = $_.Exception.Message -match 'Missing ornith-1.5:9b' }
    Assert-True $rejected 'Missing source model accepted'
    Write-Host 'Offline smoke checks passed.'
} finally {
    $env:LOCALAPPDATA = $oldAppData
    $env:HERMES_HOME = $oldHermes
    $env:HERMES_DATA_DIR_SUFFIX = $oldSuffix
    if (Test-Path -LiteralPath $sandbox) {
        $resolved = (Resolve-Path -LiteralPath $sandbox).Path
        if ($resolved -eq $sandbox) { Remove-Item -LiteralPath $resolved -Recurse -Force }
    }
}
