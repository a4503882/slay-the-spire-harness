[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$SessionDir,
    [string[]]$RunDir = @(),
    [string]$OutputPath
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    $verifyArguments = @('-m', 'sts_harness.mcp_verify', '--session-dir', (Resolve-Path -LiteralPath $SessionDir).Path)
    foreach ($nativeRun in $RunDir) {
        $verifyArguments += @('--run-dir', (Resolve-Path -LiteralPath $nativeRun).Path)
    }
    if ($OutputPath) {
        $verifyArguments += @('--output', $OutputPath)
    }
    & python @verifyArguments
    if ($LASTEXITCODE -ne 0) {
        throw "MCP session verification failed with exit code $LASTEXITCODE"
    }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
