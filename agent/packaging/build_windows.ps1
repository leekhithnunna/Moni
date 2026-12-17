<#
.SYNOPSIS
  Build the Windows agent: PyInstaller folder -> zip (+ install.cmd) [+ Inno setup.exe].

.DESCRIPTION
  Runs on Windows only (PyInstaller doesn't cross-compile). Uses a separate build
  venv (%LOCALAPPDATA%\Monitor\venvs\build, with requirements-build.txt) and builds
  outside Google Drive (-OutDir), because Drive syncing build folders is slow.

  Output in -OutDir:
    dist\monitor-agent\                         monitor-agent.exe + monitor-agentw.exe + files
    monitor-agent-<ver>-windows-<arch>.zip      give this to friends (install.cmd inside)
    monitor-agent-<ver>-windows-setup.exe       only if Inno Setup 6 is installed

.EXAMPLE
  .\packaging\build_windows.ps1            # from agent\
  .\packaging\build_windows.ps1 -DryRun    # check + print the steps, build nothing
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [string]$OutDir = (Join-Path $env:LOCALAPPDATA 'Monitor\build'),
    [string]$Venv = (Join-Path $env:LOCALAPPDATA 'Monitor\venvs\build'),
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
$Packaging = $PSScriptRoot
$Agent = Split-Path -Parent $Packaging
$VenvPython = Join-Path $Venv 'Scripts\python.exe'
$Dist = Join-Path $OutDir 'dist'
$Work = Join-Path $OutDir 'work'
$App = Join-Path $Dist 'monitor-agent'

function Step([string]$What, [scriptblock]$Action) {
    Write-Host "==> $What"
    if ($DryRun) { Write-Host "    (dry run) $($Action.ToString().Trim())"; return }
    & $Action
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "$What failed (exit $LASTEXITCODE)." }
}

Push-Location $Agent
try {
    # The spec check needs only the standard library: run it even in a dry run.
    $checkPython = if (Test-Path $VenvPython) { $VenvPython } else { $Python }
    Write-Host '==> Check the spec and installer files'
    & $checkPython (Join-Path $Packaging 'check_build.py') --platform win32 --no-imports
    if ($LASTEXITCODE -ne 0 -and -not $DryRun) { throw 'Build check failed.' }
    $version = & $checkPython -c "import sys; sys.path.insert(0, r'$Packaging'); import build_config; print(build_config.version())"
    $arch = if ([Environment]::Is64BitOperatingSystem) { 'x64' } else { 'x86' }
    $zip = Join-Path $OutDir "monitor-agent-$version-windows-$arch.zip"

    if (-not (Test-Path $VenvPython)) {
        Step "Create the build venv $Venv" { & $Python -m venv $Venv }
    }
    Step 'Install build requirements (PyInstaller + agent deps)' {
        & $VenvPython -m pip install --disable-pip-version-check -q -r requirements-build.txt
    }
    Step 'Re-check with the build venv (imports)' {
        & $VenvPython (Join-Path $Packaging 'check_build.py') --platform win32
    }
    Step "pyinstaller packaging\monitor_agent.spec -> $App" {
        & $VenvPython -m PyInstaller --noconfirm --clean --log-level WARN `
            --distpath $Dist --workpath $Work (Join-Path $Packaging 'monitor_agent.spec')
    }
    Step 'Smoke test: monitor-agent.exe --help lists every command' {
        $help = & (Join-Path $App 'monitor-agent.exe') --help | Out-String
        foreach ($cmd in 'run', 'setup', 'configure', 'login', 'status', 'register', 'service', 'native-host') {
            if ($help -notmatch "(?m)^\s+$cmd\s") { throw "--help does not list '$cmd'" }
        }
        if (-not (Test-Path (Join-Path $App 'monitor-agentw.exe'))) { throw 'monitor-agentw.exe missing' }
        & (Join-Path $App 'monitor-agent.exe') --version
    }
    Step "Zip -> $zip" {
        $stage = Join-Path $Work 'zip'
        Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
        New-Item -ItemType Directory $stage | Out-Null
        Copy-Item -Recurse $App (Join-Path $stage 'monitor-agent')
        Copy-Item (Join-Path $Packaging 'windows\install.ps1'), (Join-Path $Packaging 'windows\install.cmd') $stage
        Copy-Item (Join-Path $Packaging 'windows\INSTALL.txt') $stage
        # Browser extensions, to load unpacked (fixed ids: the installer already registered them).
        Copy-Item -Recurse (Join-Path (Split-Path -Parent $Agent) 'extension') (Join-Path $stage 'extension')
        Remove-Item -Force $zip -ErrorAction SilentlyContinue
        Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip
    }
    $iscc = @(
        (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if ($iscc) {
        Step "Inno Setup -> setup.exe" {
            & $iscc /Q "/DAppVersion=$version" "/DSourceDir=$App" "/DOutputDir=$OutDir" `
                (Join-Path $Packaging 'windows\monitor-agent.iss')
        }
    } else {
        Write-Host '==> Inno Setup 6 not found: skipping setup.exe (the zip is a complete installer).'
    }
    Write-Host ''
    $setup = Join-Path $OutDir "monitor-agent-$version-windows-setup.exe"
    if ($iscc -and (Test-Path $setup)) {
        Write-Host "Done. Give friends: $setup"
        Write-Host "      (or the zip + install.cmd: $zip)"
    } else {
        Write-Host "Done. Give friends: $zip"
    }
} finally {
    Pop-Location
}
