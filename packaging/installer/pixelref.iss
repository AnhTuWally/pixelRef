; pixelRef per-user installer (Inno Setup 6).
;
; Built by packaging/build_exe.py after the standalone folder and its release zip:
;   ISCC.exe /DAppVersion=1.7.5 /DSourceDir=<repo>\dist\pixelRef /DOutputDir=<repo>\dist packaging\installer\pixelref.iss
;
; Installs for the current user only (no administrator rights) to %LOCALAPPDATA%\Programs\pixelRef. That
; folder is the user's own, so pixelRef's in-app updater can keep replacing its files there. Uses Inno
; Setup's native [Icons] and [Registry] sections to configure the .pxRef association, shortcuts, and
; HKCU\Software\pixelRef\ShellIntegration state matching pixelref/core/winshell.py (Help -> Windows
; Integration...).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\pixelRef"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{6E0B7A52-4C1D-4F7B-9B57-3A2D8F1C9E41}
AppName=pixelRef
AppVersion={#AppVersion}
AppVerName=pixelRef {#AppVersion}
AppPublisher=pixelRef
AppPublisherURL=https://github.com/AnhTuWally/pixelRef
AppSupportURL=https://github.com/AnhTuWally/pixelRef/issues
AppUpdatesURL=https://github.com/AnhTuWally/pixelRef/releases
DefaultDirName={localappdata}\Programs\pixelRef
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=
ChangesAssociations=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=pixelRef-v{#AppVersion}-windows-x64-setup
SetupIconFile=..\..\pixelref\resources\logo.ico
UninstallDisplayIcon={app}\pixelRef.exe
UninstallDisplayName=pixelRef
Compression=lzma2
SolidCompression=no
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\pixelRef"; Filename: "{app}\pixelRef.exe"; WorkingDir: "{app}"; IconFilename: "{app}\pixelRef.exe"; Comment: "pixelRef reference board"
Name: "{userdesktop}\pixelRef"; Filename: "{app}\pixelRef.exe"; WorkingDir: "{app}"; IconFilename: "{app}\pixelRef.exe"; Comment: "pixelRef reference board"; Tasks: desktopicon

[Registry]
; Per-user .pxref file association (mirrors pixelref/core/winshell.py)
Root: HKCU; Subkey: "Software\Classes\.pxref"; ValueType: string; ValueName: ""; ValueData: "pixelRef.Scene"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pxref"; ValueType: string; ValueName: "Content Type"; ValueData: "application/x-pixelref"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pxref"; ValueType: string; ValueName: "PerceivedType"; ValueData: "document"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pxref\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Scene"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty

Root: HKCU; Subkey: "Software\Classes\pixelRef.Scene"; ValueType: string; ValueName: ""; ValueData: "pixelRef Board"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\pixelRef.Scene"; ValueType: string; ValueName: "FriendlyTypeName"; ValueData: "pixelRef Board"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Scene\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\pixelRef.exe"",0"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Scene\shell"; ValueType: string; ValueName: ""; ValueData: "open"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Scene\shell\open"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "pixelRef"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Scene\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\pixelRef.exe"" ""%1"""

Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "pixelRef"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\pixelRef.exe"",0"
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".pxref"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\pixelRef.exe"" ""%1"""

; Sync state with Help -> Windows Integration... and winshell.refresh_if_moved()
Root: HKCU; Subkey: "Software\pixelRef\ShellIntegration"; ValueType: string; ValueName: "Exe"; ValueData: "{app}\pixelRef.exe"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\pixelRef\ShellIntegration"; ValueType: string; ValueName: "StartMenu"; ValueData: "1"
Root: HKCU; Subkey: "Software\pixelRef\ShellIntegration"; ValueType: string; ValueName: "Desktop"; ValueData: "1"; Tasks: desktopicon
Root: HKCU; Subkey: "Software\pixelRef\ShellIntegration"; ValueType: string; ValueName: "Desktop"; ValueData: "0"; Tasks: not desktopicon

[Run]
Filename: "{app}\pixelRef.exe"; Description: "Launch pixelRef"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Files an in-app update added after installing (the installer didn't put them there). The user's own
; things beside the program (portable.toml, user-data\) are left alone.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\.pixelref-update"
Type: files; Name: "{app}\release-inventory.json"
