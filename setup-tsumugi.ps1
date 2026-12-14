$ErrorActionPreference = 'Stop'
$runtime = if ($env:MIDI_STUDIO_TSUMUGI_HOME) { $env:MIDI_STUDIO_TSUMUGI_HOME }
           else { Join-Path $env:LOCALAPPDATA 'MIDI-Studio\tsumugi-v2' }
$runtime = [System.IO.Path]::GetFullPath($runtime)
Get-Command py, git, curl.exe, tar.exe, ffmpeg -ErrorAction Stop | Out-Null
New-Item -ItemType Directory -Path $runtime -Force | Out-Null

function Invoke-Native {
    param([string]$Program, [Parameter(ValueFromRemainingArguments=$true)][string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE." }
}

function Sync-Upstream($name, $url, $commit) {
    $path = Join-Path $runtime $name
    if (!(Test-Path -LiteralPath (Join-Path $path '.git'))) {
        Invoke-Native git clone --no-checkout --depth 1 $url $path
    }
    if ((git -C $path rev-parse HEAD) -ne $commit) {
        Invoke-Native git -C $path fetch --depth 1 origin $commit
    }
    Invoke-Native git -C $path checkout --detach $commit
}

Sync-Upstream 'cover' 'https://github.com/anime-song/tsumugi-piano-cover.git' '36f50c1d76ac36b11c7c9de701d231649ba17680'
Sync-Upstream 'transcriber' 'https://github.com/anime-song/tsumugi.git' 'f97690a37ee22d6bad0074bd0723cf6587758002'

$bootstrap = Join-Path $runtime '.venv'
$uv = Join-Path $bootstrap 'Scripts\uv.exe'
if (!(Test-Path -LiteralPath $uv)) {
    Invoke-Native py -3.12 -m venv $bootstrap
    Invoke-Native (Join-Path $bootstrap 'Scripts\python.exe') -m pip install uv
}

$ffmpegFolder = Join-Path $runtime 'ffmpeg-shared'
if (!(Test-Path -LiteralPath (Join-Path $ffmpegFolder 'bin\avcodec-62.dll'))) {
    $archive = Join-Path $runtime 'ffmpeg-8.1-shared.zip'
    $url = 'https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-win64-gpl-shared-8.1.zip'
    Invoke-Native curl.exe --fail --location --retry 2 --output $archive $url
    New-Item -ItemType Directory -Path $ffmpegFolder -Force | Out-Null
    Invoke-Native tar.exe -xf $archive --strip-components 1 -C $ffmpegFolder
    if (!(Test-Path -LiteralPath (Join-Path $ffmpegFolder 'bin\avcodec-62.dll'))) {
        throw 'FFmpeg shared libraries could not be installed.'
    }
    Remove-Item -LiteralPath $archive
}

$transcriber = Join-Path $runtime 'transcriber'
$python = Join-Path $transcriber '.venv\Scripts\python.exe'
Invoke-Native $uv sync --project $transcriber --python 3.12 --locked --extra stem --extra sheetsage --no-dev
Invoke-Native $uv pip install --python $python symusic safetensors pillow
Invoke-Native $python -c "import torch, sheetsage2_refined, symusic, safetensors; print('CUDA:', torch.cuda.is_available())"
Set-Content -LiteralPath (Join-Path $runtime 'ready') -Value 'Tsumugi V2'
Write-Host 'Tsumugi V2 ready. Model weights are downloaded on the first run.'
