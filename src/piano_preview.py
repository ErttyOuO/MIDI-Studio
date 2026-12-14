"""The optional Yamaha soundfont and cached pure-piano audio preview."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory


ARCHIVE = ("https://freepats.zenvoid.org/Piano/YDP-GrandPiano/"
           "YDP-GrandPiano-SF2-20160804.tar.bz2")
MEMBER = "YDP-GrandPiano-SF2-20160804/YDP-GrandPiano-20160804.sf2"
ARCHIVE_SHA = "d243dc3e182a60df2a16e92828c1821cf3eb5748b45e2e2bdcfa9cf7af056026"
FONT_SHA = "8757076aecf80abdad1e8f8f6168370399b06f94481796986e6e75ceca09ad21"
FONT_SIZE = 118_398_836
YAMAHA_PREVIEW = "piano-yamaha.mp3"
CREDIT = "Zenph Studios / OLPC, adapted by Roberto Gordo Saez / FreePats. CC BY 3.0."


def yamaha_font():
    return (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MIDI-Studio"
            / "soundfonts" / Path(MEMBER).name)


def yamaha_available():
    try:
        return yamaha_font().stat().st_size == FONT_SIZE
    except OSError:
        return False


def checksum(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def install_yamaha():
    font = yamaha_font()
    if yamaha_available() and checksum(font) == FONT_SHA:
        return
    font.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=font.parent) as work:
        archive = Path(work) / "piano.tar.bz2"
        print("Downloading Yamaha Disklavier piano tone (about 35 MiB)...", flush=True)
        subprocess.run(["curl.exe", "-fLsS", "--retry", "1", "--connect-timeout", "10", "--max-time", "45",
                        "--max-filesize", "40000000", "-o", str(archive), ARCHIVE], check=True)
        if checksum(archive) != ARCHIVE_SHA:
            raise ValueError("Invalid Yamaha archive checksum")
        staged = Path(work) / font.name
        with tarfile.open(archive) as bundle:
            member = bundle.getmember(MEMBER)
            if not member.isfile() or member.size != FONT_SIZE:
                raise ValueError("Invalid Yamaha soundfont in archive")
            with bundle.extractfile(member) as source, staged.open("wb") as output:
                shutil.copyfileobj(source, output)
        if checksum(staged) != FONT_SHA:
            raise ValueError("Invalid Yamaha soundfont checksum")
        staged.replace(font)


def level(path):
    result = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path),
                             "-af", "volumedetect", "-f", "null", "-"],
                            capture_output=True, encoding="utf-8", errors="replace", check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    mean = re.search(r"mean_volume: (-?[\d.]+) dB", result.stderr)
    peak = re.search(r"max_volume: (-?[\d.]+) dB", result.stderr)
    return (float(mean[1]), float(peak[1])) if mean and peak else (-91., -91.)


def yamaha_gain(wave, classic):
    original, _ = level(classic)
    current, peak = level(wave)
    return min(18., original - current, -2. - peak)


def render_yamaha_preview(folder, duration):
    from transcription import render_midi

    midi, classic = folder / "piano.mid", folder / "piano.mp3"
    with TemporaryDirectory(dir=folder) as work:
        wave = Path(work) / "piano.wav"
        mp3 = Path(work) / YAMAHA_PREVIEW
        render_midi(midi, wave, duration, soundfont=yamaha_font())
        gain = yamaha_gain(wave, classic)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wave),
                        "-af", f"volume={gain:.2f}dB", "-c:a", "libmp3lame", "-q:a", "4",
                        "-metadata", "title=Yamaha Disklavier Pro Piano Multisamples",
                        "-metadata", "comment=" + CREDIT + " https://creativecommons.org/licenses/by/3.0/",
                        str(mp3)], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        mp3.replace(folder / YAMAHA_PREVIEW)


if __name__ == "__main__":
    try:
        install_yamaha()
    except (OSError, subprocess.SubprocessError, tarfile.TarError, KeyError, ValueError) as error:
        raise SystemExit(f"Yamaha preview soundfont unavailable: {error}") from error
