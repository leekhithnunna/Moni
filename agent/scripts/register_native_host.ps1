<#
.SYNOPSIS
  Registers the Monitor native-messaging host for Chrome, Edge, Brave and/or
  Firefox (current Windows user only, no admin needed).

.DESCRIPTION
  Writes, under %LOCALAPPDATA%\Monitor\native-host\:
    monitor_native_host.cmd        launcher: agent venv python -m monitor_agent.ingest.native_host
    com.monitor.agent.json         Chromium manifest  ("allowed_origins":    chrome-extension://<id>/)
    com.monitor.agent.firefox.json Firefox manifest   ("allowed_extensions": <gecko id>)
  The manifests are written by python -m monitor_agent.ingest.host_manifest.
  Then points each browser's registry key (default value) at its manifest:
    HKCU\Software\Google\Chrome\NativeMessagingHosts\com.monitor.agent
    HKCU\Software\Microsoft\Edge\NativeMessagingHosts\com.monitor.agent
    HKCU\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.monitor.agent
    HKCU\Software\Mozilla\NativeMessagingHosts\com.monitor.agent
  (com.monitor.agent.template.json next to this script shows the Chromium format.)

.EXAMPLE
  .\register_native_host.ps1 -ExtensionId abcdefghijklmnopabcdefghijklmnop   # Chrome, Edge, Brave
.EXAMPLE
  .\register_native_host.ps1 -Firefox                                        # Firefox only (id from extension\firefox\manifest.json)
.EXAMPLE
  .\register_native_host.ps1 -Firefox -ExtensionId <chromium-id>             # all four
.EXAMPLE
  .\register_native_host.ps1 -Uninstall                                      # every browser
  .\register_native_host.ps1 -Uninstall -Firefox                             # Firefox only
#>
[CmdletBinding()]
param(
    [string[]] $ExtensionId,
    [ValidateSet('chrome', 'edge', 'brave', 'firefox')]
    [string[]] $Browser,
    [switch] $Firefox,
    # Firefox add-on id; default: browser_specific_settings.gecko.id of extension\firefox.
    [string] $GeckoId,
    [string] $Python = (Join-Path $env:LOCALAPPDATA 'Monitor\venvs\agent\Scripts\python.exe'),
    [string] $InstallDir = (Join-Path $env:LOCALAPPDATA 'Monitor\native-host'),
    [switch] $Uninstall
)
$ErrorActionPreference = 'Stop'

$HostName = 'com.monitor.agent'
$Chromium = @('chrome', 'edge', 'brave')
$RegistryRoots = @{
    chrome  = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts'
    edge    = 'HKCU:\Software\Microsoft\Edge\NativeMessagingHosts'
    brave   = 'HKCU:\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts'
    firefox = 'HKCU:\Software\Mozilla\NativeMessagingHosts'
}
$launcher = Join-Path $InstallDir 'monitor_native_host.cmd'
$chromiumManifest = Join-Path $InstallDir "$HostName.json"
$firefoxManifest = Join-Path $InstallDir "$HostName.firefox.json"

# Which browsers this run is about.
if ($Browser) {
    $targets = @($Browser)
} elseif ($Uninstall) {
    $targets = if ($Firefox) { @('firefox') } else { $Chromium + 'firefox' }
} elseif ($Firefox) {
    $targets = @('firefox') + $(if ($ExtensionId) { $Chromium } else { @() })
} else {
    $targets = $Chromium
}
if ($Firefox -and $targets -notcontains 'firefox') { $targets += 'firefox' }
$targets = @($targets | Select-Object -Unique)

function Test-Registered([string] $b) { Test-Path (Join-Path $RegistryRoots[$b] $HostName) }

if ($Uninstall) {
    foreach ($b in $targets) {
        $key = Join-Path $RegistryRoots[$b] $HostName
        if (Test-Path $key) { Remove-Item $key -Recurse -Force; Write-Host "Removed $b registration" }
    }
    $chromiumLeft = @($Chromium | Where-Object { Test-Registered $_ })
    if (-not $chromiumLeft -and (Test-Path $chromiumManifest)) { Remove-Item $chromiumManifest -Force }
    if (-not (Test-Registered 'firefox') -and (Test-Path $firefoxManifest)) { Remove-Item $firefoxManifest -Force }
    if (-not $chromiumLeft -and -not (Test-Registered 'firefox') -and (Test-Path $InstallDir)) {
        Remove-Item $InstallDir -Recurse -Force; Write-Host "Removed $InstallDir"
    }
    return
}

# --- validate inputs -----------------------------------------------------------
$chromiumTargets = @($targets | Where-Object { $Chromium -contains $_ })
$ids = @($ExtensionId | ForEach-Object { $_ -split '[,\s]+' } |
        ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ } | Select-Object -Unique)
