; Inno Setup script. scripts/build-windows-release.ps1 stages ..\dist\CorrCUT first.

#define AppVersion "0.1.3"
#define SourceDir "..\dist\CorrCUT"

[Setup]
AppId={{A7C3E1B2-4F58-4D1A-9C0E-6B2A8F0D4E11}
AppName=CorrCUT
AppVersion={#AppVersion}
AppPublisher=CorrMedia
DefaultDirName={localappdata}\Programs\CorrCUT
DefaultGroupName=CorrCUT
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=CorrCUT-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\src\corrcut\resources\corrcut.ico
UninstallDisplayIcon={app}\corrcut.ico
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
ChangesAssociations=yes
LicenseFile=..\LICENSE
InfoBeforeFile=..\src\corrcut\resources\LIMITS.txt
#ifndef Sign
#define Sign "no"
#endif
#if Sign == "yes"
SignTool=corrcut
SignedUninstaller=yes
#endif
UninstallDisplayName=CorrCUT

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "*\__pycache__\*,*.pyc"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\src\corrcut\resources\corrcut.ico"; DestDir: "{app}"; Flags: ignoreversion

[Tasks]
Name: trustcert; Description: "Trust the CorrMedia certificate for this Windows user"

[Icons]
Name: "{group}\CorrCUT"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m corrcut"; WorkingDir: "{app}"; IconFilename: "{app}\corrcut.ico"
Name: "{autodesktop}\CorrCUT"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m corrcut"; WorkingDir: "{app}"; IconFilename: "{app}\corrcut.ico"

[Registry]
Root: HKA; Subkey: "Software\Classes\.corrcut"; ValueType: string; ValueName: ""; ValueData: "CorrCUT.Project"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\.corrcut\OpenWithProgids"; ValueType: string; ValueName: "CorrCUT.Project"; ValueData: ""
Root: HKA; Subkey: "Software\Classes\CorrCUT.Project"; ValueType: string; ValueName: ""; ValueData: "CorrCUT Project"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\CorrCUT.Project\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\corrcut.ico"
Root: HKA; Subkey: "Software\Classes\CorrCUT.Project\shell\open"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "CorrCUT"
Root: HKA; Subkey: "Software\Classes\CorrCUT.Project\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\python\pythonw.exe"" -m corrcut ""%1"""
Root: HKA; Subkey: "Software\CorrCUT"; ValueType: none; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\CorrCUT\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "CorrCUT"
Root: HKA; Subkey: "Software\CorrCUT\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "CorrCUT project"
Root: HKA; Subkey: "Software\CorrCUT\Capabilities"; ValueType: string; ValueName: "ApplicationIcon"; ValueData: "{app}\corrcut.ico,0"
Root: HKA; Subkey: "Software\CorrCUT\Capabilities\FileAssociations"; ValueType: string; ValueName: ".corrcut"; ValueData: "CorrCUT.Project"
Root: HKA; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "CorrCUT"; ValueData: "Software\CorrCUT\Capabilities"; Flags: uninsdeletevalue

[Run]
Filename: "{sys}\certutil.exe"; Parameters: "-user -addstore Root ""{app}\corrcut-codesign.cer"""; Tasks: trustcert; StatusMsg: "Trusting the CorrMedia certificate..."; Flags: runhidden
Filename: "{sys}\certutil.exe"; Parameters: "-user -addstore TrustedPublisher ""{app}\corrcut-codesign.cer"""; Tasks: trustcert; Flags: runhidden
Filename: "{app}\python\pythonw.exe"; Parameters: "-m corrcut"; Description: "Launch CorrCUT"; Flags: nowait postinstall skipifsilent
