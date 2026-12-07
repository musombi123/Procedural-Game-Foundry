#define MyAppName "NEXORA Local Agent"
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppPublisher "RevelaCode"
#define MyAppExeName "NEXORA.LocalAgent.exe"

[Setup]
AppId={{7A8EB9D5-BB0B-4E2A-A2DA-6E7FC4DAA801}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\NEXORA\Local Agent
DefaultGroupName=NEXORA
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64
OutputDir=..\artifacts\windows
OutputBaseFilename=NEXORA-Local-Agent-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=yes
RestartApplications=no
SetupLogging=yes

[Dirs]
Name: "{localappdata}\NEXORA\Agent"
Name: "{localappdata}\NEXORA\Agent\logs"
Name: "{localappdata}\NEXORA\Foundry"

[Files]
Source: "..\dist\NEXORA.LocalAgent\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\NEXORA Local Agent"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{userstartup}\NEXORA Local Agent"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Flags: runhidden nowait

[UninstallRun]
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""NEXORA Local Agent"" /F"; Flags: runhidden; RunOnceId: "RemoveNexoraLocalAgentTask"
Filename: "{sys}\taskkill.exe"; Parameters: "/IM {#MyAppExeName} /T /F"; Flags: runhidden; RunOnceId: "StopNexoraLocalAgent"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
procedure RegisterManagedAgentTask;
var
  AgentPath: String;
  ResultCode: Integer;
  Parameters: String;
begin
  AgentPath := ExpandConstant('{app}\{#MyAppExeName}');

  { The per-user Startup shortcut remains the sign-in fallback and starts
    the agent as soon as the user signs in. This one-minute task is a
    lightweight supervisor: if the agent has crashed, it starts it again.
    The executable's named mutex exits immediately when an instance is
    already running. /IT keeps this user-scoped task inside the signed-in
    interactive session. }
  { Keep the executable path quoted inside schtasks' /TR argument so
    profile and install directories containing spaces remain intact. }
  { schtasks parses /TR as a command line of its own. Escape an inner
    quote pair around the executable while quoting the complete /TR value;
    otherwise paths containing spaces are split into Command and Arguments. }
  Parameters :=
    '/Create /SC MINUTE /MO 1 /TN "NEXORA Local Agent" /TR "\"' +
    AgentPath + '\""' + ' /RL LIMITED /IT /F';

  Log('Registering NEXORA Local Agent supervisor with schtasks: ' + Parameters);

  if not Exec(ExpandConstant('{sys}\schtasks.exe'), Parameters, '',
    SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    RaiseException('Could not launch Windows Task Scheduler to register the NEXORA Local Agent supervisor.');

  if ResultCode <> 0 then
    RaiseException('Windows Task Scheduler rejected the NEXORA Local Agent supervisor registration (exit ' +
      IntToStr(ResultCode) + ').');

  Log('schtasks supervisor registration exit code: ' + IntToStr(ResultCode));
  Log('NEXORA Local Agent per-user supervisor task registered (every minute; single-instance mutex prevents duplicate workers).');
  if not Exec(ExpandConstant('{sys}\schtasks.exe'),
    '/Run /TN "NEXORA Local Agent"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Log('Could not immediately start the NEXORA Local Agent supervisor task; the Startup shortcut remains available.')
  else if ResultCode <> 0 then
    Log('NEXORA Local Agent supervisor task was registered but could not be started immediately (exit ' +
      IntToStr(ResultCode) + ').');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    RegisterManagedAgentTask;
end;
