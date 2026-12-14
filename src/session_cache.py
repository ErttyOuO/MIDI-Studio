"""Size and prune transient analysis artifacts in the current workspace."""
import os
from pathlib import Path
from stat import S_ISREG
from piano_preview import YAMAHA_PREVIEW


# Keep the original upload, the rendered audio, revisions and editing caches.
REBUILDABLE = {"source.mid", "source-velocity-fallback.json", "groove.mid", "groove-expressive.mid",
               "groove-vocals.npy", "groove-vocal-frames.npy", "melody-held.mid", "steady.mid",
               "source.wav", "live-render.mid", "live-render.wav"}


def cache_files(folder):
    for directory, children, names in os.walk(folder):
        children[:] = [name for name in children
                       if not (child := Path(directory) / name).is_symlink() and not child.is_junction()]
        for name in names:
            path = Path(directory) / name
            try:
                stat = path.lstat()
            except OSError:
                continue
            if S_ISREG(stat.st_mode):
                yield path, stat


def rebuildable(path, folder, job, protect_source):
    relative = path.relative_to(folder)
    if relative.name == "job.json":
        return False
    if job["removed"]:
        return not (protect_source and relative.as_posix() in ("input", "source"))
    return (relative.parts[0] in ("cover", "stem-work", "pianoglow") or relative.as_posix() in REBUILDABLE
            or (len(relative.parts) == 2 and relative.parts[0].startswith("r") and relative.name == YAMAHA_PREVIEW)
            or relative.name.endswith(".seek.m4a")
            or (relative.name.startswith("live-") and relative.suffix == ".mp3"))


def measure_cache(workspace, jobs, sources):
    visible, busy = cache_groups(jobs)
    seen, entries = set(), {}
    total = shared = removed = removed_cleanable = 0

    def unique_size(path, stat):
        key = (stat.st_dev, stat.st_ino) if stat.st_ino else path
        if key in seen:
            return 0
        seen.add(key)
        return stat.st_size

    # Count shared source files once, before any hard-linked task copy.
    for folder in sources:
        for path, stat in cache_files(workspace / ("long-" + folder)):
            shared += unique_size(path, stat)
    for job_id, job in sorted(jobs.items(), key=lambda item: item[1]["removed"]):
        folder = workspace / job_id
        size = temporary = cleanable = 0
        for path, stat in cache_files(folder):
            total += unique_size(path, stat)
            size += stat.st_size
            if rebuildable(path, folder, job, job_id in visible):
                temporary += stat.st_size
                if job["group"] not in busy:
                    cleanable += stat.st_size
        if job["removed"]:
            removed += size
            removed_cleanable += cleanable
        else:
            entries[job_id] = {"bytes": size, "temporary_bytes": temporary, "saved_bytes": size - temporary,
                               "cleanable_bytes": cleanable, "busy": job["group"] in busy}
    return {"total_bytes": total + shared, "shared_bytes": shared, "removed_bytes": removed,
            "removed_cleanable_bytes": removed_cleanable, "jobs": entries}


def cache_groups(jobs):
    visible = {job["group"] for job in jobs.values() if not job["removed"]}
    busy = {job["group"] for job in jobs.values() if job["busy"]}
    return visible, busy


def clean_cache(workspace, jobs, only=None):
    visible, busy = cache_groups(jobs)
    removed = skipped = 0
    for job_id, job in jobs.items():
        if only is not None and job_id != only:
            continue
        if job["group"] in busy:
            skipped += 1
            continue
        folder = workspace / job_id
        if folder.is_symlink() or folder.is_junction() or folder.resolve().parent != workspace:
            continue
        for path, _ in cache_files(folder):
            if rebuildable(path, folder, job, job_id in visible):
                try:
                    path.unlink()
                except OSError:
                    skipped += 1
                else:
                    removed += 1
    return removed, skipped
