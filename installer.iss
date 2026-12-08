[Setup]
AppName=Open Video Downloader
AppVersion=1.0.0
AppPublisher=Abhinav
DefaultDirName={autopf}\OpenVideoDownloader
DefaultGroupName=Open Video Downloader
OutputDir=installer_output
OutputBaseFilename=OpenVideoDownloader_Setup
Compression=lzma2/max
SolidCompression=yes
PrivilegesRequired=lowest
WizardStyle=modern dynamic
DisableProgramGroupPage=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "dist\OpenVideoDownloader\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Open Video Downloader"; Filename: "{app}\OpenVideoDownloader.exe"
Name: "{autodesktop}\Open Video Downloader"; Filename: "{app}\OpenVideoDownloader.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OpenVideoDownloader.exe"; Description: "Launch Open Video Downloader"; Flags: nowait postinstall skipifsilent