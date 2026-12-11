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
Name: "addtopath"; Description: "Add nekopull to PATH (reopen terminals to take effect)"; GroupDescription: "Additional options:"
Name: "autostart"; Description: "Start nekopull daemon at logon"; GroupDescription: "Additional options:"
Name: "createconfig"; Description: "Create initial config.toml"; GroupDescription: "Additional options:"; Check: not ConfigFileExists

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\nekopull\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs restartreplace
Source: "..\config.example.toml"; DestDir: "{app}"; Flags: ignoreversion restartreplace
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion restartreplace

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "nekopull"; ValueData: """{app}\nekopullw.exe"" daemon"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\nekopullw.exe"; Parameters: "daemon"; StatusMsg: "Restarting nekopull daemon..."; Flags: nowait; Check: WasDaemonRunning
Filename: "{win}\notepad.exe"; Parameters: """{userappdata}\nekopull\config.toml"""; Description: "Open config.toml in Notepad to add shows"; Flags: postinstall skipifsilent nowait; Check: WasConfigCreated
Filename: "{app}\nekopullw.exe"; Parameters: "daemon"; Description: "Start nekopull daemon"; Flags: postinstall skipifsilent nowait; Check: ShouldOfferStartDaemon

[Code]
var
  ClientPage: TInputQueryWizardPage;
  DefaultsPage: TInputQueryWizardPage;
  OptionsPage: TInputOptionWizardPage;
  ConfigCreated: Boolean;
  DaemonWasRunning: Boolean;

function ConfigFilePath: string;
begin
  Result := ExpandConstant('{userappdata}\nekopull\config.toml');
end;

function ConfigFileExists: Boolean;
begin
  Result := FileExists(ConfigFilePath);
end;

function WasConfigCreated: Boolean;
begin
  Result := ConfigCreated;
end;

function WasDaemonRunning: Boolean;
begin
  Result := DaemonWasRunning;
end;

function ShouldOfferStartDaemon: Boolean;
begin
  Result := (not DaemonWasRunning) and WizardIsTaskSelected('autostart');
end;

function StopDaemon: Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  if Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM nekopullw.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    if ResultCode = 0 then
    begin
      Result := True;
      Sleep(300);
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  DaemonWasRunning := StopDaemon;
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopDaemon;
  Result := True;
end;

function TomlEscape(const Value: string): string;
var
  I, Code: Integer;
  C: Char;
  HexDigits: string;
begin
  HexDigits := '0123456789abcdef';
  Result := '';
  for I := 1 to Length(Value) do
  begin
    C := Value[I];
    Code := Ord(C);
    if C = '\' then
      Result := Result + '\\'
    else if C = '"' then
      Result := Result + '\"'
    else if (C = #13) or (C = #10) then
      continue
    else if (Code < 32) or (Code = 127) then
      Result := Result + '\u00' + HexDigits[(Code div 16) + 1] + HexDigits[(Code mod 16) + 1]
    else
      Result := Result + C;
  end;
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
  P: Integer;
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
    if (Part <> '0') and (Part <> '1') and (Part <> '2') and (Part <> '3') then
    begin
      Result := False;
      exit;
    end;
  end;
end;

function ValidResolutionCode(const Code: string): Boolean;
var
  KnownResolutions: string;
begin
  KnownResolutions := '|2160p|1440p|1080p|720p|576p|480p|';
  Result := (Code <> '') and (Pos('|', Code) = 0) and (Pos('|' + LowerCase(Code) + '|', KnownResolutions) > 0);
end;

function ValidResolutionsCSV(const CSV: string): Boolean;
var
  Rest, Part: string;
  P: Integer;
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
    if not ValidResolutionCode(Part) then
    begin
      Result := False;
      exit;
    end;
  end;
end;

function ValidLanguageCode(const Code: string): Boolean;
var
  KnownLanguages: string;
begin
  KnownLanguages :=
    '|ja|en|enm|af|sq|ar|eu|bn|bs|bg|my|yue|ca|kw|hr|cs|da|nl|eo|et|fi|fil|gd|gl|' +
    'ka|de|el|gu|he|hi|hu|is|id|ga|it|jv|kn|kk|ko|la|lv|lt|mk|ms|ml|mt|zh|mr|mn|' +
    'ne|no|fa|pl|pa|ro|ru|sr|si|sk|sl|sv|ta|te|th|tr|uk|ur|vi|zxx|zh-hans|' +
    'zh-hant|fr-fr|fr-ca|pt-pt|pt-br|es-es|es-419|';
  Result := (Code <> '') and (Pos('|', Code) = 0) and (Pos('|' + LowerCase(Code) + '|', KnownLanguages) > 0);
end;

function ValidLanguagesCSV(const CSV: string): Boolean;
var
  Rest, Part: string;
  P: Integer;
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
    if not ValidLanguageCode(Part) then
    begin
      Result := False;
      exit;
    end;
  end;
end;

function ValidPortStr(const PortStr: string): Boolean;
var
  I, PortNum: Integer;
begin
  Result := False;
  if (PortStr = '') or (Length(PortStr) > 5) then
    exit;
  for I := 1 to Length(PortStr) do
  begin
    if (PortStr[I] < '0') or (PortStr[I] > '9') then
      exit;
  end;
  PortNum := StrToIntDef(PortStr, 0);
  Result := (PortNum >= 1) and (PortNum <= 65535);
end;

function ValidRpcUrl(const Value: string): Boolean;
var
  S, LowerS, Rest, Authority, Host, After, PortStr: string;
  I, P, CutPos, ClosePos: Integer;
begin
  Result := False;
  S := Trim(Value);
  if S = '' then
    exit;
  for I := 1 to Length(S) do
  begin
    if (Ord(S[I]) <= 32) or (Ord(S[I]) = 127) then
      exit;
  end;

  LowerS := LowerCase(S);
  if Copy(LowerS, 1, 7) = 'http://' then
    Rest := Copy(S, 8, Length(S) - 7)
  else if Copy(LowerS, 1, 8) = 'https://' then
    Rest := Copy(S, 9, Length(S) - 8)
  else
    exit;

  Authority := Rest;
  CutPos := 0;
  P := Pos('/', Authority);
  if P > 0 then
    CutPos := P;
  P := Pos('?', Authority);
  if (P > 0) and ((CutPos = 0) or (P < CutPos)) then
    CutPos := P;
  P := Pos('#', Authority);
  if (P > 0) and ((CutPos = 0) or (P < CutPos)) then
    CutPos := P;
  if CutPos > 0 then
    Authority := Copy(Authority, 1, CutPos - 1);
  if Authority = '' then
    exit;

  P := Pos('@', Authority);
  if P > 0 then
  begin
    if P = 1 then
      exit;
    while Pos('@', Authority) > 0 do
    begin
      P := Pos('@', Authority);
      Delete(Authority, 1, P);
    end;
    if Authority = '' then
      exit;
  end;

  if Authority[1] = '[' then
  begin
    ClosePos := Pos(']', Authority);
    if ClosePos <= 2 then
      exit;
    Host := Copy(Authority, 2, ClosePos - 2);
    if (Host = '') or (Pos('[', Host) > 0) or (Pos(':', Host) = 0) then
      exit;
    After := Copy(Authority, ClosePos + 1, Length(Authority) - ClosePos);
    if After <> '' then
    begin
      if (Length(After) < 2) or (After[1] <> ':') then
        exit;
      PortStr := Copy(After, 2, Length(After) - 1);
      if not ValidPortStr(PortStr) then
        exit;
    end;
  end
  else
  begin
    if Pos(']', Authority) > 0 then
      exit;
    P := Pos(':', Authority);
    if P > 0 then
    begin
      Host := Copy(Authority, 1, P - 1);
      PortStr := Copy(Authority, P + 1, Length(Authority) - P);
      if (Host = '') or (not ValidPortStr(PortStr)) then
        exit;
    end
    else
      Host := Authority;
    if (Host = '') or (Host = '.') or (Host = '..') then
      exit;
  end;

  Result := True;
end;

function NormalizeRpcUrl(const Value: string): string;
begin
  Result := Trim(Value);
  if Result = '' then
    Result := 'http://127.0.0.1:9091/transmission/rpc'
  else if Copy(LowerCase(Result), 1, 7) = 'http://' then
    Result := 'http://' + Copy(Result, 8, Length(Result) - 7)
  else if Copy(LowerCase(Result), 1, 8) = 'https://' then
    Result := 'https://' + Copy(Result, 9, Length(Result) - 8);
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
  ConfigCreated := False;
  DaemonWasRunning := False;

  ClientPage := CreateInputQueryPage(
    wpSelectTasks,
    'Client and API Settings',
    'Configure Transmission RPC and optional nekoBT credentials.',
    'In Transmission, enable Edit -> Preferences -> Remote -> Allow remote access. API key is optional (blank = anonymous search / public magnets only).'
  );
  ClientPage.Add('Transmission RPC URL:', False);
  ClientPage.Add('Transmission username (optional):', False);
  ClientPage.Add('Transmission password (optional):', True);
  ClientPage.Add('Download directory (blank = Transmission default):', False);
  ClientPage.Add('nekoBT API key (optional; blank = anonymous):', True);
  ClientPage.Values[0] := 'http://127.0.0.1:9091/transmission/rpc';

  DefaultsPage := CreateInputQueryPage(
    ClientPage.ID,
    'Default Filters',
    'Set polling schedule and default episode filters.',
    'Sub levels: 0=official..3=fansub (blank = any). Languages: ISO codes like ja, en, zh-hans, fr-fr (blank = any). Override per show in config.toml.'
  );
  DefaultsPage.Add('Poll interval (e.g. 30m, 6h, 1d):', False);
  DefaultsPage.Add('Resolutions (2160p..480p, comma-separated, blank for any):', False);
  DefaultsPage.Add('Sub levels (0=official..3=fansub, comma-separated, blank for any):', False);
  DefaultsPage.Add('Audio languages (ISO codes e.g. ja, en; blank for any):', False);
  DefaultsPage.Add('Subtitle languages (ISO codes e.g. en, ja; blank for any):', False);
  DefaultsPage.Values[0] := '1d';
  DefaultsPage.Values[1] := '1080p';
  DefaultsPage.Values[2] := '';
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
  if CurPageID = ClientPage.ID then
  begin
    if not ValidRpcUrl(ClientPage.Values[0]) then
    begin
      MsgBox('Transmission RPC URL must be a valid http:// or https:// URL.', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if (Trim(ClientPage.Values[1]) = '') and (ClientPage.Values[2] <> '') then
    begin
      MsgBox('Transmission password requires a username.', mbError, MB_OK);
      Result := False;
      exit;
    end;
  end
  else if CurPageID = DefaultsPage.ID then
  begin
    if not ValidInterval(DefaultsPage.Values[0]) then
    begin
      MsgBox('Poll interval must be a positive number followed by s, m, h, or d (e.g. 30m, 6h, 1d).', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if not ValidResolutionsCSV(DefaultsPage.Values[1]) then
    begin
      MsgBox('Resolutions must be blank or comma-separated values from: 2160p, 1440p, 1080p, 720p, 576p, 480p.', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if not ValidLevelsCSV(DefaultsPage.Values[2]) then
    begin
      MsgBox('Sub levels must be blank or comma-separated integers between 0 and 3.', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if not ValidLanguagesCSV(DefaultsPage.Values[3]) then
    begin
      MsgBox('Audio languages must be blank or comma-separated nekoBT ISO language codes (e.g. ja, en, zh-hans).', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if not ValidLanguagesCSV(DefaultsPage.Values[4]) then
    begin
      MsgBox('Subtitle languages must be blank or comma-separated nekoBT ISO language codes (e.g. en, ja, zh-hans).', mbError, MB_OK);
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
  Levels := TomlIntList(Trim(DefaultsPage.Values[2]));
  if Levels <> '[]' then
    AddLine(Lines, 'levels = ' + Levels);
  AddLine(Lines, 'resolutions = ' + TomlStringList(LowerCase(DefaultsPage.Values[1])));
  Audio := TomlStringList(LowerCase(Trim(DefaultsPage.Values[3])));
  if Audio <> '[]' then
    AddLine(Lines, 'audio = ' + Audio);
  Subs := TomlStringList(LowerCase(Trim(DefaultsPage.Values[4])));
  if Subs <> '[]' then
    AddLine(Lines, 'subs = ' + Subs);
  AddLine(Lines, 'batch = ' + BoolToml(OptionsPage.Values[1]));
  AddLine(Lines, 'private_magnet = ' + BoolToml(OptionsPage.Values[2]));
  AddLine(Lines, 'subdir = ' + BoolToml(OptionsPage.Values[0]));
  AddLine(Lines, '');

  AddLine(Lines, '[client]');
  AddLine(Lines, 'type = "transmission"');
  Url := NormalizeRpcUrl(ClientPage.Values[0]);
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

  AddLine(Lines, '# Find show ids:       nekopull lookup "title"');
  AddLine(Lines, '# Inspect groups:      nekopull lookup s1539');
  AddLine(Lines, '# Add a show:          nekopull add s1539');
  AddLine(Lines, '# Add with groups:     nekopull add s1539 --groups toonshub,erai-raws');
  AddLine(Lines, '# Verify setup:        nekopull verify');
  AddLine(Lines, '# Preview downloads:   nekopull run --dry-run');
  AddLine(Lines, '# Daemon log:          %LOCALAPPDATA%\nekopull\nekopull.log');
  AddLine(Lines, '# [[show]]');
  AddLine(Lines, '# media_id = "s1539"');
  AddLine(Lines, '# title = "Dusk Beyond the End of the World"');
  AddLine(Lines, '# groups = ["toonshub", "erai-raws"]   # optional; restricts to these uploading groups');

  if SaveStringsToUTF8FileWithoutBOM(ConfigPath, Lines, False) then
    ConfigCreated := True;
end;

procedure AppendMemoBlock(var Memo: string; const NewLine, Block: string);
begin
  if Block = '' then
    exit;
  if Memo <> '' then
    Memo := Memo + NewLine + NewLine;
  Memo := Memo + Block;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
var
  S, Url, User, Pass, DlDir, ApiKey, Interval, Resolutions, Levels, Audio, Subs: string;
begin
  S := '';
  AppendMemoBlock(S, NewLine, MemoUserInfoInfo);
  AppendMemoBlock(S, NewLine, MemoDirInfo);
  AppendMemoBlock(S, NewLine, MemoTypeInfo);
  AppendMemoBlock(S, NewLine, MemoComponentsInfo);
  AppendMemoBlock(S, NewLine, MemoGroupInfo);
  AppendMemoBlock(S, NewLine, MemoTasksInfo);

  if S <> '' then
    S := S + NewLine + NewLine;

  if ConfigFileExists then
  begin
    S := S + 'Configuration:' + NewLine;
    S := S + Space + 'Keep existing ' + ConfigFilePath;
  end
  else if not WizardIsTaskSelected('createconfig') then
  begin
    S := S + 'Configuration:' + NewLine;
    S := S + Space + 'Skipped (createconfig task unchecked)';
  end
  else
  begin
    Url := NormalizeRpcUrl(ClientPage.Values[0]);
    User := Trim(ClientPage.Values[1]);
    if User = '' then
      User := '(none)';
    if ClientPage.Values[2] <> '' then
      Pass := '(set)'
    else
      Pass := '(none)';
    DlDir := Trim(ClientPage.Values[3]);
    if DlDir = '' then
      DlDir := '(Transmission default)';
    if Trim(ClientPage.Values[4]) <> '' then
      ApiKey := '(set)'
    else
      ApiKey := '(none / anonymous)';

    Interval := LowerCase(Trim(DefaultsPage.Values[0]));
    if not ValidInterval(Interval) then
      Interval := '1d';
    if TomlStringList(LowerCase(DefaultsPage.Values[1])) <> '[]' then
      Resolutions := LowerCase(Trim(DefaultsPage.Values[1]))
    else
      Resolutions := '(any)';
    if TomlIntList(Trim(DefaultsPage.Values[2])) <> '[]' then
      Levels := Trim(DefaultsPage.Values[2])
    else
      Levels := '(any)';
    if TomlStringList(LowerCase(DefaultsPage.Values[3])) <> '[]' then
      Audio := LowerCase(Trim(DefaultsPage.Values[3]))
    else
      Audio := '(any)';
    if TomlStringList(LowerCase(DefaultsPage.Values[4])) <> '[]' then
      Subs := LowerCase(Trim(DefaultsPage.Values[4]))
    else
      Subs := '(any)';

    S := S + 'Configuration (' + ConfigFilePath + '):' + NewLine;
    S := S + Space + 'Transmission URL: ' + Url + NewLine;
    S := S + Space + 'Transmission username: ' + User + NewLine;
    S := S + Space + 'Transmission password: ' + Pass + NewLine;
    S := S + Space + 'Download directory: ' + DlDir + NewLine;
    S := S + Space + 'nekoBT API key: ' + ApiKey + NewLine;
    S := S + Space + 'Poll interval: ' + Interval + NewLine;
    S := S + Space + 'Resolutions: ' + Resolutions + NewLine;
    S := S + Space + 'Sub levels: ' + Levels + NewLine;
    S := S + Space + 'Audio languages: ' + Audio + NewLine;
    S := S + Space + 'Subtitle languages: ' + Subs + NewLine;
    S := S + Space + 'Subfolder per show (subdir): ' + BoolToml(OptionsPage.Values[0]) + NewLine;
    S := S + Space + 'Season batches (batch): ' + BoolToml(OptionsPage.Values[1]) + NewLine;
    S := S + Space + 'Private magnets (private_magnet): ' + BoolToml(OptionsPage.Values[2]);
  end;

  Result := S;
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
