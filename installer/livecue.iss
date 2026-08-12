; Inno Setup 6 script for LiveCue EQ.
;
; Build locally (from the repo root or the installer\ folder):
;     iscc installer\livecue.iss
; Override the version from CI:
;     iscc /DMyAppVersion=1.2.3 installer\livecue.iss
;
; All Source paths below are relative to THIS file's folder (installer\),
; hence ..\dist and ..\assets.

#define MyAppName "LiveCue EQ"
#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif
#define MyAppPublisher "LiveCue EQ contributors"
#define MyAppExeName "LiveCueEQ.exe"

[Setup]
; A stable AppId ties installs, upgrades and the uninstaller together.
; Never change it once the app has shipped.
AppId={{7C0E5B2A-3D4F-4A61-9B8C-2E1F6A9D5C34}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\LiveCue EQ
DefaultGroupName=LiveCue EQ
PrivilegesRequired=lowest
OutputBaseFilename=LiveCueEQ-Setup-{#MyAppVersion}
OutputDir=Output
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\livecue.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\LiveCueEQ\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\LiveCue EQ"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\LiveCue EQ"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

; ---------------------------------------------------------------------------
; Uninstall policy
; ---------------------------------------------------------------------------
; The installer only ever writes into {app} (see [Files]), so uninstalling only
; removes what we installed there, plus the shortcuts created above.
;
; IMPORTANT: There is deliberately NO [UninstallDelete] section. Users' per-show
; ".eqshow.json" files live next to their audio, inside the user's own folders,
; and NEVER under {app}. A normal uninstall therefore never touches them.
; Do NOT add any [UninstallDelete] rule that reaches into user or audio folders:
; user show data must always survive an uninstall or reinstall.
