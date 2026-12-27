[Setup]
AppId=BrainLeech198.RemoteCode
AppName=Remote Code
AppVersion=0.1.0
DefaultDirName={localappdata}\Programs\Remote Code
DefaultGroupName=Remote Code
PrivilegesRequired=lowest
OutputDir=..\..\dist\RemoteCode-setup
OutputBaseFilename=Remote-Code-Setup-Codex
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Files]
Source: "..\..\dist\RemoteCode-setup-codex\RemoteCtl\*"; DestDir: "{app}\RemoteCtl"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\..\dist\RemoteCode-bundle\RemoteCode-MCP\*"; DestDir: "{app}\RemoteCode-MCP"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\..\docs\QUICKSTART.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userdesktop}\Remote Code"; Filename: "{app}\RemoteCtl\RemoteCtl.exe"
Name: "{group}\Remote Code"; Filename: "{app}\RemoteCtl\RemoteCtl.exe"
Name: "{group}\使用说明"; Filename: "{app}\QUICKSTART.md"

[Run]
Filename: "{app}\RemoteCtl\RemoteCtl.exe"; Description: "打开 Remote Code"; Flags: nowait postinstall skipifsilent
