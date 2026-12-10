; Yu-Gi-Oh! Collection for Windows: the installer (Inno Setup 6.7). Built by tools\build_installer.py, which puts the
; app, its own Python, the light packages and the notices in build\stage, draws the pictures in build\art and runs:
;   ISCC.exe /DAppVersion=1.0.0 /DStage=<build\stage> /DOutDir=<dist> /DWizardImages=<...> /DWizardSmallImages=<...>
;
; Installs for this Windows user only, without asking for an administrator: %LOCALAPPDATA%\Programs\Yugioh Collection.
; The data folder (collection, pictures, backups) is %LOCALAPPDATA%\Yugioh_Collection\data, made by the app itself;
; uninstalling never deletes it and says where it is.
; Silent install (tests): YugiohCollection-Setup-1.0.0.exe /VERYSILENT /SUPPRESSMSGBOXES /NOICONS /DIR=<folder>
;   /MERGETASKS="!desktopicon,!scanner"

#define AppName "Yu-Gi-Oh! Collection"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef Stage
  #define Stage "..\build\stage"
#endif
#ifndef OutDir
  #define OutDir "..\dist"
#endif
#define Pyw "{app}\python\pythonw.exe"
#define Repo "https://github.com/mAgNiFiCeNtTaCo/Yugioh_Collection"

[Setup]
AppId={{D746F669-0506-4713-BA87-E7FB1654AD17}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=mAgNiFiCeNtTaCo
AppPublisherURL={#Repo}
AppSupportURL={#Repo}/issues
AppUpdatesURL={#Repo}/releases
AppComments=Your Yu-Gi-Oh! TCG collection, costs, sales and price estimates, kept on this PC.
AppCopyright=Free under the MIT licence
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} installer
DefaultDirName={autopf}\Yugioh Collection
DefaultGroupName={#AppName}
AllowNoIcons=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
PrivilegesRequired=lowest
UsedUserAreasWarning=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutDir}
OutputBaseFilename=YugiohCollection-Setup-{#AppVersion}
SetupIconFile={#Stage}\assets\app.ico
UninstallDisplayIcon={app}\assets\app.ico
UninstallDisplayName={#AppName}
WizardStyle=modern dark polar hidebevels
#ifdef WizardImages
WizardImageFile={#WizardImages}
WizardSmallImageFile={#WizardSmallImages}
#endif
WizardImageBackColor=#0c0f1d
WizardSmallImageBackColor=#0c0f1d
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WelcomeLabel1=Welcome to Yu-Gi-Oh! Collection
WelcomeLabel2=Keep your Yu-Gi-Oh! cards on your own PC: scan or search a card, confirm the exact printing, and keep what you paid and what you sold.%nEvery price says where it came from, and the app shows what your collection is worth over time.%n%nVersion {#AppVersion}. It installs for you only and needs no administrator.
FinishedHeadingLabel=Yu-Gi-Oh! Collection is installed
FinishedLabelNoIcons=The first time it opens, the Getting Started screen downloads the card list, prices and card pictures (and the card scanner, if you chose it). You can use the app while it works.
FinishedLabel=The first time it opens, the Getting Started screen downloads the card list, prices and card pictures (and the card scanner, if you chose it). You can use the app while it works.

[Tasks]
Name: "desktopicon"; Description: "Put a Yu-Gi-Oh! Collection icon on the desktop"; GroupDescription: "Shortcuts:"
Name: "scanner"; Description: "Download the card scanner too (about 1 GB)"; GroupDescription: "The card scanner reads cards from your photos. Without it you add cards by search, and you can add it later:"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{#Pyw}"; Parameters: """{app}\launch.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\app.ico"; Comment: "Open Yu-Gi-Oh! Collection"; AppUserModelID: "YugiohCollection.App"
Name: "{group}\Stop {#AppName}"; Filename: "{#Pyw}"; Parameters: """{app}\launch.pyw"" --stop --only-this-copy"; WorkingDir: "{app}"; IconFilename: "{app}\assets\app.ico"; Comment: "Stop Yu-Gi-Oh! Collection running in the background (everything is saved)"
Name: "{autodesktop}\{#AppName}"; Filename: "{#Pyw}"; Parameters: """{app}\launch.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\app.ico"; Comment: "Open Yu-Gi-Oh! Collection"; AppUserModelID: "YugiohCollection.App"; Tasks: desktopicon

[Run]
Filename: "{#Pyw}"; Parameters: """{app}\launch.pyw"""; WorkingDir: "{app}"; Description: "Open Yu-Gi-Oh! Collection now"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; What the app adds after installing: the card scanner (pip), compiled Python files and the installer's answers.
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\ygocol"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: files; Name: "{app}\install.json"
Type: dirifempty; Name: "{app}"

[Code]
function DataDir: String;
begin
  Result := ExpandConstant('{localappdata}\Yugioh_Collection\data');
end;

{ Stop the app when it runs from this folder (an update or uninstall must replace its files). Another copy of the
  app on this PC (a different folder) is left running: launch.pyw checks which copy answers. }
procedure StopThisCopy;
var
  Code: Integer;
begin
  if FileExists(ExpandConstant('{app}\python\python.exe')) and FileExists(ExpandConstant('{app}\launch.pyw')) then
    Exec(ExpandConstant('{app}\python\python.exe'), '"' + ExpandConstant('{app}\launch.pyw') + '" --stop --quiet --only-this-copy',
      ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  StopThisCopy;
end;

function TrueFalse(Value: Boolean): String;
begin
  if Value then Result := 'true' else Result := 'false';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { The app reads this at its first start: the scanner tick box is acted on by the Getting Started screen. }
  if CurStep = ssPostInstall then
    SaveStringToFile(ExpandConstant('{app}\install.json'),
      '{"version": "{#AppVersion}", "scanner": ' + TrueFalse(WizardIsTaskSelected('scanner')) + '}' + #13#10, False);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    StopThisCopy;
  if (CurUninstallStep = usPostUninstall) and DirExists(DataDir) and not UninstallSilent then
    MsgBox('Yu-Gi-Oh! Collection is removed.' + #13#10 + #13#10 +
      'Your collection, card pictures and backups were kept. They are in this folder:' + #13#10 + DataDir + #13#10 + #13#10 +
      'Install the app again and it finds them. If you no longer want them, delete that folder yourself.',
      mbInformation, MB_OK);
end;
