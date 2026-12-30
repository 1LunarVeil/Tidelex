; Tidelex英语学习站 Inno Setup 安装脚本
; 构建：scripts/build_desktop.py 会传入 AppVersion / AppVersionNumeric / ProjectRoot
; 产物：dist\installer\Tidelex-Setup-<version>-x64.exe
; 采用当前用户安装（PrivilegesRequired=lowest），默认安装到 %LOCALAPPDATA%\Programs\Tidelex，
; 不需要管理员权限；个人数据位于 %LOCALAPPDATA%\Tidelex，升级/卸载默认保留。

#ifndef AppVersion
  #define AppVersion "0.1.0-alpha.1"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "0.1.0.0"
#endif
#ifndef ProjectRoot
  #define ProjectRoot "..\.."
#endif

#define AppName "Tidelex英语学习站"
#define AppExe "Tidelex.exe"
#define AppMutexName "Global\TidelexSingleInstance_v1"

[Setup]
AppId={{8C2E5B1A-6F4D-4A7E-9C3B-2D1F7E9A4C60}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Tidelex
AppComments=本地优先、离线可用的英语学习桌面客户端
DefaultDirName={localappdata}\Programs\Tidelex
DefaultGroupName=Tidelex
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#ProjectRoot}\dist\installer
OutputBaseFilename=Tidelex-Setup-{#AppVersion}-x64
SetupIconFile={#ProjectRoot}\app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no
VersionInfoVersion={#AppVersionNumeric}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductVersion={#AppVersionNumeric}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription={#AppName} Setup
VersionInfoCompany=Tidelex
VersionInfoProductName={#AppName}

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[InstallDelete]
; 覆盖升级时清理旧版 _internal，避免旧依赖文件残留混装
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#ProjectRoot}\dist\Tidelex\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#ProjectRoot}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ProjectRoot}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Tidelex"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{autodesktop}\Tidelex"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,Tidelex英语学习站}"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Client = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  DataDirName = 'Tidelex';
  LegacyDataDirName = 'EnglishTrainer';
  MaxWaitSeconds = 10;

var
  SilentAbort: String;

function WebView2Installed(): Boolean;
var
  Value: String;
begin
  Result := False;
  if RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\' + WebView2Client, 'pv', Value) and (Value <> '') then
    Result := True
  else if RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2Client, 'pv', Value) and (Value <> '') then
    Result := True
  else if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2Client, 'pv', Value) and (Value <> '') then
    Result := True;
end;

function AppRunning(): Boolean;
begin
  Result := CheckForMutexes('{#AppMutexName}');
end;

function NormalizePath(P: String): String;
begin
  Result := LowerCase(RemoveBackslashUnlessRoot(AddBackslash(P)));
end;

function IsSubPath(Child, Parent: String): Boolean;
var
  C, P: String;
begin
  C := NormalizePath(Child);
  P := NormalizePath(Parent);
  Result := (Pos(P, C) = 1);
end;

function ValidateDirError(Dir: String): String;
var
  DataDir, LegacyDir: String;
begin
  Result := '';
  DataDir := ExpandConstant('{localappdata}\' + DataDirName);
  LegacyDir := ExpandConstant('{localappdata}\' + LegacyDataDirName);
  if IsSubPath(Dir, DataDir) or IsSubPath(DataDir, Dir) then
    Result := '安装目录不能与个人数据目录相同或互相包含：' + #13#10 + DataDir + #13#10 +
      '请选择其他目录（推荐默认位置）。'
  else if IsSubPath(Dir, LegacyDir) or IsSubPath(LegacyDir, Dir) then
    Result := '安装目录不能与旧版数据目录相同或互相包含：' + #13#10 + LegacyDir + #13#10 +
      '请选择其他目录（推荐默认位置）。'
  else if Dir = ExpandConstant('{localappdata}') then
    Result := '不能直接安装到 LocalAppData 根目录，请选择子目录（推荐默认位置）。';
end;

function DirWritable(Dir: String): Boolean;
var
  Probe: String;
begin
  Result := False;
  if not ForceDirectories(Dir) then
    Exit;
  Probe := AddBackslash(Dir) + '.tidelex-install-probe';
  if SaveStringToFile(Probe, 'probe', False) then
  begin
    DeleteFile(Probe);
    Result := True;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  ErrMsg: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    ErrMsg := ValidateDirError(ExpandConstant('{app}'));
    if ErrMsg <> '' then
    begin
      if not WizardSilent() then
        MsgBox(ErrMsg, mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if not DirWritable(ExpandConstant('{app}')) then
    begin
      if not WizardSilent() then
        MsgBox('安装目录不可写：' + #13#10 + ExpandConstant('{app}') + #13#10 +
          '请选择其他目录（推荐默认位置）。', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function WaitForAppExit(): Boolean;
var
  I: Integer;
begin
  Result := not AppRunning();
  I := 0;
  while (not Result) and (I < MaxWaitSeconds * 2) do
  begin
    Sleep(500);
    I := I + 1;
    Result := not AppRunning();
  end;
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  SilentAbort := '';
  if AppRunning() then
  begin
    if WizardSilent() then
    begin
      if not WaitForAppExit() then
      begin
        // 静默模式不弹框（避免 /VERYSILENT 卡在不可见对话框）：
        // 记录原因，交给 PrepareToInstall 以非零退出码终止（退出码 7），不写入任何文件。
        Log('Tidelex is still running; silent install will abort.');
        SilentAbort := 'Tidelex is still running; silent install aborted.';
      end;
    end
    else
    begin
      MsgBox('检测到 Tidelex 正在运行。' + #13#10 +
        '请先关闭 Tidelex 窗口（或从任务管理器结束 Tidelex.exe）后点击「确定」继续安装。',
        mbInformation, MB_OK);
      if not WaitForAppExit() then
      begin
        MsgBox('Tidelex 仍在运行，安装已取消。请退出 Tidelex 后重新运行安装程序。', mbError, MB_OK);
        Result := False;
        Exit;
      end;
    end;
  end;
  if not WebView2Installed() and not WizardSilent() then
  begin
    MsgBox('未检测到 Microsoft Edge WebView2 Runtime。' + #13#10 + #13#10 +
      'Tidelex 会优先使用系统自带的 Edge 或默认浏览器打开，不影响安装；' +
      '如希望获得原生窗口体验，可从微软官网安装 WebView2 Runtime：' + #13#10 +
      'https://go.microsoft.com/fwlink/p/?LinkId=2124703', mbInformation, MB_OK);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ErrMsg: String;
begin
  Result := '';
  if SilentAbort <> '' then
  begin
    Result := SilentAbort;
    Exit;
  end;
  // 静默安装（/VERYSILENT /DIR=...）不会触发 NextButtonClick，这里再校验一次目录，
  // 防止 /DIR 把程序装进数据目录或不可写目录；非空返回值会让安装中止（退出码 7）。
  ErrMsg := ValidateDirError(ExpandConstant('{app}'));
  if ErrMsg <> '' then
  begin
    Log('Invalid install dir (PrepareToInstall): ' + ErrMsg);
    Result := ErrMsg;
    Exit;
  end;
  if not DirWritable(ExpandConstant('{app}')) then
  begin
    Log('Install dir not writable: ' + ExpandConstant('{app}'));
    Result := '安装目录不可写：' + ExpandConstant('{app}');
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir, LegacyDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\Tidelex');
    LegacyDir := ExpandConstant('{localappdata}\' + LegacyDataDirName);
    if UninstallSilent() then
      Exit;
    if DirExists(DataDir) or DirExists(LegacyDir) then
    begin
      if MsgBox('是否同时删除个人学习数据？' + #13#10 + #13#10 +
        '将删除以下目录（如存在）：' + #13#10 + DataDir + #13#10 + LegacyDir + #13#10 +
        '包含词库、学习记录、句子库、设置和加密保存的 API Key，删除后无法恢复。' + #13#10 +
        '选择“否”将保留数据，重新安装后可继续使用。' + #13#10 +
        '如果使用过 ET_HOME 自定义数据目录，请手动清理。',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        if DirExists(DataDir) then
          DelTree(DataDir, True, True, True);
        if DirExists(LegacyDir) then
          DelTree(LegacyDir, True, True, True);
      end;
    end;
  end;
end;
