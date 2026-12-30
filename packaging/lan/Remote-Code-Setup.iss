#ifdef RemoteCodePayload
  #define PayloadDir RemoteCodePayload
#endif
#ifndef PayloadDir
#define PayloadDir "..\..\dist\RemoteCode"
#endif
[Setup]
AppId=BrainLeech198.RemoteCode
AppName=Remote Code
SetupIconFile=assets\lemon-eclipse.ico
UninstallDisplayIcon={app}\RemoteCtl\RemoteCtl.exe
AppVersion={#RemoteCodeVersion}
DefaultDirName={autopf}\Remote Code
DefaultGroupName=Remote Code
UsePreviousAppDir=yes
DisableDirPage=auto
UsePreviousGroup=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist\RemoteCode-setup
OutputBaseFilename=Remote-Code-Setup-{#RemoteCodeVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no

[Files]
Source: "{#PayloadDir}\RemoteCtl\*"; DestDir: "{app}\RemoteCtl"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#PayloadDir}\RemoteCode-MCP\*"; DestDir: "{app}\RemoteCode-MCP"; Flags: recursesubdirs createallsubdirs ignoreversion
#ifdef RemoteCodePayload
Source: "{#PayloadDir}\QUICKSTART.md"; DestDir: "{app}"; Flags: ignoreversion
#else
Source: "..\..\docs\QUICKSTART.md"; DestDir: "{app}"; Flags: ignoreversion
#endif

; Replace the previous application payload before copying this version.
; Keep user state outside these two program-only directories.
[InstallDelete]
Type: filesandordirs; Name: "{app}\RemoteCtl"
Type: filesandordirs; Name: "{app}\RemoteCode-MCP"

[Icons]
Name: "{commondesktop}\Remote Code"; Filename: "{app}\RemoteCtl\RemoteCtl.exe"; IconFilename: "{app}\RemoteCtl\RemoteCtl.exe"; IconIndex: 0
Name: "{group}\Remote Code"; Filename: "{app}\RemoteCtl\RemoteCtl.exe"; IconFilename: "{app}\RemoteCtl\RemoteCtl.exe"; IconIndex: 0
Name: "{group}\使用说明"; Filename: "{app}\QUICKSTART.md"; IconFilename: "{app}\RemoteCtl\RemoteCtl.exe"; IconIndex: 0

[Run]
Filename: "{app}\RemoteCtl\RemoteCtl.exe"; Description: "打开 Remote Code"; Flags: nowait postinstall skipifsilent runasoriginaluser

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Locator, Services, Processes, Process: Variant;
  Target, RegisteredDir: String;
  I: Integer;
begin
  Result := '';
  Target := ExpandConstant('{app}\RemoteCode-MCP\RemoteCode-MCP.exe');
  if not DirExists(ExpandConstant('{app}\RemoteCtl')) and
     not DirExists(ExpandConstant('{app}\RemoteCode-MCP')) then Exit;
  if not RegQueryStringValue(HKLM64, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\BrainLeech198.RemoteCode_is1', 'InstallLocation', RegisteredDir)
    or (CompareText(RemoveBackslashUnlessRoot(RegisteredDir), ExpandConstant('{app}')) <> 0) then begin
    Result := 'Cannot confirm Remote Code installation directory.';
    Exit;
  end;
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Services := Locator.ConnectServer('.', 'root\CIMV2');
    Processes := Services.ExecQuery('SELECT * FROM Win32_Process WHERE Name = ''RemoteCtl.exe''');
    for I := 0 to Processes.Count - 1 do begin
      Process := Processes.ItemIndex(I);
      if not VarIsNull(Process.ExecutablePath) then
        if CompareText(Process.ExecutablePath, ExpandConstant('{app}\RemoteCtl\RemoteCtl.exe')) = 0 then begin
          Result := 'Please close all Remote Code windows in this installation and retry.';
          Exit;
        end;
    end;
    if not FileExists(Target) then Exit;
    Processes := Services.ExecQuery('SELECT * FROM Win32_Process WHERE Name = ''RemoteCode-MCP.exe''');
    for I := 0 to Processes.Count - 1 do begin
      Process := Processes.ItemIndex(I);
      if not VarIsNull(Process.ExecutablePath) then
        if CompareText(Process.ExecutablePath, Target) = 0 then
          if Process.Terminate(0) <> 0 then begin
            Result := 'Close Remote Code MCP and retry.';
            Exit;
          end;
    end;
  except
    Result := 'Could not check Remote Code MCP. Close it and retry.';
  end;
end;
