; Inno Setup script for HyperFetch.
; Build with: iscc installer.iss   (after build.ps1 has produced dist\HyperFetch)

#define AppName "HyperFetch"
; Overridable from the command line: iscc /DAppVersion=2.0.0 installer.iss
; Where the PyInstaller output lives, and where the installer is written.
; Both overridable, because the build refuses to run inside a synced folder and
; therefore produces its dist somewhere else entirely:
;   iscc /DSourceDir=<full path to dist\HyperFetch> installer.iss
#ifndef SourceDir
  #define SourceDir "dist\HyperFetch"
#endif
#ifndef OutDir
  #define OutDir "dist\installer"
#endif
#ifndef AppVersion
  #define AppVersion "2.8.11"
#endif
#define AppPublisher "HyperFetch"
#define AppExe "HyperFetch.exe"

[Setup]
AppId={{8F3C1A92-5D44-4E27-9C61-2B7A0E5F1D33}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL=https://tanumay-deb.github.io/HyperFetch/
AppSupportURL=https://github.com/tanumay-deb/HyperFetch/issues
AppUpdatesURL=https://github.com/tanumay-deb/HyperFetch/releases/latest
; Listed as "HyperFetch", not "HyperFetch version 2.7.1": the version has its
; own column, and it is the name winget matches the package by
; (tools/winget_manifest.py).
UninstallDisplayName={#AppName}
; What the setup exe says about itself. It said nothing: no company, no
; product, version 0.0.0.0 - and it is the first file a download scanner sees.
VersionInfoVersion={#AppVersion}
VersionInfoProductVersion={#AppVersion}
VersionInfoCompany={#AppPublisher}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
VersionInfoCopyright=Copyright (c) 2026 Tanumay Goswami. MIT License.
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
UninstallDisplayIcon={app}\{#AppExe}
OutputDir={#OutDir}
OutputBaseFilename=HyperFetch-{#AppVersion}-setup
SetupIconFile=assets\icon.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesAssociations=yes
; Installing over a RUNNING HyperFetch silently did nothing: Windows locks
; HyperFetch.exe, Inno skipped the locked file but still wrote the uninstall
; entry — so Programs and Features reported the new version while the old
; binary kept running, and shipped fixes never reached the user.
; AppMutex makes Setup detect the running app and ask to close it first;
; CloseApplications lets the Restart Manager do that automatically.
AppMutex=Global\HyperFetch.Running
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"
Name: "startup"; Description: "Start {#AppName} when Windows starts"; GroupDescription: "Startup:"; Flags: unchecked
Name: "assoc"; Description: "Open &.torrent files and magnet: links with {#AppName}"; GroupDescription: "File associations:"

[Registry]
; .torrent file type (shown with the app icon, opens in HyperFetch)
Root: HKA; Subkey: "Software\Classes\.torrent\OpenWithProgids"; ValueType: string; ValueName: "HyperFetch.torrent"; ValueData: ""; Flags: uninsdeletevalue; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\HyperFetch.torrent"; ValueType: string; ValueName: ""; ValueData: "BitTorrent File"; Flags: uninsdeletekey; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\HyperFetch.torrent\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExe},0"; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\HyperFetch.torrent\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: assoc
; Without a MultiSelectModel, Explorer hides Open once more than 15 files are
; selected: twenty .torrent files opened at once did nothing (2026-12-01)
Root: HKA; Subkey: "Software\Classes\HyperFetch.torrent\shell\open"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: assoc
; magnet: protocol
Root: HKA; Subkey: "Software\Classes\magnet"; ValueType: string; ValueName: ""; ValueData: "URL:magnet"; Flags: uninsdeletekey; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\magnet"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\magnet\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExe},0"; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\magnet\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: assoc

[Files]
; the whole PyInstaller onedir tree
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: startup

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
