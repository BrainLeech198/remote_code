[Setup]
AppId=BrainLeech198.RemoteCode
AppName=Remote Code
AppVersion={#RemoteCodeVersion}
DefaultDirName={localappdata}\Programs\Remote Code
DefaultGroupName=Remote Code
PrivilegesRequired=lowest
OutputDir=..\..\dist\RemoteCode-setup
OutputBaseFilename=Remote-Code-Setup-{#RemoteCodeVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Files]
Source: "..\..\dist\RemoteCode\RemoteCtl\*"; DestDir: "{app}\RemoteCtl"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\..\dist\RemoteCode\RemoteCode-MCP\*"; DestDir: "{app}\RemoteCode-MCP"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\..\docs\QUICKSTART.md"; DestDir: "{app}"; Flags: ignoreversion

; Replace the previous application payload before copying this version.
; Keep user state outside these two program-only directories.
[InstallDelete]
Type: filesandordirs; Name: "{app}\RemoteCtl"
Type: filesandordirs; Name: "{app}\RemoteCode-MCP"

[Icons]
Name: "{userdesktop}\Remote Code"; Filename: "{app}\RemoteCtl\RemoteCtl.exe"
Name: "{group}\Remote Code"; Filename: "{app}\RemoteCtl\RemoteCtl.exe"
Name: "{group}\使用说明"; Filename: "{app}\QUICKSTART.md"

[Run]
Filename: "{app}\RemoteCtl\RemoteCtl.exe"; Description: "打开 Remote Code"; Flags: nowait postinstall skipifsilent
