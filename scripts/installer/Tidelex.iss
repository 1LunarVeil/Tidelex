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
CloseApplications=yes
RestartApplications=no
AppMutex=Global\TidelexSingleInstance_v1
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

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not WebView2Installed() and not WizardSilent() then
  begin
    MsgBox('未检测到 Microsoft Edge WebView2 Runtime。' + #13#10 + #13#10 +
      'Tidelex 会优先使用系统自带的 Edge 或默认浏览器打开，不影响安装；' +
      '如希望获得原生窗口体验，可从微软官网安装 WebView2 Runtime：' + #13#10 +
      'https://go.microsoft.com/fwlink/p/?LinkId=2124703', mbInformation, MB_OK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\Tidelex');
    if DirExists(DataDir) and not UninstallSilent() then
    begin
      if MsgBox('是否同时删除个人学习数据？' + #13#10 + #13#10 +
        DataDir + #13#10 +
        '包含词库、学习记录、句子库、设置和加密保存的 API Key，删除后无法恢复。' + #13#10 +
        '选择“否”将保留数据，重新安装后可继续使用。', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(DataDir, True, True, True);
      end;
    end;
  end;
end;
