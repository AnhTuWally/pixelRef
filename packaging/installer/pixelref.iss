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

; "Open with" for the media types a board can hold: MEDIA_EXTS in winshell.py (a test compares the two).
; The types' default values are never written, so nobody's default app changes. Uninstalling undoes these
; lines last to first: our value and the OpenWithProgids key go before the (then maybe empty) type's key.
Root: HKCU; Subkey: "Software\Classes\pixelRef.Media"; ValueType: string; ValueName: ""; ValueData: "pixelRef Media"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\pixelRef.Media"; ValueType: string; ValueName: "FriendlyTypeName"; ValueData: "pixelRef Media"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Media\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\pixelRef.exe"",0"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Media\shell"; ValueType: string; ValueName: ""; ValueData: "open"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Media\shell\open"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "pixelRef"
Root: HKCU; Subkey: "Software\Classes\pixelRef.Media\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\pixelRef.exe"" ""%1"""

Root: HKCU; Subkey: "Software\Classes\.png"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.png\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.jpg"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.jpg\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.jpeg"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.jpeg\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.webp"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.webp\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.gif"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.gif\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.bmp"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.bmp\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.tif"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.tif\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.tiff"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.tiff\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.exr"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.exr\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.hdr"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.hdr\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pic"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pic\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pfm"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pfm\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.dpx"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.dpx\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.cin"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.cin\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.mp4"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.mp4\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.mov"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.mov\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.m4v"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.m4v\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.avi"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.avi\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.mkv"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.mkv\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.webm"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.webm\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.wmv"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.wmv\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.obj"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.obj\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.glb"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.glb\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.gltf"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.gltf\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.stl"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.stl\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.ply"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.ply\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.abc"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.abc\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.md"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.md\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.markdown"; ValueType: none; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.markdown\OpenWithProgids"; ValueType: string; ValueName: "pixelRef.Media"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty

Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".png"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".jpg"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".jpeg"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".webp"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".gif"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".bmp"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".tif"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".tiff"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".exr"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".hdr"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".pic"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".pfm"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".dpx"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".cin"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".mp4"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".mov"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".m4v"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".avi"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".mkv"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".webm"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".wmv"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".obj"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".glb"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".gltf"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".stl"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".ply"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".abc"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".md"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\pixelRef.exe\SupportedTypes"; ValueType: string; ValueName: ".markdown"; ValueData: ""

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
