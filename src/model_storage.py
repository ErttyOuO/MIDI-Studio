"""Measure the files used by the analysis guide without loading any models."""
import os
from pathlib import Path
from stat import S_ISREG

from accompaniment import CHECKPOINT_NAME
from piano_preview import yamaha_font
from tsumugi_workflow import CHECKPOINT, runtime_home

ROOT = Path(__file__).resolve().parents[1]


def file_bytes(paths):
    total = 0
    seen = set()
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        identity = (stat.st_dev, stat.st_ino) if stat.st_ino else path.resolve()
        if identity not in seen and S_ISREG(stat.st_mode):
            seen.add(identity)
            total += stat.st_size
    return total or None


def installed_sizes(scope=None):
    home = Path.home()
    local_cache = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    hf = Path(os.environ.get("HF_HOME") or local_cache / "huggingface")
    hub = Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or hf / "hub")
    torch_cache = Path(os.environ.get("TORCH_HOME") or local_cache / "torch")
    runtime = runtime_home()
    basic = ROOT / ".downloads/basic-pitch/basic_pitch/saved_models/icassp_2022/nmp.onnx"

    def hub_files(repo):
        return (p for p in (hub / ("models--" + repo.replace("/", "--")) / "blobs").glob("*")
                if not p.name.endswith(".incomplete"))

    models = {
        "byteDance": [home / "piano_transcription_inference_data" / CHECKPOINT_NAME],
        "basicPitch": [basic],
        "tsumugi": (runtime / "transcriber/checkpoints").glob("*.pth"),
        "stemSplitter": [local_cache / "stem_splitter/weights/stem_splitter.pt"],
        "sheetSage": hub_files("anime-song/SheetSage2-Refined"),
        "cover": hub_files(CHECKPOINT),
        "demucs": [torch_cache / "hub/checkpoints/955717e8-8726e21a.th"],
        "crepe": [ROOT / ".venv/Lib/site-packages/torchcrepe/assets/full.pth"],
        "soundfont": [ROOT / "assets/GeneralUser-GS.sf2"],
        "yamahaSoundfont": [yamaha_font()],
    }
    runtimes = {
        "runtime": (Path(folder) / name for folder, _, files in os.walk(runtime) for name in files),
        "studioRuntime": (Path(folder) / name for folder, _, files in os.walk(ROOT / ".venv") for name in files),
    }
    groups = models if scope == "models" else runtimes if scope == "runtime" else models | runtimes
    return {name: file_bytes(paths) for name, paths in groups.items()}
