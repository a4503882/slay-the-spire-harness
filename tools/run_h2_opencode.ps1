[CmdletBinding()]
param(
    [ValidateSet('preflight', 'smoke', 'combat', 'run', 'verify')]
    [string]$Mode = 'preflight',
    [string]$RunDir = '',
    [string]$Seed = 'AMIYA20260904',
    [ValidateSet('IRONCLAD', 'THE_SILENT', 'DEFECT', 'WATCHER')]
    [string]$Character = 'IRONCLAD',
    [ValidateRange(0, 20)]
    [int]$Ascension = 0,
    [int]$MaxModelCalls,
    [int]$MaxDecisions,
    [int]$TimeoutSeconds,
    [switch]$SkipBuild
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    $arguments = @('-m', 'sts_harness.h2_cli', $Mode, '--project-root', $projectRoot,
        '--seed', $Seed, '--character', $Character, '--ascension', $Ascension)
    if ($PSBoundParameters.ContainsKey('MaxModelCalls')) { $arguments += @('--max-model-calls', $MaxModelCalls) }
    if ($PSBoundParameters.ContainsKey('MaxDecisions')) { $arguments += @('--max-decisions', $MaxDecisions) }
    if ($PSBoundParameters.ContainsKey('TimeoutSeconds')) { $arguments += @('--timeout-seconds', $TimeoutSeconds) }
    if ($RunDir) { $arguments += @('--run-dir', (Resolve-Path -LiteralPath $RunDir).Path) }
    if ($SkipBuild) { $arguments += '--skip-build' }
    & python @arguments
    if ($LASTEXITCODE -ne 0) { throw "H2 OpenCode $Mode failed with exit code $LASTEXITCODE" }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
