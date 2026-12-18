; WordCheck (Tech Report Workbench) Windows Inno Setup 6 Installer Script
; Supports both editions via /D preprocessor flags:
;   - Standard Edition (standard): lightweight offline workbench without bundled CSC weights
;   - Full Offline CSC Edition (full-csc): includes ONNX runtime + MacBERT4CSC INT8 weights

#ifndef AppVersion
  #define AppVersion "1.1.1"
#endif

#ifndef AppVersionNumeric
  #define AppVersionNumeric "1.1.1.0"
#endif

#ifndef EditionKey
  #define EditionKey "standard"
#endif

#ifndef EditionDisplayName
  #if EditionKey == "full-csc"
    #define EditionDisplayName "完整离线版-含CSC模型"
  #else
    #define EditionDisplayName "标准离线版"
  #endif
#endif

#ifndef SourceDir
  #define SourceDir "..\..\dist\WordCheck-" + EditionKey
#endif

#ifndef CscModelDir
  #define CscModelDir ""
#endif

#ifndef OutputDir
  #define OutputDir "out"
#endif

#ifndef OutputBaseFilename
  #define OutputBaseFilename "WordCheck-" + AppVersion + "-win64-" + EditionKey + "-setup"
#endif

[Setup]
; Shared AppId so switching between Standard and Full-CSC upgrades cleanly in place
; while preserving user data under %LOCALAPPDATA%\WordCheck\data.
AppId={{A8E4B7C2-9D15-4F3A-B2E6-7C1D4E8F9A01}
AppName=WordCheck 技术报告检验工作台 ({#EditionDisplayName})
AppVersion={#AppVersion}
AppVerName=WordCheck 技术报告检验工作台 v{#AppVersion} ({#EditionDisplayName})
AppPublisher=WordCheck
AppPublisherURL=https://github.com/Lord2333/WordCheck
AppSupportURL=https://github.com/Lord2333/WordCheck/issues
AppUpdatesURL=https://github.com/Lord2333/WordCheck/releases
VersionInfoVersion={#AppVersionNumeric}
VersionInfoProductName=WordCheck 技术报告检验工作台 ({#EditionDisplayName})
VersionInfoDescription=WordCheck 技术报告检验工作台 Windows 安装程序 ({#EditionDisplayName})
DefaultDirName={autopf}\WordCheck
DefaultGroupName=WordCheck 技术报告检验工作台
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
SetupIconFile=assets\wordcheck.ico
UninstallDisplayIcon={app}\WordCheck.exe
UninstallDisplayName=WordCheck 技术报告检验工作台 v{#AppVersion} ({#EditionDisplayName})
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBaseFilename}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
AppMutex=WordCheckDesktopSingleton
CloseApplications=yes
RestartApplications=no
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl,inno\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
chinesesimplified.AdditionalIcons=附加快捷方式：
chinesesimplified.StartupGroup=自动启动：
chinesesimplified.CreateDesktopIcon=创建桌面快捷方式
chinesesimplified.AutoStartTray=开机自动启动（后台托盘静默运行，不自动弹窗）
chinesesimplified.LaunchProgram=立即启动 %1（后台托盘运行并自动打开浏览器）
chinesesimplified.OfflineModeShortcut=WordCheck (涉密纯离线模式)
chinesesimplified.UninstallShortcut=卸载 WordCheck

english.AdditionalIcons=Additional shortcuts:
english.StartupGroup=Startup:
english.CreateDesktopIcon=Create a desktop shortcut
english.AutoStartTray=Start automatically with Windows (tray mode)
english.LaunchProgram=Launch %1 now (system tray + open browser)
english.OfflineModeShortcut=WordCheck (Offline-Only Mode)
english.UninstallShortcut=Uninstall WordCheck

[InstallDelete]
; Clean previous frozen runtime and bundled CSC weights when upgrading or switching editions.
; User data in %LOCALAPPDATA%\WordCheck\data is never touched.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\models\macbert4csc"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "startupicon"; Description: "{cm:AutoStartTray}"; GroupDescription: "{cm:StartupGroup}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
#if CscModelDir != ""
Source: "{#CscModelDir}\*"; DestDir: "{app}\models\macbert4csc"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif

[Icons]
Name: "{group}\WordCheck 技术报告检验工作台"; Filename: "{app}\WordCheck.exe"; Comment: "WordCheck 技术报告检验工作台 ({#EditionDisplayName})"
Name: "{group}\{cm:OfflineModeShortcut}"; Filename: "{app}\WordCheck.exe"; Parameters: "--offline-only"; Comment: "涉密纯离线模式（强制禁用一切大模型网络请求）"
Name: "{group}\{cm:UninstallShortcut}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\WordCheck 技术报告检验工作台"; Filename: "{app}\WordCheck.exe"; Tasks: desktopicon; Comment: "WordCheck 技术报告检验工作台 ({#EditionDisplayName})"
Name: "{userstartup}\WordCheck"; Filename: "{app}\WordCheck.exe"; Parameters: "--no-browser"; Tasks: startupicon; Comment: "WordCheck 后台托盘服务"

[Run]
Filename: "{app}\WordCheck.exe"; Description: "{cm:LaunchProgram,WordCheck 技术报告检验工作台}"; Flags: nowait postinstall skipifsilent
