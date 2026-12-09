[CmdletBinding()]
param(
    [switch]$SkipBridge
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    python -m pytest -q
    if ($LASTEXITCODE -ne 0) {
        throw "pytest failed with exit code $LASTEXITCODE"
    }
    python -m compileall -q (Join-Path $projectRoot 'src') (Join-Path $projectRoot 'tools') (Join-Path $projectRoot 'tests')
    if ($LASTEXITCODE -ne 0) {
        throw "compileall failed with exit code $LASTEXITCODE"
    }
    $parseFailures = @()
    foreach ($script in @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.ps1' -File)) {
        $tokens = $null
        $errors = $null
        [void][Management.Automation.Language.Parser]::ParseFile(
            $script.FullName,
            [ref]$tokens,
            [ref]$errors
        )
        foreach ($parseError in @($errors)) {
            $parseFailures += "$($script.Name):$($parseError.Extent.StartLineNumber): $($parseError.Message)"
        }
    }
    if ($parseFailures.Count -gt 0) {
        throw "PowerShell parse checks failed:`n$($parseFailures -join "`n")"
    }
    Write-Output 'POWERSHELL_PARSE=PASS'
    $node = Get-Command node -ErrorAction Stop
    & $node.Source --check (Join-Path $projectRoot 'src\sts_harness\desktop_web\app.mjs')
    if ($LASTEXITCODE -ne 0) { throw 'Desktop JavaScript syntax check failed' }
    & $node.Source --test (Join-Path $projectRoot 'tests\test_desktop_ui.mjs')
    if ($LASTEXITCODE -ne 0) { throw 'Desktop UI model tests failed' }
    if (-not $SkipBridge) {
        & (Join-Path $PSScriptRoot 'build_bridge.ps1')
    }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
