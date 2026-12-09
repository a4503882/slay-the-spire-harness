[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$existing = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match '-m\s+sts_harness\.(gui|desktop_app)(\s|$)'
})
if ($existing.Count -gt 0) {
    Write-Output "STS_GUI_ALREADY_RUNNING_PID=$($existing[0].ProcessId)"
    Write-Output 'An existing Spire window is running. Close it before launching the redesigned version.'
    return
}
$pythonPath = (& python -c 'import os, psutil; print(psutil.Process(os.getpid()).exe())').Trim()
if ($LASTEXITCODE -ne 0) { throw 'Python runtime unavailable' }
$pythonwPath = Join-Path (Split-Path -Parent $pythonPath) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonwPath)) { throw 'pythonw.exe unavailable beside Python' }
& $pythonPath -c 'import webview'
if ($LASTEXITCODE -ne 0) { throw 'pywebview is unavailable in this Python runtime' }
$logRoot = Join-Path $projectRoot 'artifacts\desktop'
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    # This command explicitly opens the requested interactive window. Hidden
    # startup can prevent WebView2 from materializing its native window.
    $process = Start-Process -FilePath $pythonwPath -WindowStyle Normal -WorkingDirectory $projectRoot `
        -ArgumentList @('-m', 'sts_harness.desktop_app') -PassThru `
        -RedirectStandardOutput (Join-Path $logRoot "$stamp.stdout.log") `
        -RedirectStandardError (Join-Path $logRoot "$stamp.stderr.log")
    Write-Output "STS_GUI_PID=$($process.Id)"
    Write-Output "STS_GUI_LOGS=$logRoot"
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
