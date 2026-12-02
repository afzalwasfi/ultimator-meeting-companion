; Installer for Ultimator Meeting Companion (Inno Setup 6). Build: packaging\build_installer.bat
; Ships the program + models only: no meetings, settings or accounts. Every install starts
; factory-fresh; user data is created in %LOCALAPPDATA%\Ultimator Meeting Companion on first run.

#define AppName "Ultimator Meeting Companion"
#define AppVersion "1.2.2"
#define AppExe "Ultimator Meeting Companion.exe"
#define DataDir "{localappdata}\Ultimator Meeting Companion"

[Setup]
AppId={{0E9840A5-F03D-4769-86C3-840C4E5AE235}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Afzal
AppCopyright=Made by Afzal
VersionInfoCompany=Afzal
VersionInfoDescription={#AppName} Setup
; Per-user install: no admin prompt
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
OutputDir=output
OutputBaseFilename={#AppName} Setup
SetupIconFile=..\app\static\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
; Windows 10 2004+ (needed to hide the window from screen sharing), 64-bit
MinVersion=10.0.19041
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Close a running copy before installing/uninstalling (mutex created by the app)
AppMutex=UltimatorMeetingCompanion
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; Upgrades: remove the previous version's program files first (user data is elsewhere and kept)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\{#AppName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Real-time AI meeting assistant · Made by Afzal"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; Comment: "Real-time AI meeting assistant · Made by Afzal"

[Run]
Filename: "{app}\{#AppExe}"; Description: "Open {#AppName} now"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Id = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasWebView2: Boolean;
var v: String;
begin
  Result :=
    (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2Id, 'pv', v) and (v <> '') and (v <> '0.0.0.0')) or
    (RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2Id, 'pv', v) and (v <> '') and (v <> '0.0.0.0')) or
    (RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\' + WebView2Id, 'pv', v) and (v <> '') and (v <> '0.0.0.0'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
var ErrorCode: Integer;
begin
  // The app window is drawn by Microsoft Edge WebView2 (built into Windows 11 and most Windows 10 PCs).
  if (CurStep = ssPostInstall) and (not HasWebView2) and (not WizardSilent) then
    if MsgBox('This PC is missing the Microsoft Edge WebView2 Runtime, which the app window needs.' + #13#10#13#10 +
              'Open the free Microsoft download page now?', mbConfirmation, MB_YESNO) = IDYES then
      ShellExec('open', 'https://go.microsoft.com/fwlink/p/?LinkId=2124703', '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and DirExists(ExpandConstant('{#DataDir}')) and (not UninstallSilent) then
    if MsgBox('Also delete your meetings, notes and settings?' + #13#10#13#10 +
              'Choose No to keep them for a future reinstall.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(ExpandConstant('{#DataDir}'), True, True, True);
end;
