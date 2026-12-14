"""Local MIDI originals and audio bindings, stored independently of working jobs."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import uuid

import mido

WORKFLOW = "midi_import"
ROOT = Path(os.environ.get("MIDI_STUDIO_MIDI_LIBRARY") or
            Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MIDI-Studio" / "midi-library")
MAX_MIDI_BYTES = 16 * 1024 * 1024


def store_score(data):
    if len(data) > MAX_MIDI_BYTES:
        raise ValueError("MIDI 檔須小於 16 MB。")
    try:
        midi = mido.MidiFile(file=BytesIO(data))
        duration = midi.length
    except (EOFError, OSError, ValueError, TypeError, IndexError, KeyError, ZeroDivisionError) as error:
        raise ValueError("無法讀取 MIDI，請選擇有效的 Type 0 或 Type 1 檔案。") from error
    if not 0 < duration <= 1800:
        raise ValueError("請選擇可播放且不超過 30 分鐘的 MIDI。")
    key = hashlib.sha256(data).hexdigest()
    folder = ROOT / key
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "original.mid"
    if not target.is_file():
        pending = folder / (uuid.uuid4().hex + ".partial")
        try:
            pending.write_bytes(data)
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)
    return key


def get_binding(key):
    try:
        folder = ROOT / key
        binding = json.loads((folder / "binding.json").read_text(encoding="utf-8"))
        # A missing recording must not prevent opening the original score.
        if not isinstance(binding, dict) or not isinstance(binding.get("name"), str):
            return None
        name = binding.get("file")
        if isinstance(name, str) and Path(name).name == name and (folder / name).is_file():
            return binding
    except (FileNotFoundError, ValueError):
        return None
    return None


def save_binding(key, binding):
    folder = ROOT / key
    pending = folder / (uuid.uuid4().hex + ".partial")
    try:
        pending.write_text(json.dumps(binding, ensure_ascii=False), encoding="utf-8")
        pending.replace(folder / "binding.json")
    finally:
        pending.unlink(missing_ok=True)


def render_import(folder, key, binding, report):
    import numpy as np
    import pretty_midi
    from transcription import decode_audio, render_midi, waveform_peaks
    from separation import RATE

    original = ROOT / key / "original.mid"
    score = mido.MidiFile(original)
    duration = score.length
    if binding:
        audio, _ = decode_audio(ROOT / key / binding["file"], folder / "original.mp3",
                                preview_min_duration=duration)
        duration = max(duration, len(audio) / RATE)
        if len(audio) < round(duration * RATE):
            audio = np.pad(audio, (0, round(duration * RATE) - len(audio)))
        waveform = waveform_peaks(audio)
    else:
        waveform = []
    output = folder / "r0"
    output.mkdir(exist_ok=True)
    wav = output / "piano.wav"
    report("渲染匯入的 MIDI", 45)
    render_midi(original, wav, duration)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav),
                    "-c:a", "libmp3lame", "-q:a", "4", str(output / "piano.mp3")], check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    wav.unlink()
    if not binding:
        # A valid 30-minute score can have a rendered release tail past the import limit.
        audio, _ = decode_audio(output / "piano.mp3", folder / "original.mp3", waveform_seconds=duration)
        waveform = waveform_peaks(audio[:round(duration * RATE)])
    parts = pretty_midi.PrettyMIDI(str(original)).instruments
    report("試聽已就緒", 98, original=True, duration=duration, waveform=waveform)
    return [{"program": index, "name": part.name or f"音軌 {index + 1}", "drum": part.is_drum,
             "notes": sorted([note.start, note.end, note.pitch, note.velocity] for note in part.notes)}
            for index, part in enumerate(parts)]
