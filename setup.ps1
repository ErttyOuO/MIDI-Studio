param([switch]$Cpu, [switch]$Launch)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Utility/Microsoft.PowerShell.Utility.psd1')

function Invoke-Checked($command, [string[]]$arguments) {
    & $command @arguments
    if ($LASTEXITCODE -ne 0) { throw "$command failed ($LASTEXITCODE)" }
}

function Get-Asset($url, $output, $sha256) {
    if ((Test-Path -LiteralPath $output) -and (Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $output).Hash -eq $sha256) { return }
    $partial = "$output.partial"
    Invoke-Checked curl.exe @('-fL', '--retry', '3', $url, '-o', $partial)
    if ((Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $partial).Hash -ne $sha256) { throw "Checksum mismatch: $output" }
    Move-Item -LiteralPath $partial -Destination $output -Force
}

function Install-PreviewTone {
    try {
        Invoke-Checked $python @('src/piano_preview.py')
    } catch {
        Write-Warning 'Yamaha preview tone could not be installed. MIDI Studio will use the classic piano tone and retry the next time it starts.'
    }
}

function Update-ProcessPath {
    $env:Path = (@(
        $env:Path
        [Environment]::GetEnvironmentVariable('Path', 'Machine')
        [Environment]::GetEnvironmentVariable('Path', 'User')
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Launcher')
    ) | Where-Object { $_ }) -join ';'
}

function Install-Tool($package) {
    if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
        throw "Missing $package. Install WinGet or the prerequisite manually. See docs/PACKAGING.md."
    }
    Write-Host "Installing $package with WinGet..."
    Invoke-Checked winget.exe @('install', '--id', $package, '--exact', '--source', 'winget', '--no-upgrade')
    Update-ProcessPath
}

function Get-Python312 {
    $ErrorActionPreference = 'Continue'
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        $path = & py.exe -3.12 -c 'import sys; print(sys.executable)' 2>$null
        if ($LASTEXITCODE -eq 0) { return $path }
    }
}

$revision = '5e66c1ea173a8186e0d20432b841d3180cc015b5'
$repo = 'https://huggingface.co/spaces/mimbres/YourMT3'
$experiment = 'mc13_256_g4_all_v7_mt3f_sqr_rms_moe_wf4_n8k2_silu_rope_rp_b80_ps2'
$checkpoint = "amt/logs/2024/$experiment/checkpoints/model.ckpt"
$python = '.\.venv\Scripts\python.exe'
$stampPath = '.downloads/setup.sha256'
$previousStamp = if (Test-Path -LiteralPath $stampPath) { Get-Content -LiteralPath $stampPath -Raw }
$build = if ($Cpu -or ($Launch -and $previousStamp -like 'cpu:*') -or
             -not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) { 'cpu' } else { 'cu128' }
$stamp = "${build}:$((Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $PSCommandPath).Hash):$((Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath 'requirements.txt').Hash)"
$ready = $previousStamp -and $previousStamp.Trim() -eq $stamp -and
         (Test-Path -LiteralPath $python) -and (Test-Path -LiteralPath 'engine/amt/src') -and
         (Test-Path -LiteralPath "engine/$checkpoint") -and (Test-Path -LiteralPath 'assets/GeneralUser-GS.sf2') -and
         (Test-Path -LiteralPath '.downloads/basic-pitch/basic_pitch/saved_models/icassp_2022/nmp.onnx')

Update-ProcessPath
if (-not (Get-Command ffmpeg.exe -ErrorAction SilentlyContinue) -or
    -not (Get-Command ffprobe.exe -ErrorAction SilentlyContinue)) {
    Install-Tool 'Gyan.FFmpeg'
}
Get-Command ffmpeg.exe, ffprobe.exe -ErrorAction Stop | Out-Null

if ($Launch -and $ready) {
    Install-PreviewTone
    & $python app.py @args
    exit $LASTEXITCODE
}

if (-not (Get-Command git.exe -ErrorAction SilentlyContinue)) { Install-Tool 'Git.Git' }
Get-Command git.exe, curl.exe -ErrorAction Stop | Out-Null
if (-not (Test-Path -LiteralPath $python)) {
    $basePython = Get-Python312
    if (-not $basePython) {
        Install-Tool 'Python.Python.3.12'
        $basePython = Get-Python312
    }
    if (-not $basePython) { throw 'Python 3.12 was not detected. Restart Start-MIDI-Studio.cmd. See docs/PACKAGING.md.' }
    Invoke-Checked $basePython @('-m', 'venv', '.venv')
}

$previousSmudge = $env:GIT_LFS_SKIP_SMUDGE
try {
    $env:GIT_LFS_SKIP_SMUDGE = '1'
    if (-not (Test-Path -LiteralPath 'engine/.git')) {
        Invoke-Checked git @('-c', 'core.longpaths=true', 'clone', '--no-checkout', $repo, 'engine')
    }
    Invoke-Checked git @('-C', 'engine', 'config', 'core.longpaths', 'true')
    if ((git -C engine rev-parse HEAD) -ne $revision -or -not (Test-Path -LiteralPath 'engine/amt/src')) {
        Invoke-Checked git @('-C', 'engine', 'fetch', '--depth', '1', $repo, $revision)
        Invoke-Checked git @('-C', 'engine', 'checkout', '--detach', $revision)
    }
} finally {
    $env:GIT_LFS_SKIP_SMUDGE = $previousSmudge
}
New-Item -ItemType Directory -Force -Path (Split-Path "engine/$checkpoint") | Out-Null
Get-Asset "$repo/resolve/$revision/${checkpoint}?download=true" "engine/$checkpoint" '7427055b51c3c8c86f6a35493cf0741d8db29186052055b59193590a82e6ec01'
$sfRepo = 'https://raw.githubusercontent.com/mrbumpy409/GeneralUser-GS/684543d5e5efaef08d02be50dcda8d552478fa60'
New-Item -ItemType Directory -Force -Path assets | Out-Null
Get-Asset "$sfRepo/GeneralUser-GS.sf2" 'assets/GeneralUser-GS.sf2' '9575028c7a1f589f5770fccc8cff2734566af40cd26ed836944e9a5152688cfe'
if (-not (Test-Path -LiteralPath 'assets/GeneralUser-GS-LICENSE.txt')) {
    Invoke-Checked curl.exe @('-fsSL', "$sfRepo/documentation/LICENSE.txt", '-o', 'assets/GeneralUser-GS-LICENSE.txt')
}
Invoke-Checked $python @('-m', 'pip', 'install', "torch==2.7.1+$build", "torchaudio==2.7.1+$build",
                         '--index-url', "https://download.pytorch.org/whl/$build")
Invoke-Checked $python @('-m', 'pip', 'install', '-r', 'requirements.txt')
# The upstream wheel declares TensorFlow <2.15.1, which has no Python 3.12 Windows wheel.
# Install the official package in an app-local directory and use its bundled ONNX model.
Invoke-Checked $python @('-m', 'pip', 'install', '--no-deps', '--upgrade',
                         '--target', '.downloads/basic-pitch', 'basic-pitch==0.4.0')
Invoke-Checked $python @('-m', 'pip', 'check')
Install-PreviewTone
Set-Content -LiteralPath $stampPath -Value $stamp -Encoding ASCII
if ($Launch) {
    & $python app.py @args
    exit $LASTEXITCODE
}
Write-Host 'Ready. Run Start-MIDI-Studio.cmd'


