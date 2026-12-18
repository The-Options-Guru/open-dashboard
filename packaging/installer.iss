; The Windows installer: python packaging/build.py --installer (which runs
; this with Inno Setup's ISCC, passing AppVersion from core/version.py).
; Installs build/dist/OpenDashboard/ for the current user only, so it needs
; no administrator. The user's own things are elsewhere
; (%LOCALAPPDATA%\OpenDashboard, keys in Credential Manager) and stay on
; uninstall unless the user asks for them to go.

#ifndef AppVersion
  #error Run through packaging/build.py, which sets AppVersion
#endif
#define Repo ".."
#define Dist Repo + "\build\dist\OpenDashboard"

[Setup]
; Never change: Windows knows the installed app by it, for upgrades and uninstall.
AppId={{5B0E7A52-3C1F-4D7B-9E2A-0D6C8F41A7E3}
AppName=Open Dashboard
AppVersion={#AppVersion}
AppVerName=Open Dashboard {#AppVersion}
AppPublisher=Open Dashboard
DefaultDirName={localappdata}\Programs\Open Dashboard
DefaultGroupName=Open Dashboard
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; No terms pages: the app's first run shows them (web/js/about.js), on the Mac too.
OutputDir={#Repo}\build\installer
OutputBaseFilename=OpenDashboard-{#AppVersion}-Windows-Setup
SetupIconFile={#Repo}\web\favicon.ico
UninstallDisplayIcon={app}\OpenDashboard.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; The dashboard holds this while it runs (packaging/launch.py): setup and the
; uninstaller ask for it to be closed instead of failing on files in use.
AppMutex=OpenDashboard.Running

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[InstallDelete]
; An upgrade replaces the program whole, so no file of an older version lingers.
Type: filesandordirs; Name: "{app}\_internal"
; 0.8.2 was named The Dashboard: its exe and shortcuts.
Type: files; Name: "{app}\TheDashboard.exe"
Type: files; Name: "{autoprograms}\The Dashboard.lnk"
Type: files; Name: "{autodesktop}\The Dashboard.lnk"

[Files]
Source: "{#Dist}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Open Dashboard"; Filename: "{app}\OpenDashboard.exe"
Name: "{autodesktop}\Open Dashboard"; Filename: "{app}\OpenDashboard.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OpenDashboard.exe"; Description: "Start Open Dashboard"; Flags: nowait postinstall skipifsilent
; The app's own update (server/updates.py) runs setup silently with /RELAUNCH:
; the entry above is skipped then, and DeinitializeSetup below starts the app
; again: the new version if Windows will run it, else the old one put back.

[Code]
const
  // Smart App Control can allow this setup but block the app it installs.
  // An update moves the old app aside first, and puts it back when the new
  // one won't run, so the member keeps a working app; the app then says the
  // update didn't install (server/updates.py, _settle).
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{5B0E7A52-3C1F-4D7B-9E2A-0D6C8F41A7E3}_is1';

var
  RemoveUserData: Boolean;
  Previous: String;          // where the old app was moved, while updating
  PreviousVersion: String;   // its version, as Windows lists it
  Installed: Boolean;

// /RELAUNCH: the app started this setup to update itself (server/updates.py).
function Relaunching(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/RELAUNCH') = 0 then
      Result := True;
end;

// The app starts setup and then closes, stopping its recorders first: wait
// for it (up to two minutes), since a silent setup that finds the app
// running gives up (AppMutex above) rather than ask.
function InitializeSetup(): Boolean;
var
  Waited: Integer;
begin
  if Relaunching() then
  begin
    Waited := 0;
    while CheckForMutexes('OpenDashboard.Running') and (Waited < 240) do
    begin
      Sleep(500);
      Waited := Waited + 1;
    end;
    Sleep(1000);
  end;
  Result := True;
end;

// Updating: move the old app aside before anything is replaced. If it can't
// be moved (a file still in use), the update goes ahead without the way back.
procedure CurStepChanged(CurStep: TSetupStep);
var
  App: String;
begin
  if not Relaunching() then
    Exit;
  App := ExpandConstant('{app}');
  if (CurStep = ssInstall) and FileExists(App + '\OpenDashboard.exe') then
  begin
    Previous := App + '.previous';
    if DirExists(Previous) then
      DelTree(Previous, True, True, True);
    RegQueryStringValue(HKCU, UninstallKey, 'DisplayVersion', PreviousVersion);
    if RenameFile(App, Previous) then
      Log('Moved the old app aside to ' + Previous)
    else
    begin
      Log('Could not move the old app aside; updating in place');
      Previous := '';
    end;
  end;
  if CurStep = ssDone then
    Installed := True;
end;

// Whether Windows will run the installed app: its recorder's --help starts
// Python and the bundled libraries, then stops (as packaging/build.py checks).
// Smart App Control can block a new app's first start and allow it seconds
// later (seen 2026-11-16: blocked, then opened by hand 16 s on), so it's
// tried three times, ten seconds apart, before the old app goes back.
function AppRuns(App: String): Boolean;
var
  Code, Attempt: Integer;
begin
  Result := False;
  for Attempt := 1 to 3 do
  begin
    if Attempt > 1 then
      Sleep(10000);
    Result := Exec(App + '\OpenDashboard.exe', 'record --help', App, SW_HIDE, ewWaitUntilTerminated, Code)
              and (Code = 0);
    if Result then
      Exit;
    Log(Format('The installed app did not run (try %d): code %d (%s)', [Attempt, Code, SysErrorMessage(Code)]));
  end;
end;

function PutBack(App: String): Boolean;
begin
  Result := False;
  if (Previous = '') or not DirExists(Previous) then
    Exit;
  if DirExists(App) and not DelTree(App, True, True, True) then
  begin
    Log('Could not remove the new app to put the old one back');
    Exit;
  end;
  Result := RenameFile(Previous, App);
  if Result then
  begin
    Log('Put the old app back');
    if PreviousVersion <> '' then
      RegWriteStringValue(HKCU, UninstallKey, 'DisplayVersion', PreviousVersion);
  end
  else
    Log('Could not put the old app back from ' + Previous);
end;

// Updating, at the very end, whatever happened: start the app again, the new
// one if it runs, otherwise the old one put back.
procedure DeinitializeSetup();
var
  App: String;
  Code: Integer;
begin
  if not Relaunching() then
    Exit;
  try
    App := ExpandConstant('{app}');
  except
    // Setup stopped before it knew where the app is: nothing was touched,
    // and there's no app to start.
    Exit;
  end;
  if Installed and AppRuns(App) then
  begin
    if Previous <> '' then
      DelTree(Previous, True, True, True);
  end
  else
    PutBack(App);
  if not Exec(App + '\OpenDashboard.exe', '', App, SW_SHOWNORMAL, ewNoWait, Code) then
    Log(Format('Could not start the app: code %d (%s)', [Code, SysErrorMessage(Code)]));
end;

function InitializeUninstall(): Boolean;
begin
  RemoveUserData := (not UninstallSilent) and
    (MsgBox('Also remove your settings, saved connections and their keys, and recorded data?' + #13#10#13#10 +
            'Choose No to keep them for a later install. They are in ' +
            ExpandConstant('{localappdata}\OpenDashboard') + ' and Windows Credential Manager.',
            mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES);
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
begin
  // Before the program's files go: the exe does the removing (packaging/launch.py).
  if (CurUninstallStep = usUninstall) and RemoveUserData then
    Exec(ExpandConstant('{app}\OpenDashboard.exe'), 'forget', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;
