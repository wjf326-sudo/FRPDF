; Compile with Inno Setup 6.5 or later.
; Windows release bundles pass the project version through scripts/build_release.ps1.

#ifndef BuildDir
  #define BuildDir AddBackslash(SourcePath) + "..\dist\FRPDF"
#endif
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef OutputDir
  #define OutputDir AddBackslash(SourcePath) + "..\dist"
#endif

#define AppName "FRPDF"
#define AppExe "FRPDF.exe"
#define PDFProgID "FRPDF.PDF"
#define CapabilitiesKey "Software\FRPDF\Capabilities"

#if !FileExists(AddBackslash(BuildDir) + AppExe)
  #error The FRPDF onedir build is missing. Pass /DBuildDir to the folder containing FRPDF.exe.
#endif

[Setup]
AppId={{24D7C292-9119-4C22-995E-35AD87C10F44}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppName}
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesAssociations=yes
UninstallDisplayIcon={app}\{#AppExe}
SetupIconFile=..\assets\icons\frpdf.ico
VersionInfoDescription=FRPDF 安装程序
VersionInfoProductName={#AppName}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductTextVersion={#AppVersion}
OutputDir={#OutputDir}
OutputBaseFilename={#AppName}-{#AppVersion}-windows-x64-setup
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
RestartApplications=no

[Languages]
Name: "zhcn"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked
Name: "defaultpdf"; Description: "打开 Windows 默认应用设置以选择 PDF 阅读器"; Flags: unchecked checkedonce

[Files]
Source: "{#AddBackslash(BuildDir)}*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
; Register the application as an available choice for PDFs.
Root: HKCU; Subkey: "Software\FRPDF"; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "{#CapabilitiesKey}"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#AppName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "{#CapabilitiesKey}"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "FRPDF PDF 阅读与编辑器"
Root: HKCU; Subkey: "{#CapabilitiesKey}"; ValueType: string; ValueName: "ApplicationIcon"; ValueData: "{app}\{#AppExe},0"
Root: HKCU; Subkey: "{#CapabilitiesKey}\FileAssociations"; ValueType: string; ValueName: ".pdf"; ValueData: "{#PDFProgID}"
Root: HKCU; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "{#AppName}"; ValueData: "{#CapabilitiesKey}"; Flags: uninsdeletevalue

Root: HKCU; Subkey: "Software\Classes\{#PDFProgID}"; ValueType: string; ValueData: "FRPDF PDF 文档"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\{#PDFProgID}\DefaultIcon"; ValueType: string; ValueData: "{app}\{#AppExe},0"
Root: HKCU; Subkey: "Software\Classes\{#PDFProgID}\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExe}"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#AppName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExe}\SupportedTypes"; ValueType: string; ValueName: ".pdf"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExe}\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""
Root: HKCU; Subkey: "Software\Classes\.pdf"; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.pdf\OpenWithProgids"; ValueType: string; ValueName: "{#PDFProgID}"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty

[Run]
Filename: "ms-settings:defaultapps?registeredAppUser={#AppName}"; MinVersion: 10.0.22000; Tasks: defaultpdf; Flags: shellexec nowait runasoriginaluser skipifsilent
Filename: "ms-settings:defaultapps"; OnlyBelowVersion: 10.0.22000; Tasks: defaultpdf; Flags: shellexec nowait runasoriginaluser skipifsilent
