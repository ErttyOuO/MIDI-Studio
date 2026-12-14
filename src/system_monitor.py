"""Short-lived machine utilization sample shared by all open studio tabs."""
import csv
import shutil
import subprocess
import threading
import time

import psutil

_lock = threading.Lock()
_sample = {}
_sample_at = float("-inf")


def gpu_usage():
    tool = shutil.which("nvidia-smi")
    if not tool:
        return None, None
    try:
        output = subprocess.run(
            [tool, "--query-gpu=name,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=1.5, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
        cards = [(int(percent), name.strip()) for name, percent in csv.reader(output.splitlines())
                 if percent.strip().isdigit() and 0 <= int(percent) <= 100]
        return max(cards, default=(None, None))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None


def system_usage():
    global _sample, _sample_at
    with _lock:
        if time.monotonic() - _sample_at >= 3:
            cpu = psutil.cpu_percent(interval=.1)
            gpu, name = gpu_usage()
            _sample = {"cpu": round(cpu), "gpu": gpu, "gpu_name": name}
            _sample_at = time.monotonic()
        return _sample