if ($chromiumTargets -and -not $ids) {
    throw 'Pass -ExtensionId <id> for Chrome/Edge/Brave (find it on chrome://extensions with Developer mode on), or -Firefox for Firefox only.'
}
if ($targets -contains 'firefox' -and -not $GeckoId) {
    $ffManifest = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'extension\firefox\manifest.json'
    $GeckoId = (Get-Content $ffManifest -Raw | ConvertFrom-Json).browser_specific_settings.gecko.id
    if (-not $GeckoId) { throw "No gecko id in $ffManifest; pass -GeckoId." }
}
if (-not (Test-Path $Python)) {
    throw "Agent Python not found at $Python. Create the agent venv first (see README)."
}
& $Python -c 'import monitor_agent.ingest.native_host'
if ($LASTEXITCODE -ne 0) { throw "monitor_agent isn't installed in $Python (run pip install -r requirements.txt in agent\)." }
if ($Python -match '[^\x20-\x7E]' -or $InstallDir -match '[^\x20-\x7E]') {
    Write-Warning 'The Python or install path has non-ASCII characters; the .cmd launcher may not start. Use -InstallDir/-Python with ASCII paths if the extension reports "host not found".'
}

# --- launcher + manifests ------------------------------------------------------
New-Item -ItemType Directory -Force $InstallDir | Out-Null
$cmd = "@echo off`r`n`"$Python`" -u -m monitor_agent.ingest.native_host %*`r`n"
[IO.File]::WriteAllText($launcher, $cmd, [Text.Encoding]::Default)

function Write-HostManifest([string] $kind, [string] $out, [string[]] $allowed) {
    $idArgs = @($allowed | ForEach-Object { '--id'; $_ })
    & $Python -m monitor_agent.ingest.host_manifest $kind --launcher $launcher --out $out @idArgs
    if ($LASTEXITCODE -ne 0) { throw "Could not write the $kind host manifest." }
}
if ($chromiumTargets) { Write-HostManifest 'chromium' $chromiumManifest $ids }
if ($targets -contains 'firefox') { Write-HostManifest 'firefox' $firefoxManifest @($GeckoId) }

# --- registry -------------------------------------------------------------------
foreach ($b in $targets) {
    $key = Join-Path $RegistryRoots[$b] $HostName
    $manifestPath = if ($b -eq 'firefox') { $firefoxManifest } else { $chromiumManifest }
    New-Item -Path $key -Force | Out-Null
    Set-Item -Path $key -Value $manifestPath
    Write-Host ("Registered for {0,-7} {1}" -f $b, ($key -replace '^HKCU:', 'HKCU'))
}
Write-Host ''
Write-Host "Launcher:  $launcher"
if ($chromiumTargets) { Write-Host "Chromium:  $chromiumManifest  (allowed: $($ids -join ', '))" }
if ($targets -contains 'firefox') { Write-Host "Firefox:   $firefoxManifest  (allowed: $GeckoId)" }
Write-Host ''
Write-Host 'Now reload the extension (or restart the browser) so it reconnects.'
