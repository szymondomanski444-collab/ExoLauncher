; Instalator ExoLauncher (Inno Setup 6).
; Budowany w CI z folderu dist\ExoLauncher (wynik PyInstallera w trybie --onedir).

#define MyAppName "ExoLauncher"
#define MyAppVersion "1.0.0"
#define MyAppExe "ExoLauncher.exe"

[Setup]
AppId={{8F2C6B1E-4A9D-4C7B-9E21-6A0B3C5D7E91}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Exo
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExe}
OutputDir=dist
OutputBaseFilename=ExoLauncher-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Instalacja bez uprawnień administratora (do folderu użytkownika), z możliwością wyboru.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

[Tasks]
Name: "desktopicon"; Description: "Utwórz skrót na pulpicie"; GroupDescription: "Skróty:"

[Files]
Source: "dist\ExoLauncher\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\Odinstaluj {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "Uruchom {#MyAppName}"; Flags: nowait postinstall skipifsilent
