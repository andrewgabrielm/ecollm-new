; Inno Setup script for the ecolm desktop app.
; Build with desktop\build-installer.cmd -> dist\installer\ecolm-setup-<version>.exe
;
; Per-user install (no admin prompt) into %LOCALAPPDATA%\Programs\ecolm.
; App data lives separately in %LOCALAPPDATA%\ecolm and is kept on uninstall
; unless the user explicitly chooses to delete it.

#define AppName "ecolm"
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6F1E3B7A-2C4D-4E8F-9A1B-3C0E1A7D5B70}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=ecolm (local build)
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist\installer
OutputBaseFilename=ecolm-setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\ecolm.exe
UninstallDisplayName={#AppName}
; Refuse to install/uninstall over a running copy (same mutex the app holds).
AppMutex=Local\ecolm-desktop-single-instance
CloseApplications=yes
SetupLogging=yes
SetupIconFile=ecolm.ico

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked
Name: "mockicon"; Description: "Add a Start-menu shortcut for &demo mode (synthetic models, no Ollama needed)"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\ecolm\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\ecolm.exe"
Name: "{group}\{#AppName} (demo mode)"; Filename: "{app}\ecolm.exe"; Parameters: "--mock --data-dir ""{localappdata}\{#AppName}-demo"""; Tasks: mockicon
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\ecolm.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ecolm.exe"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
function OllamaInstalled(): Boolean;
var
  ResultCode: Integer;
begin
  Result := FileExists(ExpandConstant('{localappdata}\Programs\Ollama\ollama.exe'))
    or FileExists(ExpandConstant('{pf}\Ollama\ollama.exe'))
    or (Exec(ExpandConstant('{cmd}'), '/C where ollama >nul 2>nul', '', SW_HIDE,
             ewWaitUntilTerminated, ResultCode) and (ResultCode = 0));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not WizardSilent() and not OllamaInstalled() then
    MsgBox('Ollama was not found on this computer.' + #13#10#13#10 +
      'ecolm runs your local models through Ollama. Install it from https://ollama.com, ' +
      'then pull a model (for example: ollama pull qwen2.5:1.5b).' + #13#10#13#10 +
      'Until then ecolm opens but reports that no local models are available. ' +
      'The "demo mode" shortcut works without Ollama.', mbInformation, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\{#AppName}');
    if DirExists(DataDir) and not UninstallSilent() then
      if MsgBox('Also delete your ecolm data?' + #13#10#13#10 +
          'This permanently removes your accounts, conversations, settings and saved ' +
          'cloud keys in:' + #13#10 + DataDir + #13#10#13#10 +
          'Choose No to keep them for a later reinstall.',
          mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(DataDir, True, True, True);
        DelTree(ExpandConstant('{localappdata}\{#AppName}-demo'), True, True, True);
      end;
  end;
end;
