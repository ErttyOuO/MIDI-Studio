"""Store transcription jobs and rebuild their group relationships after restart."""
from contextlib import contextmanager
import json
import logging
import math
import os
from pathlib import Path
import re
import uuid

VERSION = "v0.2.37"
ROOT = Path(os.environ.get("MIDI_STUDIO_SONG_LIBRARY") or
            Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MIDI-Studio" / "song-library")
JOB_ID = re.compile(r"[a-f0-9]{32}")
TRANSIENT = {"variants", "previews", "live_chunks", "live_notes", "working", "rendering",
             "queue_order", "binding_pending", "cancel_requested", "prepared", "crop_plan"}


class LibraryInUse(ValueError):
    pass


@contextmanager
def open_library(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise LibraryInUse("歌曲庫已在另一個 MIDI Studio 服務開啟。") from error
        yield


def write_record(path, record):
    temporary = path.with_name(f".record-{uuid.uuid4().hex}.partial")
    try:
        temporary.write_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save_job(root, job_id, job):
    write_record(root / job_id / "job.json",
                 {key: value for key, value in job.items() if key not in TRANSIENT})


def read_record(path):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        return record if isinstance(record, dict) else {}
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        logging.getLogger(__name__).exception("Unable to read song library record %s", path)
        return {}


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _valid_tracks(tracks):
    return isinstance(tracks, list) and all(
        isinstance(track, dict) and type(track.get("program")) is int
        and isinstance(track.get("notes"), list)
        and all(isinstance(note, list) and len(note) >= 3 and all(map(_number, note[:3]))
                for note in track["notes"])
        for track in tracks
    )


def _restore_metadata(job):
    # A single truncated or older record should not disable the entire library.
    if not _number(job.get("submitted_at")):
        job["submitted_at"] = 0
    for key in ("arranged_from", "segment_id"):
        if not isinstance(job.get(key), str):
            job.pop(key, None)
    for key in ("preview_range", "source_clip"):
        span = job.get(key)
        if span is None:
            continue
        if (not isinstance(span, list) or len(span) != (3 if key == "source_clip" else 2)
                or (key == "source_clip" and not isinstance(span[0], str))
                or not all(map(_number, span[-2:])) or not 0 <= span[-2] < span[-1]):
            job.pop(key, None)
            job.update(state="error", stage="歌曲資料不完整", error="無法還原歌曲的時間範圍。")
        else:
            job[key] = tuple(span)
    if not isinstance(job["workflow"], str) or not job["workflow"]:
        job.pop("arranged_from", None)
        job.update(workflow="unknown", state="error", stage="歌曲資料不完整", error="找不到有效的分析方式。")
    binding = job.get("binding")
    if binding is not None and (not isinstance(binding, dict) or not isinstance(binding.get("name"), str)
                                or not isinstance(binding.get("file"), str) or not binding["file"]):
        job.pop("binding", None)
    undo = job.get("undo")
    if undo is not None and not _valid_tracks(undo):
        job.pop("undo", None)
    if "tracks" in job and not _valid_tracks(job["tracks"]):
        job.update(tracks=[], state="error", stage="歌曲資料不完整", error="無法還原音軌資料。")
    if job["state"] == "done":
        if type(job.get("revision")) is not int or not 0 <= job["revision"] < 2**53:
            job.update(state="error", stage="歌曲資料不完整", error="找不到有效的編修版本。")
        job.setdefault("tracks", [])


def restore(root):
    jobs, sources = {}, {}
    for folder in root.iterdir():
        if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        if folder.name.startswith("long-") and JOB_ID.fullmatch(folder.name[5:]):
            record = read_record(folder / "source.json")
            if _number(record.get("duration")) and record["duration"] > 0 and (folder / "source").is_file():
                sources[folder.name[5:]] = {"duration": record["duration"], "clips": {}}
            continue
        if not JOB_ID.fullmatch(folder.name):
            continue
        job = read_record(folder / "job.json")
        if not {"filename", "workflow", "state", "percent"} <= job.keys():
            continue
        _restore_metadata(job)
        if job["state"] in ("queued", "running"):
            job.update(state="error", stage="上次轉錄中斷", error="服務上次關閉前尚未完成這筆轉錄。")
        elif job["state"] == "done" and not job.get("removed") and job.get("tracks"):
            revision = folder / f"r{job['revision']}"
            if not (revision / "piano.mp3").is_file():
                job.update(state="error", stage="找不到試聽檔", error="歌曲庫裡的試聽檔已移動或刪除。")
        if job.get("state") == "error" and (folder / "original.mp3").is_file():
            job["prepared"] = True
        if job.get("edit_state"):
            job.update(edit_state="", edit_message="", edit_error=False)
        jobs[folder.name] = job

    jobs = dict(sorted(jobs.items(), key=lambda item: item[1].get("submitted_at", 0)))
    for job_id, job in jobs.items():
        parent = job.get("arranged_from", job_id)
        if parent != job_id:
            if parent not in jobs:
                job.pop("arranged_from")
            elif job.get("preview_range"):
                jobs[parent].setdefault("previews", {})[job["workflow"], *job["preview_range"]] = job_id
            else:
                jobs[parent].setdefault("variants", {})[job["workflow"]] = job_id
        if not job.get("removed") and job.get("source_clip") and job.get("segment_id"):
            source = sources.get(job["source_clip"][0])
            if source is not None:
                source["clips"][job["segment_id"]] = job_id
    return jobs, sources
