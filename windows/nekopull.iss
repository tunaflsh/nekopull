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
Name: "autostart"; Description: "Start nekopull daemon at logon"; GroupDescription: "Additional options:"
Name: "createconfig"; Description: "Create initial config.toml (skipped if it already exists)"; GroupDescription: "Additional options:"

[Files]
Source: "..\dist\nekopull\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\config.example.toml"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "nekopull"; ValueData: """{app}\nekopullw.exe"" daemon"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{userappdata}\nekopull\config.toml"; Description: "Open config.toml to add shows"; Flags: postinstall shellexec skipifsilent nowait; Check: ConfigFileExists

[Code]
var
  ClientPage: TInputQueryWizardPage;
  DefaultsPage: TInputQueryWizardPage;
  OptionsPage: TInputOptionWizardPage;

function ConfigFilePath: string;
begin
  Result := ExpandConstant('{userappdata}\nekopull\config.toml');
end;

function ConfigFileExists: Boolean;
begin
  Result := FileExists(ConfigFilePath);
end;

function TomlEscape(const Value: string): string;
begin
  Result := Value;
  StringChangeEx(Result, #13, '', True);
  StringChangeEx(Result, #10, '', True);
  StringChangeEx(Result, '\', '\\', True);
  StringChangeEx(Result, '"', '\"', True);
end;

function TomlStringList(const CSV: string): string;
var
  Rest, Part: string;
  P: Integer;
begin
  Result := '';
  Rest := Trim(CSV);
  while Rest <> '' do
  begin
    P := Pos(',', Rest);
    if P > 0 then
    begin
      Part := Trim(Copy(Rest, 1, P - 1));
      Delete(Rest, 1, P);
    end
    else
    begin
      Part := Trim(Rest);
      Rest := '';
    end;
    if Part = '' then
      continue;
    if Result <> '' then
      Result := Result + ', ';
    Result := Result + '"' + TomlEscape(Part) + '"';
  end;
  Result := '[' + Result + ']';
end;

function TomlIntList(const CSV: string): string;
var
  Rest, Part: string;
  P, Num: Integer;
begin
  Result := '';
  Rest := Trim(CSV);
  while Rest <> '' do
  begin
    P := Pos(',', Rest);
    if P > 0 then
    begin
      Part := Trim(Copy(Rest, 1, P - 1));
      Delete(Rest, 1, P);
    end
    else
    begin
      Part := Trim(Rest);
      Rest := '';
    end;
    if Part = '' then
      continue;
    Num := StrToIntDef(Part, -1);
    if Result <> '' then
      Result := Result + ', ';
    Result := Result + IntToStr(Num);
  end;
  Result := '[' + Result + ']';
end;

function ValidLevelsCSV(const CSV: string): Boolean;
var
  Rest, Part: string;
  P, Num: Integer;
begin
  Result := True;
  Rest := Trim(CSV);
  while Rest <> '' do
  begin
    P := Pos(',', Rest);
    if P > 0 then
    begin
      Part := Trim(Copy(Rest, 1, P - 1));
      Delete(Rest, 1, P);
    end
    else
    begin
      Part := Trim(Rest);
      Rest := '';
    end;
    if Part = '' then
      continue;
    Num := StrToIntDef(Part, -1);
    if (Num < 0) or (Num > 3) then
    begin
      Result := False;
      exit;
    end;
  end;
end;

procedure AddLine(var Lines: TArrayOfString; const Line: string);
var
  N: Integer;
begin
  N := GetArrayLength(Lines);
  SetArrayLength(Lines, N + 1);
  Lines[N] := Line;
end;

function BoolToml(const Value: Boolean): string;
begin
  if Value then
    Result := 'true'
  else
    Result := 'false';
end;

procedure InitializeWizard;
begin
  ClientPage := CreateInputQueryPage(
    wpSelectTasks,
    'Client and API Settings',
    'Configure Transmission RPC and optional nekoBT credentials.',
    'In Transmission, enable Edit -> Preferences -> Remote -> Allow remote access.'
  );
  ClientPage.Add('Transmission RPC URL:', False);
  ClientPage.Add('Transmission username (optional):', False);
  ClientPage.Add('Transmission password (optional):', True);
  ClientPage.Add('Download directory (optional):', False);
  ClientPage.Add('nekoBT API key (optional):', True);
  ClientPage.Values[0] := 'http://127.0.0.1:9091/transmission/rpc';

  DefaultsPage := CreateInputQueryPage(
    ClientPage.ID,
    'Default Filters',
    'Set polling schedule and default episode filters.',
    'These can be overridden per show in config.toml later.'
  );
  DefaultsPage.Add('Poll interval (e.g. 30m, 6h, 1d):', False);
  DefaultsPage.Add('Resolutions (comma-separated, blank for any):', False);
  DefaultsPage.Add('Sub levels 0-3 (comma-separated, blank for any):', False);
  DefaultsPage.Add('Audio languages (comma-separated, blank for any):', False);
  DefaultsPage.Add('Subtitle languages (comma-separated, blank for any):', False);
  DefaultsPage.Values[0] := '1d';
  DefaultsPage.Values[1] := '1080p';
  DefaultsPage.Values[2] := '2, 3';
  DefaultsPage.Values[3] := 'ja';
  DefaultsPage.Values[4] := 'en';

  OptionsPage := CreateInputOptionPage(
    DefaultsPage.ID,
    'Additional Defaults',
    'Choose default download behavior.',
    'Selected options become the [defaults] section of config.toml.',
    False,
    False
  );
  OptionsPage.Add('Put each show in its own subfolder (subdir = true)');
  OptionsPage.Add('Accept season batches (batch = true)');
  OptionsPage.Add('Use private magnets when API key is set (private_magnet = true)');
  OptionsPage.Values[0] := False;
  OptionsPage.Values[1] := False;
  OptionsPage.Values[2] := True;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if (PageID = ClientPage.ID) or (PageID = DefaultsPage.ID) or (PageID = OptionsPage.ID) then
    Result := (not WizardIsTaskSelected('createconfig')) or ConfigFileExists;
end;

function ValidInterval(const Value: string): Boolean;
var
  S, NumPart, Suffix: string;
  I: Integer;
begin
  Result := False;
  S := Trim(LowerCase(Value));
  if Length(S) < 2 then
    exit;
  Suffix := Copy(S, Length(S), 1);
  if (Suffix <> 's') and (Suffix <> 'm') and (Suffix <> 'h') and (Suffix <> 'd') then
    exit;
  NumPart := Trim(Copy(S, 1, Length(S) - 1));
  if NumPart = '' then
    exit;
  for I := 1 to Length(NumPart) do
  begin
    if (NumPart[I] < '0') or (NumPart[I] > '9') then
      exit;
  end;
  Result := StrToIntDef(NumPart, 0) > 0;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = DefaultsPage.ID then
  begin
    if not ValidInterval(DefaultsPage.Values[0]) then
    begin
      MsgBox('Poll interval must be a positive number followed by s, m, h, or d (e.g. 30m, 6h, 1d).', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if not ValidLevelsCSV(DefaultsPage.Values[2]) then
    begin
      MsgBox('Sub levels must be comma-separated integers between 0 and 3.', mbError, MB_OK);
      Result := False;
      exit;
    end;
  end;
end;

procedure WriteInitialConfig;
var
  Lines: TArrayOfString;
  ConfigPath, ConfigDir, ApiKey, Interval, Url, DlDir, User, Pass: string;
  Levels, Audio, Subs: string;
begin
  ConfigPath := ConfigFilePath;
  if FileExists(ConfigPath) then
    exit;
  ConfigDir := ExtractFileDir(ConfigPath);
  ForceDirectories(ConfigDir);

  SetArrayLength(Lines, 0);
  ApiKey := Trim(ClientPage.Values[4]);
  if ApiKey <> '' then
    AddLine(Lines, 'apikey = "' + TomlEscape(ApiKey) + '"')
  else
    AddLine(Lines, '# apikey = "..."   # optional; moved to Credential Manager on first run/verify');

  Interval := LowerCase(Trim(DefaultsPage.Values[0]));
  if not ValidInterval(Interval) then
    Interval := '1d';
  AddLine(Lines, 'interval = "' + TomlEscape(Interval) + '"');
  AddLine(Lines, '');

  AddLine(Lines, '[defaults]');
  Levels := Trim(DefaultsPage.Values[2]);
  if Levels <> '' then
    AddLine(Lines, 'levels = ' + TomlIntList(Levels));
  AddLine(Lines, 'resolutions = ' + TomlStringList(LowerCase(DefaultsPage.Values[1])));
  Audio := Trim(DefaultsPage.Values[3]);
  if Audio <> '' then
    AddLine(Lines, 'audio = ' + TomlStringList(LowerCase(Audio)));
  Subs := Trim(DefaultsPage.Values[4]);
  if Subs <> '' then
    AddLine(Lines, 'subs = ' + TomlStringList(LowerCase(Subs)));
  AddLine(Lines, 'batch = ' + BoolToml(OptionsPage.Values[1]));
  AddLine(Lines, 'private_magnet = ' + BoolToml(OptionsPage.Values[2]));
  AddLine(Lines, 'subdir = ' + BoolToml(OptionsPage.Values[0]));
  AddLine(Lines, '');

  AddLine(Lines, '[client]');
  AddLine(Lines, 'type = "transmission"');
  Url := Trim(ClientPage.Values[0]);
  if Url = '' then
    Url := 'http://127.0.0.1:9091/transmission/rpc';
  AddLine(Lines, 'url = "' + TomlEscape(Url) + '"');
  DlDir := Trim(ClientPage.Values[3]);
  if DlDir <> '' then
    AddLine(Lines, 'download_dir = "' + TomlEscape(DlDir) + '"');
  User := Trim(ClientPage.Values[1]);
  if User <> '' then
    AddLine(Lines, 'username = "' + TomlEscape(User) + '"');
  Pass := ClientPage.Values[2];
  if Pass <> '' then
    AddLine(Lines, 'password = "' + TomlEscape(Pass) + '"');
  AddLine(Lines, '');

  AddLine(Lines, '# Find show ids with: nekopull lookup "title"');
  AddLine(Lines, '# Or add shows from the CLI: nekopull add s1539 --title "Dusk Beyond the End of the World"');
  AddLine(Lines, '# [[show]]');
  AddLine(Lines, '# media_id = "s1539"');
  AddLine(Lines, '# title = "Dusk Beyond the End of the World"');

  SaveStringsToUTF8FileWithoutBOM(ConfigPath, Lines, False);
end;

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
  RootKey := HKEY_CURRENT_USER;
  Subkey := 'Environment';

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
  if CurStep = ssPostInstall then
  begin
    if WizardIsTaskSelected('addtopath') then
      UpdatePath(ExpandConstant('{app}'), True);
    if WizardIsTaskSelected('createconfig') then
      WriteInitialConfig;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    UpdatePath(ExpandConstant('{app}'), False);
end;
