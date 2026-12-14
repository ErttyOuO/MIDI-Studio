"""Share the accelerator across local MIDI Studio sessions."""
from contextlib import contextmanager
from errno import EACCES, EAGAIN, EDEADLK
import os
from pathlib import Path
import shutil
import subprocess
import time


def lock_path():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MIDI-Studio" / "gpu.lock"


def available_memory():
    """Use a conservative guard on single-GPU NVIDIA systems, including older sessions."""
    tool = shutil.which("nvidia-smi")
    if not tool:
        return True
    try:
        rows = subprocess.check_output(
            [tool, "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits"],
            text=True, timeout=3, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).strip().splitlines()
        if len(rows) != 1:
            return True
        free, total = map(int, rows[0].split(","))
        return free >= min(4608, total * .60)
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


@contextmanager
def gpu_slot(waiting, check_cancel, *, path=None):
    if os.name == "nt":
        import msvcrt

        def lock(file):
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        def lock(file):
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    path = path or lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        warned = False
        while True:
            check_cancel()
            try:
                lock(file)
            except OSError as error:
                if error.errno not in (EACCES, EAGAIN, EDEADLK) and getattr(error, "winerror", None) != 33:
                    raise
                if not warned:
                    waiting("等待其他 MIDI Studio 工作釋放顯卡")
                    warned = True
                time.sleep(.75)
            else:
                break
        while not available_memory():
            check_cancel()
            waiting("等待顯卡記憶體釋放 · 可能有舊工作室或其他程式仍在使用")
            time.sleep(2)
        check_cancel()
        yield
