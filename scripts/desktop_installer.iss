; Installer for the Windows desktop app. scripts/build_downloads.py fills in
; Version, Arch, Source, Icon and License, and compiles it with Inno Setup 6.
[Setup]
; Never change AppId: it is how a newer version finds and replaces an older one.
AppId={{6B0E8B5A-3C0F-4B8E-9C55-7D1B5A4F2E10}
AppName=PrintBridge
AppVersion={#Version}
AppVerName=PrintBridge {#Version}
AppPublisher=PrintBridge
AppPublisherURL=https://github.com/Evalote/PrintBridge
VersionInfoVersion={#Version}
DefaultDirName={autopf}\PrintBridge
DisableProgramGroupPage=yes
LicenseFile={#License}
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\PrintBridge.exe
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
; Program Files, so that only an administrator can change a program that asks
; for administrator rights.
PrivilegesRequired=admin
#if Arch == "arm64"
ArchitecturesAllowed=arm64
ArchitecturesInstallIn64BitMode=arm64
#else
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#endif

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; Files of an older version that the new one no longer has.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\PrintBridge"; Filename: "{app}\PrintBridge.exe"
Name: "{autodesktop}\PrintBridge"; Filename: "{app}\PrintBridge.exe"; Tasks: desktopicon

[Run]
; For printers that an earlier version added. Does nothing if there are none.
Filename: "{app}\PrintBridge.exe"; Parameters: "--set-up-job-reports"; Flags: runhidden
Filename: "{app}\PrintBridge.exe"; Description: "{cm:LaunchProgram,PrintBridge}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\schtasks.exe"; Parameters: "/end /tn ""PrintBridge print jobs"""; Flags: runhidden; RunOnceId: "EndJobReports"
Filename: "{sys}\schtasks.exe"; Parameters: "/delete /tn ""PrintBridge print jobs"" /f"; Flags: runhidden; RunOnceId: "DeleteJobReports"

[Code]
// The task that reports print jobs may be running, which would keep files in use.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\schtasks.exe'), '/end /tn "PrintBridge print jobs"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;
