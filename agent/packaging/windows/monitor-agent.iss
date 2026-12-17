; Inno Setup script for the Monitor agent: a per-user setup.exe (no admin rights).
; Built by build_windows.ps1 when Inno Setup 6 (ISCC.exe) is installed:
;   ISCC.exe /DAppVersion=0.1.0 /DSourceDir=<dist\monitor-agent> /DOutputDir=<out> monitor-agent.iss
; Without Inno Setup the build ships the same thing as a zip + install.cmd.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\monitor-agent"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{6F1C2D3A-7B4E-4C59-9A0D-4D6F8E2B1A77}
AppName=Monitor Agent
AppVersion={#AppVersion}
AppPublisher=Monitor (consent-based activity logger)
DefaultDirName={localappdata}\Programs\Monitor
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=monitor-agent-{#AppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\monitor-agent.exe
SetupIconFile=..\..\src\monitor_agent\assets\icon.ico
UninstallDisplayName=Monitor Agent
CloseApplications=no

[Messages]
WelcomeLabel2=This installs the Monitor agent for your Windows account.%n%nAfter installing, you will be asked for the server address, then shown a notice explaining what is recorded and that the server's admin can see it. Nothing is recorded until you accept that notice and log in.%n%nThen the Monitor icon appears in the system tray (click the ^ arrow if it is hidden): it shows whether recording is on, and its menu has Pause, Log out and Open dashboard.

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Run]
; Stop an older running copy before files are replaced is handled in [Code].
; setup = server address (window), browser host for every installed browser,
; at-sign-in task running the tray app; the tray then shows consent + login.
Filename: "{app}\monitor-agentw.exe"; Parameters: "setup"; Description: "Set up the agent now (server address, consent, login)"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\monitor-agent.exe"; Parameters: "service uninstall"; Flags: runhidden; RunOnceId: "RemoveTask"
Filename: "{app}\monitor-agent.exe"; Parameters: "register --uninstall"; Flags: runhidden; RunOnceId: "RemoveHost"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { Upgrade: let a running agent flush its events and exit first. }
  if FileExists(ExpandConstant('{app}\monitor-agent.exe')) then
    Exec(ExpandConstant('{app}\monitor-agent.exe'), 'service stop', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode);
  Result := '';
end;
