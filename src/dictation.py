"""Local Mandarin dictation for the prompt editor."""
from functools import lru_cache
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from piano_preview import checksum

MAX_RECORDING_BYTES = 4 * 1024 * 1024
RATE = 16000
MODEL_URL = "https://huggingface.co/Systran/faster-whisper-base/resolve/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66/"
MODEL_FILES = {
    "config.json": (2309, "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a"),
    "model.bin": (145217532, "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"),
    "tokenizer.json": (2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
    "vocabulary.txt": (459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class InvalidRecording(ValueError):
    pass


@lru_cache(maxsize=1)
def speech_model():
    from faster_whisper import WhisperModel
    from filelock import FileLock

    folder = (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MIDI-Studio" /
              "speech-models" / "whisper-base-ebe41f7")
    folder.mkdir(parents=True, exist_ok=True)
    with FileLock(folder / ".download.lock", timeout=180), TemporaryDirectory(dir=folder) as work:
        for name, (size, digest) in MODEL_FILES.items():
            target = folder / name
            if target.is_file() and target.stat().st_size == size and checksum(target) == digest:
                continue
            staged = Path(work) / name
            subprocess.run(["curl.exe", "-fsSL", "--connect-timeout", "10", "--max-time", "120",
                            "--max-filesize", str(size), "-o", str(staged), MODEL_URL + name],
                           check=True, creationflags=NO_WINDOW)
            if staged.stat().st_size != size or checksum(staged) != digest:
                raise OSError("Unexpected dictation model checksum")
            staged.replace(target)
    return WhisperModel(str(folder), device="cpu", compute_type="int8", cpu_threads=2, local_files_only=True)


def transcribe(recording):
    import numpy as np
    from opencc import OpenCC

    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-map", "0:a:0",
         "-vn", "-t", "31", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1"],
        input=recording, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, creationflags=NO_WINDOW,
    )
    if result.returncode or len(result.stdout) < RATE:
        raise InvalidRecording("錄音太短或無法讀取，請再錄一次。")
    audio = np.frombuffer(result.stdout, dtype="<f4")
    segments, _ = speech_model().transcribe(
        audio, language="zh", beam_size=3, condition_on_previous_text=False, vad_filter=True,
        vad_parameters={"min_speech_duration_ms": 180},
        initial_prompt="這是關於鋼琴、主旋律、伴奏、音準、節奏、落鍵和殘響的繁體中文轉譜回饋。",
    )
    text = "".join(segment.text for segment in segments).strip()
    return OpenCC("s2t").convert(text) if text else ""
