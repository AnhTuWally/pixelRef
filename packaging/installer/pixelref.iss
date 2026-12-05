; pixelRef per-user installer (Inno Setup 6).
;
; Built by packaging/build_exe.py after the standalone folder and its release zip:
;   ISCC.exe /DAppVersion=1.5.7 /DSourceDir=<repo>\dist\pixelRef /DOutputDir=<repo>\dist packaging\installer\pixelref.iss
;
; Installs for the current user only (no administrator rights) to %LOCALAPPDATA%\Programs\pixelRef. That
; folder is the user's own, so pixelRef's in-app updater can keep replacing its files there. The .pxRef
; association and the Start menu / desktop shortcuts are made by pixelRef itself
; (pixelref-cli shell register, see pixelref/core/winshell.py), exactly as the first-launch offer
; makes them for the zip, and removed the same way on uninstall.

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
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Run]
; The association and the Start menu shortcut always; the desktop shortcut when its task was chosen.
Filename: "{app}\pixelref-cli.exe"; Parameters: "shell register --exe ""{app}\pixelRef.exe"" --desktop"; \
  Flags: runhidden waituntilterminated; Tasks: desktopicon; StatusMsg: "Setting up .pxRef files and shortcuts..."
Filename: "{app}\pixelref-cli.exe"; Parameters: "shell register --exe ""{app}\pixelRef.exe"""; \
  Flags: runhidden waituntilterminated; Tasks: not desktopicon; StatusMsg: "Setting up .pxRef files and shortcuts..."
Filename: "{app}\pixelRef.exe"; Description: "Launch pixelRef"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\pixelref-cli.exe"; Parameters: "shell unregister"; Flags: runhidden waituntilterminated; \
  RunOnceId: "pixelRefShellUnregister"

[UninstallDelete]
; Files an in-app update added after installing (the installer didn't put them there). The user's own
; things beside the program (portable.toml, user-data\) are left alone.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\.pixelref-update"
Type: files; Name: "{app}\release-inventory.json"
