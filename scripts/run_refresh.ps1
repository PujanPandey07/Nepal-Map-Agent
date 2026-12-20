# scripts/run_refresh.ps1
# Runs refresh_osm.ps1 and saves EVERYTHING it prints to a log file:
#   logs\refresh_<yyyyMMdd_HHmmss>.log
# The scheduled task runs this script (a scheduled task has no window, so
# without a log you would never see what happened).
#
# Manual use (same switches as refresh_osm.ps1):
#   powershell -ExecutionPolicy Bypass -File scripts\run_refresh.ps1 -SkipDownload -TestOnly
#
# Exit code = refresh_osm.ps1's exit code (0 = success), so Task Scheduler
# shows "Last Run Result" 0x0 for success and 0x1 for failure.

param(
    [switch]$SkipDownload = $false,
    [switch]$TestOnly = $false,
    [int]$KeepLogs = 12          # keep the newest N logs (12 = one year of monthly runs)
)

# "Continue", not "Stop": osm2pgsql and docker write normal progress to stderr,
# which must be logged, not treated as a failure.  Success or failure is
# decided by refresh_osm.ps1's exit code below.
$ErrorActionPreference = "Continue"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$LogDir = Join-Path $ProjectRoot "logs"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

$LogFile = Join-Path $LogDir ("refresh_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss"))

# Run refresh_osm.ps1 in a separate PowerShell process so that its output,
# including output from native programs (docker, psql, osm2pgsql), can be
# captured completely.
$RefreshArgs = @(
    "-NoProfile", "-ExecutionPolicy", "Bypass",
    "-File", (Join-Path $ScriptDir "refresh_osm.ps1")
)
if ($SkipDownload) { $RefreshArgs += "-SkipDownload" }
if ($TestOnly)     { $RefreshArgs += "-TestOnly" }

"=== refresh started  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  args: $($RefreshArgs[4..($RefreshArgs.Count - 1)] -join ' ') ===" |
    Tee-Object -FilePath $LogFile

# 2>&1 merges error output into normal output; "$_" turns every line into
# plain text; Tee-Object shows it on screen AND appends it to the log.
& powershell.exe @RefreshArgs 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $LogFile -Append
$ExitCode = $LASTEXITCODE

if ($ExitCode -eq 0) {
    $Status = "SUCCESS"
} else {
    $Status = "FAILED (exit code $ExitCode)"
}
"=== refresh finished $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  result: $Status ===" |
    Tee-Object -FilePath $LogFile -Append

# Delete old logs, keep the newest $KeepLogs.
Get-ChildItem -Path $LogDir -Filter "refresh_*.log" |
    Sort-Object Name -Descending |
    Select-Object -Skip $KeepLogs |
    Remove-Item -ErrorAction SilentlyContinue

Write-Host "Log saved to $LogFile"
exit $ExitCode