; ---------------------------------------------------------------------------
; Pluto Group SCADA System — Windows installer (Inno Setup 6)
; Build: ISCC.exe /DAppVersion=1.0.0 packaging\pluto_scada_installer.iss
; ---------------------------------------------------------------------------

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

#define AppName "Pluto Group SCADA System"
#define AppPublisher "Pluto Group"
#define AppExeName "PLUTO SCADA.exe"
#define SourceDir "..\dist\PLUTO SCADA"

[Setup]
AppId={{8F2C41A7-63B1-4C2E-9A5D-2B7E4C1D8F30}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
VersionInfoVersion={#AppVersion}.0
VersionInfoProductVersion={#AppVersion}
VersionInfoCompany={#AppPublisher}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup (Runtime Control Center)
VersionInfoCopyright=Copyright (c) {#AppPublisher}
DefaultDirName={autopf}\PLUTO SCADA
DefaultGroupName=Pluto Group SCADA System
DisableProgramGroupPage=yes
OutputDir=..\installer\output
OutputBaseFilename=PLUTO-SCADA-Setup-{#AppVersion}
SetupIconFile=pluto_scada.ico
UninstallDisplayIcon={app}\{#AppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no
LicenseFile=EULA_ar.txt
InfoBeforeFile=before_install_ar.txt
AppComments=نظام الإسكادا وإدارة المصنع — يعمل محلياً على جهاز التشغيل دون إنترنت. بيانات المصنع تُحفظ في مجلد المستخدم ولا تُمسح عند إعادة التثبيت.

[Languages]
; Arabic when the installed Inno distribution supplies the language file.
#ifdef WithArabic
Name: "arabic"; MessagesFile: "compiler:Languages\Arabic.isl"
#endif
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "إنشاء أيقونة على سطح المكتب"; GroupDescription: "اختصارات:"
Name: "startupicon"; Description: "تشغيل النظام تلقائياً مع بدء Windows (موصى به لجهاز خط الإنتاج)"; GroupDescription: "بدء التشغيل:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{group}\مجلد بيانات المصنع"; Filename: "%LOCALAPPDATA%\PLUTO_SCADA"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Parameters: "--minimized"; WorkingDir: "{app}"; Tasks: startupicon

[Run]
; --- السماح لأجهزة المصنع على نفس الراوتر بالدخول على الشاشات ---
; قاعدة بالبرنامج (تعمل مهما تغيّر المنفذ) + قاعدة بالمنفذ الافتراضي 8095.
; الشبكات الخاصة والمكتبية فقط (private,domain) — لا تُفتح على الإنترنت العام.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""PLUTO SCADA (LAN)"""; Flags: runhidden; StatusMsg: "تجهيز صلاحيات الشبكة المحلية…"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""PLUTO SCADA (LAN)"" dir=in action=allow program=""{app}\{#AppExeName}"" enable=yes profile=private,domain"; Flags: runhidden; StatusMsg: "فتح النظام لأجهزة المصنع على الشبكة المحلية…"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""PLUTO SCADA TCP 8095"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""PLUTO SCADA TCP 8095"" dir=in action=allow protocol=TCP localport=8095-8119 profile=private,domain"; Flags: runhidden
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ExePath: String;
  ResultCode: Integer;
begin
  Result := '';
  ExePath := ExpandConstant('{app}\{#AppExeName}');
  if FileExists(ExePath) then
  begin
    Exec(ExePath, '--stop', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(500);
  end;
end;

[UninstallRun]
Filename: "{app}\{#AppExeName}"; Parameters: "--stop"; Flags: runhidden waituntilterminated skipifdoesntexist; RunOnceId: "StopPlutoGraceful"
Filename: "{cmd}"; Parameters: "/C taskkill /IM ""{#AppExeName}"" /T /F"; Flags: runhidden; RunOnceId: "StopPluto"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""PLUTO SCADA (LAN)"""; Flags: runhidden; RunOnceId: "FirewallApp"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""PLUTO SCADA TCP 8095"""; Flags: runhidden; RunOnceId: "FirewallPort"

[UninstallDelete]
; Program files only. The factory database in %LOCALAPPDATA% is deliberately kept.
Type: filesandordirs; Name: "{app}"
