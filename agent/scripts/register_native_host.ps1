<#
.SYNOPSIS
  Registers the Monitor native-messaging host for Chrome, Edge and Brave
  (current Windows user only, no admin needed).

.DESCRIPTION
  Writes, under %LOCALAPPDATA%\Monitor\native-host\:
    monitor_native_host.cmd   launcher: agent venv python -m monitor_agent.ingest.native_host
    com.monitor.agent.json    host manifest (name, path, type=stdio, allowed_origins)
  Then points each browser's registry key at that manifest:
    HKCU\Software\Google\Chrome\NativeMessagingHosts\com.monitor.agent
    HKCU\Software\Microsoft\Edge\NativeMessagingHosts\com.monitor.agent
    HKCU\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.monitor.agent
  (com.monitor.agent.template.json next to this script shows the manifest format.)

.EXAMPLE
  .\register_native_host.ps1 -ExtensionId abcdefghijklmnopabcdefghijklmnop
.EXAMPLE
  .\register_native_host.ps1 -ExtensionId <chrome-id>,<edge-id>,<brave-id>
.EXAMPLE
  .\register_native_host.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string[]] $ExtensionId,
    [ValidateSet('chrome', 'edge', 'brave')]
    [string[]] $Browser = @('chrome', 'edge', 'brave'),
    [string] $Python = (Join-Path $env:LOCALAPPDATA 'Monitor\venvs\agent\Scripts\python.exe'),
    [string] $InstallDir = (Join-Path $env:LOCALAPPDATA 'Monitor\native-host'),
    [switch] $Uninstall
)
$ErrorActionPreference = 'Stop'

$HostName = 'com.monitor.agent'
$RegistryRoots = @{
    chrome = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts'
    edge   = 'HKCU:\Software\Microsoft\Edge\NativeMessagingHosts'
    brave  = 'HKCU:\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts'
}

if ($Uninstall) {
    foreach ($b in $Browser) {
        $key = Join-Path $RegistryRoots[$b] $HostName
        if (Test-Path $key) { Remove-Item $key -Recurse -Force; Write-Host "Removed $b registration" }
    }
    if (Test-Path $InstallDir) { Remove-Item $InstallDir -Recurse -Force; Write-Host "Removed $InstallDir" }
    return
}

# --- validate inputs -----------------------------------------------------------
if (-not $ExtensionId) {
    throw 'Pass -ExtensionId <id>. Find it on chrome://extensions (Developer mode on), under the extension.'
}
$ids = @($ExtensionId | ForEach-Object { $_ -split '[,\s]+' } |
        ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ } | Select-Object -Unique)
foreach ($id in $ids) {
    if ($id -notmatch '^[a-p]{32}$') { throw "'$id' is not an extension ID (it should be 32 letters, a to p)." }
}
if (-not (Test-Path $Python)) {
    throw "Agent Python not found at $Python. Create the agent venv first (see README)."
}
& $Python -c 'import monitor_agent.ingest.native_host'
if ($LASTEXITCODE -ne 0) { throw "monitor_agent isn't installed in $Python (run pip install -r requirements.txt in agent\)." }
if ($Python -match '[^\x20-\x7E]' -or $InstallDir -match '[^\x20-\x7E]') {
    Write-Warning 'The Python or install path has non-ASCII characters; the .cmd launcher may not start. Use -InstallDir/-Python with ASCII paths if the extension reports "host not found".'
}

# --- launcher + manifest -------------------------------------------------------
New-Item -ItemType Directory -Force $InstallDir | Out-Null
$launcher = Join-Path $InstallDir 'monitor_native_host.cmd'
$manifestPath = Join-Path $InstallDir "$HostName.json"

$cmd = "@echo off`r`n`"$Python`" -u -m monitor_agent.ingest.native_host %*`r`n"
[IO.File]::WriteAllText($launcher, $cmd, [Text.Encoding]::Default)

$manifest = [ordered]@{
    name            = $HostName
    description     = 'Monitor agent: browser tab activity'
    path            = $launcher
    type            = 'stdio'
    allowed_origins = [string[]]@($ids | ForEach-Object { "chrome-extension://$_/" })
}
# UTF-8 without a BOM: browsers reject a manifest that starts with one.
[IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 3), (New-Object Text.UTF8Encoding $false))

# --- registry -------------------------------------------------------------------
foreach ($b in $Browser) {
    $key = Join-Path $RegistryRoots[$b] $HostName
    New-Item -Path $key -Force | Out-Null
    Set-Item -Path $key -Value $manifestPath
    Write-Host ("Registered for {0,-6} {1}" -f $b, ($key -replace '^HKCU:', 'HKCU'))
}
Write-Host ''
Write-Host "Manifest:  $manifestPath"
Write-Host "Launcher:  $launcher"
Write-Host "Allowed:   $($manifest.allowed_origins -join ', ')"
Write-Host ''
Write-Host 'Now reload the extension (or restart the browser) so it reconnects.'
