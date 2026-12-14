param([string]$Compiler = "$PSScriptRoot\..\output\windows-build\compiler\ISCC.exe")
$ErrorActionPreference='Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    New-Item -ItemType Directory -Force output/windows-build | Out-Null
    & "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /codepage:65001 /target:winexe /platform:x64 /win32icon:windows\studio.ico '/out:output\windows-build\MIDI Studio.exe' .\windows\Studio.cs
    if ($LASTEXITCODE) { throw 'Launcher compilation failed' }
    & $Compiler /Qp windows/studio.iss
    if ($LASTEXITCODE) { throw 'Installer compilation failed' }
} finally { Pop-Location }

