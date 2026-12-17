<#
.SYNOPSIS
  Run the Monitor agent in the background at every Windows sign-in (Task Scheduler).

.DESCRIPTION
  Registers a per-user task "Monitor Agent" that starts the tray app
      pythonw -m monitor_agent run --background
  (or, with -Headless, the bare collector: pythonw -m monitor_agent.collector.loop
  --background) when YOU sign in: no console window, no admin rights needed, and only for
  your own Windows account.

  The consent gate still applies. On the first run a window shows the full
  notice; nothing is recorded unless you click "I agree" and then log in. If
  you are logged out at sign-in, it asks you to log in ("Not now" = it keeps
  running but records nothing). Log file: agent\data\logs\agent.log

.EXAMPLE
  .\scripts\install_agent_task.ps1              # register and start now
  .\scripts\install_agent_task.ps1 -Status
  .\scripts\install_agent_task.ps1 -Stop        # flush open events, then exit
  .\scripts\install_agent_task.ps1 -Uninstall   # stop + remove the task
#>
[CmdletBinding(DefaultParameterSetName = 'Install')]
param(
    [Parameter(ParameterSetName = 'Uninstall')][switch]$Uninstall,
    [Parameter(ParameterSetName = 'Stop')][switch]$Stop,
    [Parameter(ParameterSetName = 'Status')][switch]$Status,
    [Parameter(ParameterSetName = 'Install')][switch]$NoStart,
    [Parameter(ParameterSetName = 'Install')][switch]$Headless,
    # Folder holding the agent venv (default: %LOCALAPPDATA%\Monitor\venvs\agent).
    [string]$Venv = (Join-Path $env:LOCALAPPDATA 'Monitor\venvs\agent')
)

$ErrorActionPreference = 'Stop'
$TaskName = 'Monitor Agent'
$AgentDir = Split-Path -Parent $PSScriptRoot          # ...\Monitor\agent
$Python = Join-Path $Venv 'Scripts\python.exe'
$PythonW = Join-Path $Venv 'Scripts\pythonw.exe'
$Module = 'monitor_agent.collector.loop'

function Get-AgentTask { Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }

function Stop-Agent {
    # Graceful: the loop closes open events, syncs and checkpoints the DB.
    if (Test-Path $Python) {
        Push-Location $AgentDir
        try { & $Python -m $Module --stop 2>$null | Out-Host } finally { Pop-Location }
    }
    $task = Get-AgentTask
    if ($task) {
        for ($i = 0; $i -lt 15 -and (Get-AgentTask).State -eq 'Running'; $i++) { Start-Sleep -Seconds 1 }
        if ((Get-AgentTask).State -eq 'Running') {
            Write-Warning 'Agent did not exit in 15 s; ending the task (open events may be lost).'
            Stop-ScheduledTask -TaskName $TaskName
        }
    }
}

if ($Status) {
    $task = Get-AgentTask
    if (-not $task) { Write-Host "Task '$TaskName' is not installed."; exit 0 }
    $info = $task | Get-ScheduledTaskInfo
    Write-Host "Task '$TaskName': $($task.State). Last run $($info.LastRunTime), result $($info.LastTaskResult)."
    Write-Host "Log: $(Join-Path $AgentDir 'data\logs\agent.log')"
    exit 0
}

if ($Stop) { Stop-Agent; exit 0 }

if ($Uninstall) {
    if (Get-AgentTask) {
        Stop-Agent
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed task '$TaskName'. Your data and login state are unchanged."
    } else {
        Write-Host "Task '$TaskName' is not installed."
    }
    exit 0
}

# ----- install -----
if (-not (Test-Path $PythonW)) {
    throw "pythonw.exe not found at $PythonW. Create the agent venv first (README: Install the agent)."
}
& $Python -c "import monitor_agent" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "monitor_agent is not installed in $Venv. Run: pip install -r requirements.txt (in agent\)."
}

$user = "$env:USERDOMAIN\$env:USERNAME"
$taskArgs = if ($Headless) { "-m $Module --background" } else { '-m monitor_agent run --background' }
$action = New-ScheduledTaskAction -Execute $PythonW -Argument $taskArgs -WorkingDirectory $AgentDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
# Interactive + Limited: runs only in your own session, without admin rights,
# so the consent/login windows appear on your desktop.
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings `
    -Description 'Monitor activity agent (consent-based). Remove: agent\scripts\install_agent_task.ps1 -Uninstall' `
    -Force | Out-Null
Write-Host "Registered '$TaskName': starts at sign-in for $user (no console window)."

if (-not $NoStart) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host 'Started. If this is the first run, accept the notice and log in in the window that opens.'
}
Write-Host "Log: $(Join-Path $AgentDir 'data\logs\agent.log')"
Write-Host 'Stop:      .\scripts\install_agent_task.ps1 -Stop'
Write-Host 'Uninstall: .\scripts\install_agent_task.ps1 -Uninstall'
