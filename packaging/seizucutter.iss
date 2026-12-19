; Inno Setup script for the SeizuCutter Windows installer.
; Build the PyInstaller folder first (dist\seizucutter), then run from the repository root:
;   iscc -DAppVersion=0.9.1 packaging\seizucutter.iss
; The installer is written to dist\SeizuCutter-<version>-setup_win.exe.

#ifndef AppVersion
  #error Pass the version: iscc -DAppVersion=x.y.z packaging\seizucutter.iss
#endif

[Setup]
; Never change the AppId, Windows uses it to recognise an existing installation for updates.
AppId={{216C838E-95C8-472A-A89F-56D1593472A6}
AppName=SeizuCutter
AppVersion={#AppVersion}
AppVerName=SeizuCutter {#AppVersion}
AppPublisher=Seizu
AppPublisherURL=https://github.com/seizu/seizuCutter
AppSupportURL=https://github.com/seizu/seizuCutter/issues
AppUpdatesURL=https://github.com/seizu/seizuCutter/releases
; Default is the user's own program folder, no admin rights needed.
; The first page lets the user switch to an installation for all users (admin).
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\SeizuCutter
DisableDirPage=no
DefaultGroupName=SeizuCutter
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Language follows the Windows display language, no extra question.
ShowLanguageDialog=no
SetupIconFile=seizucutter.ico
UninstallDisplayIcon={app}\seizucutter.exe
UninstallDisplayName=SeizuCutter
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
OutputDir=..\dist
OutputBaseFilename=SeizuCutter-{#AppVersion}-setup_win
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Remove the libraries of the previous version, PyInstaller file names change between versions.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\seizucutter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\SeizuCutter"; Filename: "{app}\seizucutter.exe"
Name: "{autodesktop}\SeizuCutter"; Filename: "{app}\seizucutter.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\seizucutter.exe"; Description: "{cm:LaunchProgram,SeizuCutter}"; Flags: nowait postinstall skipifsilent
