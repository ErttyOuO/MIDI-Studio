[Setup]
AppId=MIDIStudio.Local.Desktop
AppName=MIDI Studio
AppVersion=0.2.37
DefaultDirName={localappdata}\Programs\MIDI Studio
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=studio.ico
UninstallDisplayIcon={app}\MIDI Studio.exe
OutputDir=..\dist
OutputBaseFilename=MIDI-Studio-Setup-0.2.37-x64-r2
Compression=lzma2
SolidCompression=yes
InfoBeforeFile=install.txt
AppMutex=Local\MIDIStudio.Desktop.Running

[Languages]
Name: "zhTW"; MessagesFile: "compiler:Languages\ChineseTraditional.isl"

[Files]
Source: "..\output\windows-build\MIDI Studio.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\app.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\setup*.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\requirements*.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\src\*.py"; DestDir: "{app}\src"; Flags: ignoreversion recursesubdirs
Source: "..\web\*"; DestDir: "{app}\web"; Flags: ignoreversion recursesubdirs
Source: "..\assets\*.txt"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\*"; DestDir: "{app}\docs"; Flags: ignoreversion recursesubdirs
Source: "..\experiments\README.md"; DestDir: "{app}\experiments"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\MIDI Studio"; Filename: "{app}\MIDI Studio.exe"
Name: "{autodesktop}\MIDI Studio"; Filename: "{app}\MIDI Studio.exe"

[Run]
Filename: "{app}\MIDI Studio.exe"; Parameters: "--prepare"; StatusMsg: "正在準備轉譜環境，首次安裝需要網路，請勿關閉安裝視窗。"; Flags: waituntilterminated
Filename: "{app}\MIDI Studio.exe"; Description: "開啟 MIDI Studio"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\.downloads"
Type: filesandordirs; Name: "{app}\engine"
Type: filesandordirs; Name: "{app}\src\__pycache__"
Type: files; Name: "{app}\assets\GeneralUser-GS.sf2"
Type: files; Name: "{app}\desktop.log"
