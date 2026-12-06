#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{8E5A2C94-9D4E-4B1F-8A72-3C7E6A94F21B}
AppName=nekopull
AppVersion={#AppVersion}
AppPublisher=nekopull
AppPublisherURL=https://github.com/tunaflsh/nekopull
AppSupportURL=https://github.com/tunaflsh/nekopull/issues
DefaultDirName={autopf}\nekopull
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes
OutputDir=..\dist
OutputBaseFilename=nekopull-{#AppVersion}-setup
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "addtopath"; Description: "Add nekopull to PATH"; GroupDescription: "Additional options:"
Name: "autostart"; Description: "Start nekopull daemon at logon"; GroupDescription: "Additional options:"; Flags: unchecked

[Files]
Source: "..\dist\nekopull\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\config.example.toml"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "nekopull"; ValueData: """{app}\nekopullw.exe"" daemon"; Flags: uninsdeletevalue; Tasks: autostart

[Code]
function NormalizePathEntry(const Value: string): string;
begin
  Result := Trim(Value);
  while (Length(Result) > 1) and (Result[Length(Result)] = '\') do
  begin
    if (Length(Result) = 3) and (Result[2] = ':') then
      break;
    Delete(Result, Length(Result), 1);
  end;
end;

procedure UpdatePath(const TargetDir: string; const Add: Boolean);
var
  RootKey: Integer;
  Subkey, Current, NormalizedTarget, Segment, Updated: string;
  P: Integer;
  Found: Boolean;
begin
  if IsAdminInstallMode then
  begin
    RootKey := HKEY_LOCAL_MACHINE;
    Subkey := 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment';
  end
  else
  begin
    RootKey := HKEY_CURRENT_USER;
    Subkey := 'Environment';
  end;

  Current := '';
  if not RegQueryStringValue(RootKey, Subkey, 'Path', Current) then
  begin
    if RegValueExists(RootKey, Subkey, 'Path') then
      exit;
    Current := '';
  end;

  NormalizedTarget := NormalizePathEntry(TargetDir);
  Updated := '';
  Found := False;

  while Current <> '' do
  begin
    P := Pos(';', Current);
    if P > 0 then
    begin
      Segment := Copy(Current, 1, P - 1);
      Delete(Current, 1, P);
    end
    else
    begin
      Segment := Current;
      Current := '';
    end;

    if Trim(Segment) = '' then
      continue;

    if CompareText(NormalizePathEntry(Segment), NormalizedTarget) = 0 then
    begin
      Found := True;
      if not Add then
        continue;
    end;

    if Updated <> '' then
      Updated := Updated + ';' + Segment
    else
      Updated := Segment;
  end;

  if ((not Add) and (not Found)) or (Add and Found) then
    exit;

  if Add then
  begin
    if Updated <> '' then
      Updated := Updated + ';' + NormalizedTarget
    else
      Updated := NormalizedTarget;
  end;

  RegWriteExpandStringValue(RootKey, Subkey, 'Path', Updated);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('addtopath') then
    UpdatePath(ExpandConstant('{app}'), True);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    UpdatePath(ExpandConstant('{app}'), False);
end;
