<#
.SYNOPSIS
  Install the Monitor agent for the current Windows user (no admin rights).

.DESCRIPTION
  Copies the program to %LOCALAPPDATA%\Programs\Monitor, then runs
  `monitor-agent setup`, which:
    1. asks for the server address (unless -ServerUrl is given),
    2. registers the browser extension host for every installed browser,
    3. installs the at-sign-in background task and starts it.
  The agent then shows the consent notice and the login window. Nothing is
  recorded until you accept the notice and log in.

  Settings and data live in %LOCALAPPDATA%\Monitor (kept on uninstall unless
  -RemoveData). The program also appears in Settings > Apps for removal.

.EXAMPLE
  .\install.cmd                                    # double-click works too
  .\install.cmd -ServerUrl https://monitor.example.com
  .\install.cmd -ServerUrl https://192.168.1.20:8443 -CaFile .\ca.pem
  .\install.cmd -NoSetup                           # copy only; run setup later
  .\install.cmd -Uninstall                         # keep your data
  .\install.cmd -Uninstall -RemoveData             # withdraw consent + delete data
#>
[CmdletBinding()]
param(
    [string]$ServerUrl,
    [string]$CaFile,
    [switch]$Uninstall,
    [switch]$RemoveData,
    # Copy the program only; run `monitor-agent setup` yourself later (admins, testing).
    [switch]$NoSetup,
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\Monitor')
)

$ErrorActionPreference = 'Stop'
$Exe = Join-Path $InstallDir 'monitor-agent.exe'
$DataDir = Join-Path $env:LOCALAPPDATA 'Monitor'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MonitorAgent'

function Invoke-Agent([string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "monitor-agent $($Arguments -join ' ') failed (exit $LASTEXITCODE)." }
}

if ($Uninstall) {
    if (Test-Path $Exe) {
        & $Exe service uninstall
        & $Exe register --uninstall
        if ($RemoveData) { & $Exe consent --withdraw }
    }
    Remove-Item -Recurse -Force $InstallDir -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $UninstallKey -ErrorAction SilentlyContinue
    if ($RemoveData) {
        # Only what the agent created; %LOCALAPPDATA%\Monitor\venvs (developers) stays.
        foreach ($item in '.env', 'ca.pem', 'data', 'native-host') {
            Remove-Item -Recurse -Force (Join-Path $DataDir $item) -ErrorAction SilentlyContinue
        }
        Write-Host "Removed the program and its data."
    } else {
        Write-Host "Removed the program. Your settings and data stay in $DataDir."
    }
    exit 0
}

# ----- install / upgrade -----
$Source = Join-Path $PSScriptRoot 'monitor-agent'
if (-not (Test-Path (Join-Path $Source 'monitor-agent.exe'))) {
    throw "monitor-agent\monitor-agent.exe not found next to install.ps1. Extract the whole zip first."
}
if (Test-Path $Exe) {
    Write-Host 'Stopping the running agent for the upgrade...'
    & $Exe service stop 2>$null | Out-Null
}
New-Item -ItemType Directory -Force $InstallDir | Out-Null
Copy-Item -Recurse -Force (Join-Path $Source '*') $InstallDir
Copy-Item -Force $PSCommandPath (Join-Path $InstallDir 'install.ps1')
# Downloaded files carry the "from the internet" mark; clear it on our own copies so
# SmartScreen doesn't block the agent each time Task Scheduler or a browser starts it.
Get-ChildItem -Recurse $InstallDir | Unblock-File

$version = (& $Exe --version) -replace '^monitor-agent\s+', ''
New-Item -Force $UninstallKey | Out-Null
$uninstallCmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\install.ps1`" -Uninstall"
Set-ItemProperty $UninstallKey -Name DisplayName -Value 'Monitor Agent'
Set-ItemProperty $UninstallKey -Name DisplayVersion -Value $version
Set-ItemProperty $UninstallKey -Name Publisher -Value 'Monitor (consent-based activity logger)'
Set-ItemProperty $UninstallKey -Name InstallLocation -Value $InstallDir
Set-ItemProperty $UninstallKey -Name DisplayIcon -Value $Exe
Set-ItemProperty $UninstallKey -Name UninstallString -Value $uninstallCmd
Set-ItemProperty $UninstallKey -Name NoModify -Value 1 -Type DWord
Set-ItemProperty $UninstallKey -Name NoRepair -Value 1 -Type DWord
Write-Host "Installed Monitor Agent $version to $InstallDir"

if ($NoSetup) {
    Write-Host "Skipped setup. Run it later:  & '$Exe' setup"
    exit 0
}
$setup = @('setup')
if ($ServerUrl) { $setup += @('--server-url', $ServerUrl) }
if ($CaFile) { $setup += @('--ca-file', (Resolve-Path $CaFile).Path) }
Invoke-Agent $setup
Write-Host ''
Write-Host "Done. Check it any time with:  & '$Exe' status"
