[CmdletBinding()]
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    $arguments = @('-m', 'sts_harness.steam_install', '--project-root', $projectRoot)
    if ($Apply) { $arguments += '--apply' }
    & python @arguments
    if ($LASTEXITCODE -ne 0) { throw "Steam integration install failed with exit code $LASTEXITCODE" }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
