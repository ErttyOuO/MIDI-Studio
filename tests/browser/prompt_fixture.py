"""Run the AI prompt regression UI with synthetic jobs, outside the real libraries."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def serve(folder):
    os.environ["MIDI_STUDIO_SONG_LIBRARY"] = str(folder)
    os.environ["MIDI_STUDIO_MIDI_LIBRARY"] = str(folder / "import")
    import app
    from transcription import export_tracks, waveform_peaks

    notes = [[i, i + .75, 60 + i % 8, 70] for i in range(1, 30)]
    tracks = [dict(name="Piano", program=0, drum=False, notes=notes, pedals=[[1, 2.1]])]
    audio = np.sin(2 * np.pi * 220 * np.arange(480000) / 16000).astype("f4") * .08
    first = folder / f"{1:032d}"
    first.mkdir()
    sf.write(first / "input", audio, 16000, format="WAV")
    audio.tofile(first / "prepared.f32")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", first / "input", first / "original.mp3"], check=True)
    export_tracks(tracks, first / "r0", 30, 120, piano_solo=True)
    score = app.midi_library.store_score((first / "r0/piano.mid").read_bytes())
    jobs = [
        ("測試鋼琴", "piano_solo", dict(repair_available=True)),
        ("測試預覽", "piano_solo", dict(preview_range=[70.2, 100.2], repair_available=True)),
        ("測試匯入", "midi_import", dict(midi_key=score, binding=None)),
        ("測試改編", "groove_beta", {}),
        ("測試裁切", "piano_solo", dict(result_kind="crop")),
    ]
    for index, (filename, workflow, props) in enumerate(jobs, 1):
        target = folder / f"{index:032d}"
        if target != first:
            shutil.copytree(first / "r0", target / "r0")
            shutil.copy(first / "original.mp3", target / "original.mp3")
        record = dict(filename=filename, workflow=workflow, revision=0, alignment="off", original=True,
                      duration=30, sample_count=len(audio), tracks=tracks, submitted_at=index,
                      state="done", percent=100, stage="已完成", completed_version=app.song_library.VERSION,
                      bpm=120, rhythmSource="mixture", waveform=waveform_peaks(audio), **props)
        app.song_library.save_job(folder, target.name, record)
    app.WORKSPACE.cleanup()
    app.LIBRARY = folder
    app.WORKSPACE = SimpleNamespace(name=str(folder))
    app.JOBS, app.LONG_SOURCES = app.song_library.restore(folder)
    app.run_server(SimpleNamespace(prepare_workers=1, port=0, no_browser=True))


if __name__ == "__main__":
    with TemporaryDirectory(prefix="midi-prompt-tests-") as scratch:
        serve(Path(scratch))
