# scripts/register_refresh_task.ps1
# Creates (or replaces) the Windows Task Scheduler job that runs run_refresh.ps1
# (which runs refresh_osm.ps1 and writes logs\refresh_<date>.log) on the 1st of
# every month at 02:00.
#
# Run it once, in PowerShell as Administrator, from anywhere:
#   powershell -ExecutionPolicy Bypass -File scripts\register_refresh_task.ps1
#
# Why an XML file: schtasks.exe's normal options cannot set "run a missed job
# when the PC is back on" or the battery rules, and PowerShell's own
# Set-ScheduledTask cannot handle monthly schedules ("The parameter is
# incorrect").  Task Scheduler's XML format describes schedule, settings and
# command together, and schtasks /Create /XML registers it in one step.

$ErrorActionPreference = "Stop"

$TaskName    = "NepalOSM_MonthlyRefresh"
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$ScriptPath  = Join-Path $ScriptDir "run_refresh.ps1"

if (-not (Test-Path $ScriptPath)) {
    throw "Not found: $ScriptPath"
}

# First run: the next 1st of the month at 02:00.  The schedule repeats monthly
# from there.
$Start = (Get-Date -Day 1).Date.AddMonths(1).AddHours(2).ToString("yyyy-MM-ddTHH:mm:ss")

# The task runs as the current user, only while that user is logged on
# (Docker Desktop only runs while you are logged on anyway).
$UserId = "$env:USERDOMAIN\$env:USERNAME"

# XML needs some characters escaped (&, <, >, quotes); paths can contain them.
function Escape-Xml([string]$Text) { [System.Security.SecurityElement]::Escape($Text) }

$Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`""

$Xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Monthly OpenStreetMap refresh for nepal-map-agent (scripts\run_refresh.ps1). Logs in logs\.</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>$Start</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByMonth>
        <DaysOfMonth><Day>1</Day></DaysOfMonth>
        <Months>
          <January /><February /><March /><April /><May /><June />
          <July /><August /><September /><October /><November /><December />
        </Months>
      </ScheduleByMonth>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$(Escape-Xml $UserId)</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <!-- PC was off or asleep at 02:00 on the 1st: run as soon as possible afterwards -->
    <StartWhenAvailable>true</StartWhenAvailable>
    <!-- a laptop on battery still runs it, and is not stopped when unplugged -->
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <!-- never two refreshes at once -->
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <!-- a stuck run is stopped after 3 hours (a normal run takes about 15 minutes) -->
    <ExecutionTimeLimit>PT3H</ExecutionTimeLimit>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>powershell.exe</Command>
      <Arguments>$(Escape-Xml $Arguments)</Arguments>
      <WorkingDirectory>$(Escape-Xml $ProjectRoot)</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

# schtasks expects the XML file in UTF-16 ("Unicode"), matching the header.
$XmlFile = Join-Path $env:TEMP "$TaskName.xml"
$Xml | Out-File -FilePath $XmlFile -Encoding Unicode

Write-Host "Registering monthly Task Scheduler job: $TaskName"
Write-Host "Runs:        $ScriptPath"
Write-Host "First run:   $Start, then on the 1st of every month at 02:00"
Write-Host "As user:     $UserId (only while logged on)"

# /F replaces an existing task with the same name.
schtasks.exe /Create /TN $TaskName /XML $XmlFile /F
$code = $LASTEXITCODE
Remove-Item $XmlFile -ErrorAction SilentlyContinue
if ($code -ne 0) {
    throw "schtasks /Create failed with exit code $code (run this script as Administrator)"
}

Write-Host "Task $TaskName registered successfully!" -ForegroundColor Green
Write-Host "Check it:     schtasks /Query /TN $TaskName /V /FO LIST" -ForegroundColor Gray
Write-Host "Run it now:   schtasks /Run /TN $TaskName" -ForegroundColor Gray