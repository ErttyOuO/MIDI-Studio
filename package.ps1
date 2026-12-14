param(
    [string]$OutputDirectory = (Join-Path $PSScriptRoot 'dist'),
    [string]$GitHubDirectory
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Utility/Microsoft.PowerShell.Utility.psd1')

# Discover source files by type. Only known source directories are traversed.
$sourceFolders = 'assets', 'docs', 'src', 'web', 'static', 'templates', 'experiments'
$excludedFolders = '__pycache__', 'cache', 'dist', 'engine', 'models', 'node_modules', 'outputs', 'tests', 'venv'
$sourceTypes = '.cmd', '.css', '.html', '.js', '.jsx', '.mjs', '.ps1', '.py', '.ts', '.tsx'
$assetTypes = '.avif', '.gif', '.ico', '.jpeg', '.jpg', '.json', '.png', '.svg', '.webp', '.woff', '.woff2'

if ($GitHubDirectory) { $sourceFolders += @("tests","windows"); $sourceTypes += @(".cs",".iss",".ico",".txt") }

function Get-SourceFiles($directory, [switch]$Nested) {
    foreach ($item in (Get-ChildItem -LiteralPath $directory)) {
        if ($item.Name.StartsWith('.') -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        if ($item.PSIsContainer) {
            if (($Nested -and $item.Name -notin $excludedFolders) -or $item.Name -in $sourceFolders) {
                Get-SourceFiles $item.FullName -Nested
            }
            continue
        }
        if ($item.Name -like 'test_*.py' -and -not $GitHubDirectory) { continue }
        if ($item.Extension -in $sourceTypes -or ($Nested -and $item.Extension -in $assetTypes) -or
            $item.Name -match '^(README|DEVELOPMENT_HISTORY|PACKAGING|CHANGELOG|LICENSE|NOTICE)(\.(md|txt))?$' -or
            $item.Name -match '(^requirements.*\.txt$|^pyproject\.toml$|[-_.]LICENSE\.(md|txt)$)' -or
            ($Nested -and $item.Extension -eq '.md')) {
            $item
        }
    }
}

$files = @(Get-SourceFiles $PSScriptRoot | Sort-Object FullName)
foreach ($required in 'app.py', 'web\index.html', 'web\studio.js', 'setup.ps1', 'setup-tsumugi.ps1', 'requirements.txt', 'Start-MIDI-Studio.cmd', 'docs\PACKAGING.md') {
    if ((Join-Path $PSScriptRoot $required) -notin $files.FullName) { throw "Missing release file: $required" }
}

if ($GitHubDirectory) {
    $fullPath = [IO.Path]::GetFullPath($GitHubDirectory)
    if ($fullPath -eq $PSScriptRoot -or
        ((Test-Path -LiteralPath $fullPath) -and @(Get-ChildItem -LiteralPath $fullPath -Force).Count)) {
        throw 'Choose a new or empty directory for the GitHub source export.'
    }
    $files += Get-Item -LiteralPath (Join-Path $PSScriptRoot '.gitignore') -Force
    foreach ($file in $files) {
        $relative = $file.FullName.Substring($PSScriptRoot.Length + 1)
        $destination = Join-Path $fullPath $relative
        [IO.Directory]::CreateDirectory((Split-Path -Parent $destination)) | Out-Null
        Copy-Item -LiteralPath $file.FullName -Destination $destination
    }
    Write-Host "$fullPath ($($files.Count) source files)"
    return
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
Add-Type -AssemblyName System.IO.Compression
$destination = New-Item -ItemType Directory -Path $OutputDirectory -Force
$archivePath = Join-Path $destination.FullName ('MIDI-Studio-{0}.zip' -f (Get-Date -Format 'yyyyMMdd-HHmmssfff'))
$stagingPath = "$archivePath.partial"
$archive = [IO.Compression.ZipFile]::Open($stagingPath, [IO.Compression.ZipArchiveMode]::Create)
try {
    try {
        foreach ($file in $files) {
            $relative = $file.FullName.Substring($PSScriptRoot.Length + 1).Replace('\', '/')
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, "MIDI-Studio/$relative", 'Optimal') | Out-Null
        }
    } finally {
        $archive.Dispose()
    }
    Move-Item -LiteralPath $stagingPath -Destination $archivePath
} finally {
    if (Test-Path -LiteralPath $stagingPath) { Remove-Item -LiteralPath $stagingPath }
}

$bytes = (Get-Item -LiteralPath $archivePath).Length
Write-Host "$archivePath ($bytes bytes, $($files.Count) files)"
Write-Host "SHA256: $((Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $archivePath).Hash)"
