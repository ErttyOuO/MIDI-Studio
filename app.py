"""YourMT3+ drag-and-drop transcription on localhost."""
import argparse
from datetime import datetime, timezone
from types import SimpleNamespace
from contextlib import ExitStack
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import webbrowser
from itertools import count
from io import BytesIO
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from queue import PriorityQueue

from flask import Flask, Response, abort, jsonify, request, send_file
from waitress import create_server

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from basic_pitch_workflow import MAX_REGION, REPAIR_ACTIONS
from piano_solo import (PIANO_ATTACK_REPAIR, PIANO_FAST_REPAIR, PIANO_REPAIR, PIANO_ROOM_CLEANUP,
                        PIANO_SOLO, PIANO_TOUCH_REPAIR)
from vocal_workflow import STEM_F0
from long_audio import LONG_UPLOAD_LIMIT, clip_name, source_duration, write_audio
from separation import RATE
import midi_library
import song_library
from gpu_queue import gpu_slot
from piano_preview import YAMAHA_PREVIEW, render_yamaha_preview, yamaha_available
from tsumugi_workflow import (ANIME_STEADY, COVER_WORKFLOWS, GROOVE_BETA, GROOVE_VOCAL_FRAMES,
                             TSUMUGI_V2, VELOCITY_FALLBACK, run_tsumugi)

ROOT = Path(__file__).resolve().parent
APP = Flask(__name__)
APP.config.update(MAX_CONTENT_LENGTH=300 * 1024 * 1024, TRUSTED_HOSTS=["127.0.0.1", "localhost"])
WORKSPACE = tempfile.TemporaryDirectory(prefix="midi-studio-", ignore_cleanup_errors=True)
LIBRARY = None
LOCAL_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
JOBS = {}
GLOW_TASKS = {}
GLOW_PREVIEWS = {}
LONG_SOURCES = {}
LOCK = threading.Lock()
YAMAHA_LOCK = threading.Lock()
PREVIEW_INDEX_LOCK = threading.Lock()
DICTATION_LOCK = threading.Lock()
TASKS = PriorityQueue()
PREP_TASKS = PriorityQueue()
TASK_ORDER = count()
ALLOWED = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".aif", ".aiff", ".wma", ".opus", ".webm"}
EXPORTS = {f"{mode}.{ext}" for mode in ("tracks", "piano", "lead") for ext in ("mp3", "mid", "txt")}
IMPORT_WORKFLOWS = (PIANO_SOLO, TSUMUGI_V2, GROOVE_BETA)
PREVIEW_SECONDS = 30


class AnalysisCancelled(Exception):
    pass


@APP.get("/")
def index():
    return send_file(ROOT / "web" / "index.html", max_age=0)


@APP.get("/favicon.ico")
def favicon():
    return send_file(ROOT / "web" / "favicon.png", mimetype="image/png", max_age=0)


@APP.get("/studio.js")
def browser_script():
    return send_file(ROOT / "web" / "studio.js", max_age=0)


@APP.get("/analysis-styles")
def analysis_styles():
    if request.args.get("details") == "1":
        return jsonify(styles=IMPORT_WORKFLOWS, preview_seconds=PREVIEW_SECONDS,
                       midi_import=True, job_controls=True, preview_selection=True, preview_batch=True,
                       session_cache=True, song_library=LIBRARY is not None, studio_version=song_library.VERSION,
                       indexed_audio=True, pianoglow_export=True, completed_actions=True, live_glow_mix=True, glow_master=True)
    return jsonify(IMPORT_WORKFLOWS)


@APP.post("/prompt-dictation")
def prompt_dictation():
    from dictation import InvalidRecording, MAX_RECORDING_BYTES, transcribe

    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    if request.mimetype not in {"audio/webm", "audio/ogg", "audio/mp4", "audio/wav"}:
        return jsonify(error="瀏覽器錄音格式不支援。"), 415
    request.max_content_length = MAX_RECORDING_BYTES
    recording = request.get_data(cache=False)
    if not recording:
        return jsonify(error="沒有收到錄音，請再試一次。"), 400
    if not DICTATION_LOCK.acquire(blocking=False):
        return jsonify(error="正在處理另一段錄音，請稍後再試。"), 409
    try:
        text = transcribe(recording)
        if not text:
            return jsonify(error="這段沒有聽清楚，請再說一次。"), 422
        return jsonify(text=text)
    except InvalidRecording as error:
        return jsonify(error=str(error)), 422
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        APP.logger.exception("Dictation failed")
        return jsonify(error="語音辨識尚未就緒。首次使用需要下載模型，請確認網路和安裝後再試。"), 503
    finally:
        DICTATION_LOCK.release()


@APP.get("/system-usage")
def machine_usage():
    from system_monitor import system_usage

    return jsonify(system_usage())


@APP.get("/analysis-storage")
def analysis_storage():
    from model_storage import installed_sizes

    return jsonify(installed_sizes(request.args.get("scope")))


def cache_snapshot():
    return {job_id: {"group": job.get("arranged_from", job_id), "removed": bool(job.get("removed")),
                     "busy": (job["state"] in ("queued", "running") or bool(job.get("edit_state"))
                              or bool(job.get("working") or job.get("rendering"))
                              or GLOW_TASKS.get(job_id, {}).get("state") == "working"
                              or GLOW_PREVIEWS.get(job_id, {}).get("state") == "working")}
            for job_id, job in JOBS.items()}


@APP.route("/session-cache", methods=["GET", "POST"])
def session_cache_status():
    from session_cache import clean_cache, measure_cache

    workspace = Path(WORKSPACE.name).resolve()
    result = {}
    with LOCK:
        jobs = cache_snapshot()
        sources = tuple(LONG_SOURCES)
        if request.method == "POST":
            if request.headers.get("X-MIDI-Studio") != "1":
                abort(403)
            only = request.args.get("job")
            if only is not None and only not in jobs:
                abort(404)
            removed, skipped = clean_cache(workspace, jobs, only)
            result.update(files_removed=removed, skipped=skipped)
    return jsonify(result | measure_cache(workspace, jobs, sources) |
                   {"location": str(workspace), "persistent": LIBRARY is not None})


def reuse_file(source, target):
    try:
        target.hardlink_to(source)
    except OSError:
        shutil.copyfile(source, target)


def update_progress(job, stage, percent=None, **details):
    now = time.time()
    if stage != job["stage"] or "stage_at" not in job:
        job.update(stage=stage, stage_at=now)
        for field in ("step_done", "step_total", "step_unit", "step_rate", "step_at"):
            job.pop(field, None)
    done = details.get("step_done")
    old = job.get("step_done", 0)
    if done is not None and done > old:
        interval = now - job.get("step_at", now)
        if interval >= .05 and "step_at" in job:
            rate = (done - old) / interval
            job["step_rate"] = .65 * job.get("step_rate", rate) + .35 * rate
        job["step_at"] = now
    if percent is not None:
        job["percent"] = max(job["percent"], round(percent, 1))
    job.update(details)


def commit_job(job_id, job, **changes):
    if LIBRARY is not None:
        song_library.save_job(LIBRARY, job_id, job | changes)
    # Publish a replacement binding only after the job write has succeeded.
    # The worker removes the new recording on failure, so the old pointer must survive.
    if changes.get("state") == "done" and job.get("binding_pending"):
        midi_library.save_binding(job["midi_key"], job["binding"])
        job.pop("binding_pending", None)
    job.update(changes)


def completed_metadata(job, revision):
    now = time.time()
    created = {"at": now, "version": song_library.VERSION}
    if revision == 0:
        return {"completed_at": now, "completed_version": song_library.VERSION,
                "export_info": {"0": created}}
    previous = str(revision - 1)
    exports = job.get("export_info", {})
    info = {previous: exports[previous]} if previous in exports else {}
    return {"export_info": info | {str(revision): created},
            "updated_at": now, "updated_version": song_library.VERSION}


def prepare_job(task):
    from rhythm import analyze_rhythm
    from transcription import prepare_audio_cache

    _, _, job_id, _ = task
    folder = Path(WORKSPACE.name) / job_id
    with LOCK:
        job = JOBS[job_id]
        if job["state"] == "cancelled":
            return
        root_id = job.get("arranged_from", job_id)
        source, origin, end = audio_source(root_id, JOBS[root_id])
        span = job.get("preview_range")
        job["working"] = True
        update_progress(job, "準備音訊 · " + ("裁切原音" if job.get("source_clip") or span else "解碼原音"))
    prepared = False
    try:
        if job.get("source_clip") or span:
            write_audio(source, folder / "input", origin + span[0] if span else origin,
                        origin + span[1] if span else end)
        elif root_id != job_id:
            reuse_file(source, folder / "input")
        with LOCK:
            if job["state"] == "cancelled":
                return
            update_progress(job, "準備音訊 · 產生波形與原音試聽")
        audio, media = prepare_audio_cache(folder)
        if job["workflow"] == PIANO_SOLO:
            with LOCK:
                if job["state"] == "cancelled":
                    return
                update_progress(job, "準備音訊 · 分析拍點")
            analyze_rhythm(folder, audio, "off", "mixture")
        with LOCK:
            if job["state"] == "cancelled":
                return
            update_progress(job, "原音就緒 · 等待辨識", 4, prepared=media, **media)
            TASKS.put(task)
            prepared = True
    except Exception as error:
        if not isinstance(error, ValueError):
            APP.logger.exception("Unable to prepare audio for %s", job_id)
        with LOCK:
            if job["state"] != "cancelled":
                job.update(state="error", stage="音訊準備失敗", error=str(error))
                if LIBRARY is not None:
                    try:
                        song_library.save_job(LIBRARY, job_id, job)
                    except OSError:
                        APP.logger.exception("Unable to save preparation failure for %s", job_id)
    finally:
        try:
            if not prepared:
                for name in ("prepared.f32", "original.mp3"):
                    (folder / name).unlink(missing_ok=True)
                if job.get("source_clip") or span or root_id != job_id:
                    (folder / "input").unlink(missing_ok=True)
        finally:
            with LOCK:
                job.pop("working", None)


def prepare_crop(job_id, job, plan):
    from midi_clip import crop_midi, crop_tracks
    from transcription import prepare_audio_cache, render_midi

    folder = Path(WORKSPACE.name) / job_id
    with LOCK:
        if job["state"] == "cancelled":
            job.pop("crop_plan", None)
            cleanup_crop_inputs(folder, plan)
            return
        update_progress(job, "裁切原音與既有 MIDI", 10, state="running", working=True, started_at=time.time())
    source = folder / "crop-source"
    start, end = plan["range"]
    try:
        write_audio(source, folder / "input", plan["audio_origin"] + start, plan["audio_origin"] + end)
        _, media = prepare_audio_cache(folder)
        duration = media["duration"]
        tracks = crop_tracks(plan["tracks"], start, start + duration)
        if not any(track["notes"] for track in tracks):
            raise ValueError("選取範圍內沒有可保留的 MIDI 音符。")
        with LOCK:
            if job.get("cancel_requested"):
                raise AnalysisCancelled
            update_progress(job, "產生裁切版的試聽音訊", 55)
        with tempfile.TemporaryDirectory(dir=folder) as pending:
            exports = Path(pending) / "r0"
            exports.mkdir()
            for name in plan["modes"]:
                midi = exports / f"{name}.mid"
                wave = exports / f"{name}.wav"
                crop_midi(folder / f"crop-{name}.mid", midi, start, start + duration)
                render_midi(midi, wave, duration)
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wave),
                                "-t", str(duration), "-c:a", "libmp3lame", "-q:a", "4",
                                str(wave.with_suffix(".mp3"))], check=True, capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW)
                wave.unlink()
            with LOCK:
                if job.get("cancel_requested"):
                    raise AnalysisCancelled
                exports.rename(folder / "r0")
                commit_job(job_id, job, state="done", stage="裁切完成", percent=100, revision=0,
                           tracks=tracks, **media, **completed_metadata(job, 0))
    except AnalysisCancelled:
        with LOCK:
            commit_job(job_id, job, state="cancelled", stage="已取消裁切")
    except Exception as error:
        if not isinstance(error, ValueError):
            APP.logger.exception("Unable to crop %s", job_id)
        with LOCK:
            commit_job(job_id, job, state="error", stage="裁切失敗",
                       error=str(error) if isinstance(error, ValueError) else "無法裁切原音或 MIDI。")
    finally:
        with LOCK:
            job.pop("working", None)
            job.pop("crop_plan", None)
            cleanup_crop_inputs(folder, plan, keep=job["state"] == "done", solo=job["workflow"] == PIANO_SOLO)


def cleanup_crop_inputs(folder, plan, *, keep=False, solo=False):
    filenames = ["crop-source", *(f"crop-{name}.mid" for name in plan["modes"])]
    if not keep or not solo:
        filenames.append("prepared.f32")
    if not keep:
        filenames.extend(("input", "original.mp3"))
    for name in filenames:
        (folder / name).unlink(missing_ok=True)


def preparation_worker():
    while True:
        task = PREP_TASKS.get()
        try:
            job_id = task[2]
            job = JOBS[job_id]
            if plan := job.get("crop_plan"):
                prepare_crop(job_id, job, plan)
            else:
                prepare_job(task)
        except Exception:
            APP.logger.exception("Audio preparation worker failed for %s", task[2])
        finally:
            PREP_TASKS.task_done()


def worker():
    while True:
        _, _, job_id, edit = TASKS.get()
        folder = Path(WORKSPACE.name) / job_id
        with LOCK:
            job = JOBS[job_id]
            if not edit and job["state"] == "cancelled":
                try:
                    (folder / "prepared.f32").unlink(missing_ok=True)
                    if job.get("source_clip") or job.get("preview_range") or job.get("arranged_from"):
                        (folder / "input").unlink(missing_ok=True)
                    if job.get("binding_pending"):
                        (midi_library.ROOT / job["midi_key"] / job["binding"]["file"]).unlink(missing_ok=True)
                except OSError:
                    APP.logger.exception("Unable to clean up cancelled job %s", job_id)
                finally:
                    TASKS.task_done()
                continue
            if edit:
                job.update(edit_state="running", edit_message="處理段落", edit_error=False)
                previous = job["tracks"]
                revision = job["revision"] + 1
            else:
                update_progress(job, "開始轉錄", state="running")
                revision = 0
            job["rendering"] = True

        edit_detail = {}

        def check_cancel():
            if not edit and job.get("cancel_requested"):
                raise AnalysisCancelled

        def report(stage, percent, **detail):
            with LOCK:
                check_cancel()
                if edit:
                    job.update(edit_message=stage)
                    edit_detail.update(detail)
                else:
                    if detail.get("state") == "done":
                        metadata = completed_metadata(job, detail["revision"])
                        commit_job(job_id, job, stage=stage, percent=percent, **detail, **metadata)
                        job.pop("live_notes", None)
                    else:
                        update_progress(job, stage, percent, **detail)

        offload_model = None
        reservation = ExitStack()
        try:
            check_cancel()
            if job["workflow"] != midi_library.WORKFLOW and (
                    not edit or edit["action"] in ("rerun", "voice", PIANO_REPAIR, PIANO_FAST_REPAIR, *REPAIR_ACTIONS)):
                reservation.enter_context(gpu_slot(lambda stage: report(stage, job["percent"]), check_cancel))
            if not edit:
                report("開始轉錄", job["percent"], started_at=time.time())
            from transcription import edit_tracks, export_tracks, offload_model
            from basic_pitch_workflow import arrange_v1, repair_region
            from piano_solo import (clean_piano, cleanup_piano_room, repair_piano, repair_piano_attacks,
                                    repair_piano_touch, run_piano)
            v1 = job.get("workflow") == "basic_pitch"
            solo = job.get("workflow") == PIANO_SOLO
            if edit:
                action = edit["action"]
                if v1 and action in ("rerun", "voice"):
                    action = "rebuild_both" if action == "rerun" else "boost_vocal_keep_rhythm"
                if solo and action in (PIANO_REPAIR, PIANO_FAST_REPAIR, "rerun"):
                    tracks = repair_piano(folder, previous, edit, job["duration"], report,
                                          sample_count=job.get("sample_count"))
                elif action == "review_remove":
                    from local_review import analyse, selected_tracks
                    candidates = analyse(folder, previous, edit.get("ranges"), job["duration"])
                    tracks = selected_tracks(previous, candidates, edit.get("indices"))
                elif action == PIANO_ROOM_CLEANUP:
                    tracks = cleanup_piano_room(folder, previous, edit, job["duration"], report,
                                                sample_count=job.get("sample_count"))
                elif action == PIANO_ATTACK_REPAIR:
                    tracks = repair_piano_attacks(folder, previous, edit, job["duration"], report)
                elif action == PIANO_TOUCH_REPAIR:
                    tracks = repair_piano_touch(folder, previous, edit, job["duration"], report)
                elif action in REPAIR_ACTIONS:
                    tracks = repair_region(folder, previous, {**edit, "action": action}, job["duration"], report,
                                           sample_count=job.get("sample_count"),
                                           separated_f0=job.get("vocal_pipeline") == STEM_F0)
                else:
                    editable = previous
                    if solo and not previous and action == "add":
                        editable = [{"program": 0, "name": "Piano", "drum": False, "notes": []}]
                    tracks = edit_tracks(folder, editable, job.get("undo"), edit, job["duration"], report)
                    if v1 and action != "undo":
                        tracks = arrange_v1(tracks)
                    if solo and action != "undo":
                        tracks = [{**track, "notes": clean_piano(track["notes"])}
                                  for track in tracks if track["program"] == 0]
                unchanged = {
                    PIANO_REPAIR: "這次重算與目前版本一致。",
                    PIANO_FAST_REPAIR: "沒有找到需要修正的快速樂句，保留目前版本。",
                    PIANO_ROOM_CLEANUP: "沒有找到可安全清除的殘響雜音，保留目前版本。",
                    PIANO_ATTACK_REPAIR: "沒有找到證據充足的多餘落鍵，保留目前版本。",
                    PIANO_TOUCH_REPAIR: "沒有找到證據充足的力度或八度修正，保留目前版本。",
                }
                if action in unchanged and tracks is previous:
                    with LOCK:
                        job.update(edit_state="", edit_error=False, edit_message=unchanged[action])
                    continue
                destination = folder / f"r{revision}"
                # A crash after rendering but before job.json was committed can leave the
                # next revision occupied. Preserve that export separately for recovery.
                if destination.is_dir():
                    destination.rename(folder / f"uncommitted-r{revision}-{uuid.uuid4().hex}")
                export_tracks(tracks, destination, job["duration"], job.get("bpm", 120),
                              arranged=v1, piano_solo=solo)
                edit_message = "段落已更新"
                if action == "review_remove":
                    edit_message = f"本機校對已移除 {len(edit['indices'])} 顆音，可復原"
                if action == PIANO_ROOM_CLEANUP:
                    scope = "本段" if "start" in edit else "全曲"
                    edit_message = f"{scope}殘響雜音已清除 · 移除 {edit_detail['piano_room_removed']} 顆疑似雜音"
                if action == PIANO_FAST_REPAIR:
                    edit_message = (f"快速樂句已更新 · 補回 {edit_detail['fast_added']} 顆，"
                                    f"縮短 {edit_detail['fast_trimmed']} 顆尾音")
                if action == PIANO_FAST_REPAIR and edit_detail.get("fast_verified"):
                    edit_message += f" · 依原音校正 {edit_detail['fast_verified']} 顆"
                if action == PIANO_ATTACK_REPAIR:
                    edit_message = f"落鍵比對已更新 · 移除 {edit_detail['piano_attacks_removed']} 顆疑似多彈的音"
                if action == PIANO_TOUCH_REPAIR:
                    edit_message = (f"輕彈與八度已校對 · 調整 {edit_detail['piano_touch_softened']} 顆力度，"
                                    f"移除 {edit_detail['piano_touch_removed']} 顆疑似泛音")
                if "piano_decay_joins" in edit_detail:
                    edit_message += f" · 本段延音校對，接回 {edit_detail['piano_decay_joins']} 次同鍵重擊"
                if edit_detail.get("piano_fragments"):
                    edit_message += f" · 清除 {edit_detail['piano_fragments']} 顆疑似碎音"
                with LOCK:
                    commit_job(job_id, job, tracks=tracks, undo=None if action == "undo" else previous,
                               revision=revision, edit_state="", edit_message=edit_message, edit_error=False,
                               **completed_metadata(job, revision))
                if revision >= 2:
                    shutil.rmtree(folder / f"r{revision - 2}", ignore_errors=True)
            else:
                if job["workflow"] == midi_library.WORKFLOW:
                    tracks = midi_library.render_import(folder, job["midi_key"], job.get("binding"), report)
                elif job["workflow"] in COVER_WORKFLOWS:
                    with LOCK:
                        if job.get("regenerated_from"):
                            ready = []
                        elif span := job.get("preview_range"):
                            root = JOBS[job.get("arranged_from", job_id)]
                            candidates = [job.get("arranged_from", job_id)]
                            candidates.extend(candidate for (_, start, stop), candidate in root.get("previews", {}).items()
                                              if (start, stop) == span)
                            ready = [candidate for candidate in candidates if JOBS[candidate]["state"] == "done"
                                     and JOBS[candidate].get("preview_range") == span]
                        else:
                            related = analysis_info(job_id, job)["analysis_variants"].values()
                            ready = [variant["id"] for variant in related if variant["state"] == "done"]
                    for previous_id in ready:
                        score = Path(WORKSPACE.name) / previous_id / "source.mid"
                        if score.is_file():
                            report("沿用同一段原音的辨識結果", 8)
                            reuse_file(score, folder / "source.mid")
                            fallback = score.with_name(VELOCITY_FALLBACK)
                            if fallback.is_file():
                                reuse_file(fallback, folder / fallback.name)
                            break
                    if job["workflow"] in (TSUMUGI_V2, ANIME_STEADY):
                        for previous_id in ready:
                            relative = Path("cover/source_ch0_0.mid")
                            score = Path(WORKSPACE.name) / previous_id / relative
                            if score.is_file():
                                (folder / relative).parent.mkdir(exist_ok=True)
                                reuse_file(score, folder / relative)
                                break
                    for previous_id in ready:
                        score = Path(WORKSPACE.name) / previous_id / "groove.mid"
                        if score.is_file():
                            reuse_file(score, folder / "groove.mid")
                            for name in ("groove-vocals.npy", GROOVE_VOCAL_FRAMES):
                                artifact = score.with_name(name)
                                if artifact.is_file():
                                    reuse_file(artifact, folder / name)
                            break
                    tracks = run_tsumugi(folder, report, groove=job["workflow"] == GROOVE_BETA,
                                         steady=job["workflow"] in (TSUMUGI_V2, ANIME_STEADY),
                                         accent_share=.15 if job["workflow"] == TSUMUGI_V2 else 0.,
                                         check_cancel=check_cancel, prepared=job["prepared"])
                elif solo:
                    tracks = run_piano(folder, report, prepared=job["prepared"])
                else:
                    raise ValueError("轉錄模式已停用。")
                completed = "試聽片段已完成" if job.get("preview_range") else "轉譜完成"
                report(completed if tracks else completed + "，沒有找到音符", 100,
                       state="done", tracks=tracks, revision=revision)
        except AnalysisCancelled:
            with LOCK:
                job.update(state="cancelled", stage="已取消分析")
        except Exception as error:
            if not isinstance(error, ValueError):
                traceback.print_exc()
            with LOCK:
                if edit:
                    job.update(edit_state="", edit_message=str(error), edit_error=True)
                else:
                    job.update(stage="轉譜失敗", state="error", error=str(error))
        finally:
            try:
                if offload_model is not None:
                    offload_model()
                # Retain one original upload per group so its styles can be compared later.
                keep_input = (job["state"] == "done" or job["state"] == "error" and job.get("prepared")) and not (
                    job.get("source_clip") or job.get("arranged_from") or job.get("preview_range"))
                if not edit and not keep_input:
                    (folder / "input").unlink(missing_ok=True)
                if not edit and (job["workflow"] != PIANO_SOLO or job["state"] != "done"):
                    (folder / "prepared.f32").unlink(missing_ok=True)
                if job.get("binding_pending") and job["state"] in ("error", "cancelled"):
                    (midi_library.ROOT / job["midi_key"] / job["binding"]["file"]).unlink(missing_ok=True)
            except Exception:
                APP.logger.exception("Unable to clean up job %s", job_id)
            finally:
                reservation.close()
                with LOCK:
                    job.pop("rendering", None)
                    if LIBRARY is not None and not edit and job["state"] in ("error", "cancelled"):
                        try:
                            song_library.save_job(LIBRARY, job_id, job)
                        except OSError:
                            APP.logger.exception("Unable to record job state for %s", job_id)
                TASKS.task_done()


@APP.get("/jobs")
def jobs():
    with LOCK:
        waiting = sorted((job["queue_order"], job_id) for job_id, job in JOBS.items()
                         if job["state"] == "queued" and "queue_order" in job
                         and (job.get("prepared") or job["workflow"] == midi_library.WORKFLOW))
        positions = {job_id: i + 1 for i, (_, job_id) in enumerate(waiting)}
        # The browser polls this list. Index fallback results once per snapshot.
        completed = {(job.get("arranged_from", key), job["workflow"]): key
                     for key, job in JOBS.items() if job["state"] == "done"
                     and not job.get("removed") and not job.get("preview_range")}
        return jsonify([
            {key: job[key] for key in ("filename", "workflow", "state", "stage", "percent", "revision", "preview_range",
                                       "edit_state", "edit_message", "edit_error", "cancel_requested") if key in job}
            | {"id": job_id, "original": bool(job.get("original")), "queue_position": positions.get(job_id),
               "result_kind": job.get("result_kind")}
            | {key: job[key] for key in ("submitted_at", "started_at", "stage_at", "step_done",
                                        "step_total", "step_unit", "step_rate", "step_at", "completed_at",
                                        "completed_version", "updated_at", "updated_version") if key in job}
            | analysis_info(job_id, job, completed)
            for job_id, job in JOBS.items() if not job.get("removed")
        ])


@APP.post("/jobs")
def upload():
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    workflows = list(dict.fromkeys(request.form.getlist("workflow") or [PIANO_SOLO]))
    if any(workflow not in IMPORT_WORKFLOWS for workflow in workflows):
        return jsonify(error="轉錄模式無效。"), 400
    audio = request.files.get("audio")
    if not audio or Path(audio.filename).suffix.lower() not in ALLOWED:
        return jsonify(error="請選擇支援的音訊檔。"), 400
    job_id = uuid.uuid4().hex
    folder = Path(WORKSPACE.name) / job_id
    start = request.form.get("preview_start")
    end = request.form.get("preview_end")
    if start is None and (end is not None or len(workflows) > 1):
        return jsonify(error="請提供試聽起點。"), 400
    preview = None
    siblings = {}
    try:
        folder.mkdir()
        path = folder / ("source" if start is not None else "input")
        audio.save(path)
        if start is not None:
            preview = preview_bounds(start, source_duration(path), end)
            siblings = make_job_folders(workflows[1:])
    except ValueError as error:
        shutil.rmtree(folder, ignore_errors=True)
        return jsonify(error=str(error)), 400
    except OSError:
        shutil.rmtree(folder, ignore_errors=True)
        return jsonify(error="無法儲存音訊，請檢查暫存空間。"), 500

    filename = Path(audio.filename).name
    with LOCK:
        enqueue_job(job_id, filename, workflows[0], preview_range=preview)
        for workflow, sibling in siblings.items():
            register_preview(job_id, workflow, preview, sibling)
    return jsonify(id=job_id, ids=[job_id, *siblings.values()]), 202


def make_job_folders(workflows):
    folders = {}
    try:
        for workflow in workflows:
            job_id = uuid.uuid4().hex
            (Path(WORKSPACE.name) / job_id).mkdir()
            folders[workflow] = job_id
    except OSError:
        for job_id in folders.values():
            (Path(WORKSPACE.name) / job_id).rmdir()
        raise
    return folders


def register_preview(root_id, workflow, preview, job_id):
    root = JOBS[root_id]
    enqueue_job(job_id, root["filename"], workflow, arranged_from=root_id,
                source_clip=root.get("source_clip"), preview_range=preview)
    root.setdefault("previews", {})[workflow, *preview] = job_id


def enqueue_job(job_id, filename, workflow, **details):
    midi = workflow == midi_library.WORKFLOW
    quick = details.get("preview_range") or details.get("crop_plan") or midi
    order = (1 if quick else 2, next(TASK_ORDER))
    job = {"state": "queued", "stage": "等待轉譜" if midi else "等待準備音訊", "percent": 0,
                    "filename": filename, "alignment": "off", "workflow": workflow,
                    "submitted_at": time.time(), "queue_order": order, **details}
    if LIBRARY is not None:
        song_library.save_job(LIBRARY, job_id, job)
    JOBS[job_id] = job
    (TASKS if midi else PREP_TASKS).put((*order, job_id, None))


def available_result(group, workflow, span, current, completed=None):
    """Prefer the indexed job, falling back within the same group, mode and time span."""
    candidate = JOBS.get(current)
    if not candidate:
        return None
    if (not candidate.get("removed") and not candidate.get("cancel_requested")
            and candidate["state"] in ("queued", "running", "done")):
        return current
    fallback = None if candidate.get("removed") else current
    if completed is not None:
        return completed.get((group, workflow), fallback)
    # Insertion order follows submission time, including after song_library.restore.
    for key, other in reversed(JOBS.items()):
        if (other["state"] == "done" and not other.get("removed")
                and other.get("arranged_from", key) == group and other["workflow"] == workflow
                and other.get("preview_range") == span):
            return key
    return fallback


def analysis_info(job_id, job, completed=None):
    group = job.get("arranged_from", job_id)
    root = JOBS[group]
    variants = {} if root.get("preview_range") or root["workflow"] == midi_library.WORKFLOW else {
        root["workflow"]: group}
    variants.update(root.get("variants", {}))
    states = {style: {"id": match, "state": JOBS[match]["state"]}
              for style, variant in variants.items()
              if (match := available_result(group, style, None, variant, completed))}
    return {"analysis_group": group, "analysis_variants": states,
            "arrangement_state": states.get(TSUMUGI_V2, {}).get("state")}


def audio_source(root_id, root):
    if clip := root.get("source_clip"):
        source_id, start, end = clip
        return source_folder(source_id) / "source", start, end
    if root["workflow"] == midi_library.WORKFLOW and (binding := root.get("binding")):
        return midi_library.ROOT / root["midi_key"] / binding["file"], 0., None
    folder = Path(WORKSPACE.name) / root_id
    return folder / ("source" if root.get("preview_range") else "input"), 0., None


def glow_source(job_id, job, folder):
    if (folder / "input").is_file():
        return folder / "input", 0., None
    root_id = job.get("arranged_from", job_id)
    candidate = audio_source(root_id, JOBS[root_id])
    if candidate[0].is_file():
        return candidate
    if (folder / "original.mp3").is_file():
        return folder / "original.mp3", 0., None
    return None


def make_glow_package(job_id, job, folder, task, source, *, preview=False):
    from pianoglow import build_package, prepare_preview

    def check_cancel():
        with LOCK:
            if job.get("removed"):
                raise AnalysisCancelled

    def report(stage, percent):
        with LOCK:
            task.update(stage=stage, percent=round(percent))

    try:
        if preview:
            result = prepare_preview(folder, task["revision"], task["tone"], source, report, check_cancel)
        else:
            result = build_package(folder, task["revision"], task["token"], task["settings"], source,
                                   job["filename"], report, check_cancel, tone=task["tone"], master_db=task["master_db"])
    except AnalysisCancelled:
        with LOCK:
            (GLOW_PREVIEWS if preview else GLOW_TASKS).pop(job_id, None)
        return
    except Exception as error:
        APP.logger.exception("Unable to build PianoGlow package for %s", job_id)
        message = str(error) if isinstance(error, ValueError) else (
            "製作 PianoGlow 音檔失敗。請確認 FFmpeg、分軌模型與可用磁碟空間後再試。")
        with LOCK:
            task.update(state="error", stage=message)
        return
    with LOCK:
        task.update(result)


def glow_eligible(job):
    return (job and not job.get("removed") and job["state"] == "done"
            and job.get("original") and not job.get("preview_range")
            and job["workflow"] != midi_library.WORKFLOW)


@APP.route("/jobs/<job_id>/pianoglow", methods=["GET", "POST"])
def pianoglow_job(job_id):
    from pianoglow import CYMBAL_DB, CYMBAL_HZ, DEFAULT_MASTER, DEFAULTS, MIX_FORMAT, mix_settings, mix_tone, ready_mix

    with LOCK:
        job = JOBS.get(job_id)
        if not glow_eligible(job):
            abort(404)
        folder = Path(WORKSPACE.name) / job_id
        revision = job["revision"]
        task = GLOW_TASKS.get(job_id)
        if task and task["revision"] != revision:
            task = None
        ready = ready_mix(folder / "pianoglow", revision)
        available = yamaha_available()
        default_tone = "yamaha" if available else "classic"
        defaults = DEFAULTS if job["workflow"] != PIANO_SOLO else {
            name: gain if name == "piano" else None for name, gain in DEFAULTS.items()}
        if request.method == "GET":
            current = task if task and task["state"] in ("working", "error") else ready
            return jsonify((current or {"state": "idle"})
                           | {"default_tone": default_tone, "default_settings": defaults, "yamaha_available": available,
                              "default_master_db": DEFAULT_MASTER, "mix_format_current": MIX_FORMAT,
                              "cymbal_hz": CYMBAL_HZ, "cymbal_db": CYMBAL_DB})
        if request.headers.get("X-MIDI-Studio") != "1":
            abort(403)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or type(data.get("revision")) is not int or data["revision"] != revision:
            return jsonify(error="歌曲版本已更新，請關閉混音後重新開啟。"), 409
        try:
            settings = mix_settings(data.get("settings"))
            tone = mix_tone(data.get("tone", default_tone))
            master = data.get("master_db", DEFAULT_MASTER)
            if type(master) is not int or not -24 <= master <= 0:
                raise ValueError("輸出總音量須為 −24 至 0 dB 的整數。")
        except ValueError as error:
            return jsonify(error=str(error)), 400
        if task and task["state"] == "working":
            if task["settings"] == settings and task["tone"] == tone and task["master_db"] == master:
                return jsonify(task), 202
            return jsonify(error="正在製作上一份混音，請稍候。"), 409
        if GLOW_PREVIEWS.get(job_id, {}).get("state") == "working":
            return jsonify(error="正在準備即時混音，完成後即可打包。"), 409
        if job.get("edit_state"):
            return jsonify(error="歌曲正在編修，請稍候。"), 409
        exports = folder / f"r{revision}"
        if not all((exports / f"piano.{ext}").is_file() for ext in ("mid", "mp3")):
            return jsonify(error="找不到這首歌的鋼琴 MIDI 或試聽音檔。"), 409
        if (ready and ready["settings"] == settings and ready.get("tone", "classic") == tone
                and (ready.get("mix_format") == MIX_FORMAT and ready.get("master_db") == master
                     or "master_db" not in data and "mix_format" not in ready)):
            GLOW_TASKS[job_id] = ready
            return jsonify(ready)
        task = {"state": "working", "revision": revision, "settings": settings, "tone": tone,
                "master_db": master, "token": uuid.uuid4().hex, "percent": 1, "stage": "準備 PianoGlow 混音"}
        GLOW_TASKS[job_id] = task
        source = glow_source(job_id, job, folder)
        threading.Thread(target=make_glow_package, args=(job_id, job, folder, task, source), daemon=True).start()
        return jsonify(task), 202


@APP.route("/jobs/<job_id>/pianoglow/preview", methods=["GET", "POST"])
def pianoglow_preview(job_id):
    from pianoglow import TONES, mix_tone, ready_preview

    with LOCK:
        job = JOBS.get(job_id)
        if not glow_eligible(job):
            abort(404)
        revision = job["revision"]
        folder = Path(WORKSPACE.name) / job_id
        data = request.get_json(silent=True) if request.method == "POST" else request.args.to_dict()
        tone = data.get("tone") if isinstance(data, dict) else None
        if not isinstance(tone, str) or tone not in TONES:
            return jsonify(error="請選擇鋼琴音色。"), 400
        if request.method == "POST":
            if request.headers.get("X-MIDI-Studio") != "1":
                abort(403)
            if type(data.get("revision")) is not int or data["revision"] != revision:
                return jsonify(error="MIDI 版本已更新，請重新試聽。"), 409
            try:
                mix_tone(tone)
            except ValueError as error:
                return jsonify(error=str(error)), 400
        if ready := ready_preview(folder / "pianoglow", revision, tone):
            return jsonify(ready)
        task = GLOW_PREVIEWS.get(job_id, {})
        same = task.get("tone") == tone and task.get("revision") == revision
        if request.method == "GET":
            return jsonify(task if same and task["state"] in ("working", "error") else {"state": "idle"})
        if task.get("state") == "working":
            if same:
                return jsonify(task), 202
            return jsonify(error="正在準備另一個鋼琴音色，請稍候。"), 409
        if job.get("edit_state") or GLOW_TASKS.get(job_id, {}).get("state") == "working":
            return jsonify(error="歌曲正在編修或匯出，完成後即可試聽混音。"), 409
        task = {"state": "working", "revision": revision, "tone": tone,
                "percent": 1, "stage": "準備即時分軌試聽"}
        GLOW_PREVIEWS[job_id] = task
        source = glow_source(job_id, job, folder)
        threading.Thread(target=make_glow_package, args=(job_id, job, folder, task, source),
                         kwargs={"preview": True}, daemon=True).start()
        return jsonify(task), 202


@APP.get("/jobs/<job_id>/pianoglow/preview/<tone>/<int:revision>/<int:index>")
def pianoglow_preview_audio(job_id, tone, revision, index):
    from pianoglow import TONES, preview_chunk

    with LOCK:
        job = JOBS.get(job_id)
        if not glow_eligible(job) or job["revision"] != revision or tone not in TONES:
            abort(404)
        cache = Path(WORKSPACE.name) / job_id / "pianoglow"
    try:
        data = preview_chunk(cache, revision, tone, index)
    except (OSError, RuntimeError):
        abort(404)
    if data is None:
        abort(404)
    return Response(data, mimetype="application/octet-stream")


@APP.get("/jobs/<job_id>/pianoglow/<token>.<ext>")
def pianoglow_download(job_id, token, ext):
    from pianoglow import ready_mix

    if ext not in ("wav", "zip") or not song_library.JOB_ID.fullmatch(token):
        abort(404)
    with LOCK:
        job = JOBS.get(job_id)
        if not glow_eligible(job):
            abort(404)
        cache = Path(WORKSPACE.name) / job_id / "pianoglow"
        result = ready_mix(cache, job["revision"])
        if not result or result["token"] != token:
            abort(404)
        name = Path(job["filename"]).stem
        return send_file(cache / f"{token}.{ext}", conditional=True, as_attachment=ext == "zip",
                         download_name=f"{name} - PianoGlow.{ext}",
                         mimetype="application/zip" if ext == "zip" else "audio/wav")


def cancel_analysis(job):
    if job["state"] == "queued":
        job.update(state="cancelled", stage="已取消分析")
    elif job["state"] == "running":
        job.update(cancel_requested=True, stage="取消分析中")


@APP.post("/jobs/<job_id>/cancel")
@APP.delete("/jobs/<job_id>")
def manage_job(job_id):
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        if request.method == "DELETE":
            # Session cache cleanup checks whether other versions still need this source.
            try:
                commit_job(job_id, job, removed=True)
            except OSError:
                return jsonify(error="無法更新歌曲清單，請檢查儲存資料夾。"), 500
        elif job["state"] not in ("queued", "running", "cancelled"):
            return jsonify(error="這首歌目前沒有進行中的分析。"), 409
        cancel_analysis(job)
        if LIBRARY is not None and job["state"] == "cancelled":
            try:
                song_library.save_job(LIBRARY, job_id, job)
            except OSError:
                APP.logger.exception("Unable to record cancellation for %s", job_id)
    return jsonify(ok=True)


@APP.post("/midi-jobs")
def upload_midi():
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    score = request.files.get("midi")
    if not score or Path(score.filename).suffix.lower() not in (".mid", ".midi"):
        return jsonify(error="請選擇 MIDI 檔。"), 400
    try:
        key = midi_library.store_score(score.stream.read(midi_library.MAX_MIDI_BYTES + 1))
        binding = midi_library.get_binding(key)
        with LOCK:
            for job_id, job in JOBS.items():
                if (job.get("midi_key") == key and job.get("binding") == binding and not job.get("removed")
                        and job["state"] in ("queued", "running", "done") and not job.get("cancel_requested")):
                    return jsonify(id=job_id), 202
            job_id = uuid.uuid4().hex
            (Path(WORKSPACE.name) / job_id).mkdir()
            enqueue_job(job_id, Path(score.filename).name, midi_library.WORKFLOW, midi_key=key, binding=binding)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except OSError:
        return jsonify(error="無法寫入本機 MIDI 資料庫，請檢查磁碟空間。"), 500
    return jsonify(id=job_id), 202


@APP.post("/jobs/<job_id>/bind-audio")
def bind_audio(job_id):
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    audio = request.files.get("audio")
    if not audio or Path(audio.filename).suffix.lower() not in ALLOWED:
        return jsonify(error="請選擇一首要綁定的原始音檔。"), 400
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        if job["workflow"] != midi_library.WORKFLOW or job["state"] != "done":
            return jsonify(error="請等匯入的 MIDI 完成試聽準備。"), 409
    key = job["midi_key"]
    binding = {"file": "audio-" + uuid.uuid4().hex, "name": Path(audio.filename).name}
    target = midi_library.ROOT / key / binding["file"]
    new_id = uuid.uuid4().hex
    try:
        audio.save(target)
        (Path(WORKSPACE.name) / new_id).mkdir()
    except OSError:
        target.unlink(missing_ok=True)
        return jsonify(error="無法儲存綁定的原音，請檢查磁碟空間。"), 500
    with LOCK:
        enqueue_job(new_id, job["filename"], midi_library.WORKFLOW, midi_key=key, binding=binding,
                    binding_pending=True)
    return jsonify(id=new_id), 202


def preview_bounds(value, duration, end_value=None):
    try:
        if isinstance(value, bool):
            raise ValueError
        start = round(float(value), 3)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError("試聽起點必須是有效的秒數。") from error
    if not 0 <= start <= duration - .01 + 1e-9:
        raise ValueError("試聽起點須在歌曲範圍內，並至少保留 0.01 秒。")
    if end_value is None:
        return start, min(start + PREVIEW_SECONDS, duration)
    try:
        if isinstance(end_value, bool):
            raise ValueError
        end = round(float(end_value), 3)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError("試聽終點必須是有效的秒數。") from error
    if not (round(start + .01, 3) <= end <= round(start + PREVIEW_SECONDS, 3)
            and end <= duration + .001 and min(end, duration) - start >= .01 - 1e-9):
        raise ValueError("試聽範圍須在原音內，長度介於 0.01 秒與 30 秒。")
    return start, min(end, duration)


def source_folder(source_id):
    return Path(WORKSPACE.name) / ("long-" + source_id)


@APP.post("/long-sources")
def upload_long():
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    request.max_content_length = LONG_UPLOAD_LIMIT
    audio = request.files.get("audio")
    if not audio or Path(audio.filename).suffix.lower() not in ALLOWED:
        return jsonify(error="請選擇支援的音訊檔。"), 400
    source_id = uuid.uuid4().hex
    folder = source_folder(source_id)
    try:
        folder.mkdir()
        audio.save(folder / "source")
        duration = source_duration(folder / "source")
        if LIBRARY is not None:
            song_library.write_record(folder / "source.json", {"duration": duration})
    except (ValueError, OSError) as error:
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(error, ValueError):
            return jsonify(error=str(error)), 400
        return jsonify(error="無法儲存長音檔，請檢查暫存空間。"), 500
    with LOCK:
        LONG_SOURCES[source_id] = {"duration": duration, "clips": {}, "preview_lock": threading.Lock()}
    return jsonify(id=source_id, duration=duration), 201


@APP.get("/long-sources/<source_id>/preview")
def long_preview(source_id):
    with LOCK:
        source = LONG_SOURCES.get(source_id)
    if not source:
        abort(404)
    folder = source_folder(source_id)
    path = folder / "preview.mp3"
    with source["preview_lock"]:
        if not path.is_file():
            pending = folder / "preview-part"
            try:
                write_audio(folder / "source", pending)
                pending.replace(path)
            except ValueError as error:
                pending.unlink(missing_ok=True)
                return jsonify(error=str(error)), 422
    return send_file(path, conditional=True, mimetype="audio/mpeg")


@APP.post("/long-sources/<source_id>/segments")
def enqueue_clip(source_id):
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    from transcription import MAX_SECONDS

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="段落資料無效。"), 400
    start, end = data.get("start"), data.get("end")
    workflow = data.get("workflow", PIANO_SOLO)
    if workflow not in IMPORT_WORKFLOWS:
        return jsonify(error="轉錄模式無效。"), 400
    try:
        segment_id = uuid.UUID(data.get("segment_id", "")).hex
    except (ValueError, AttributeError, TypeError):
        return jsonify(error="段落識別碼無效。"), 400
    try:
        name = clip_name(data.get("title"), data.get("credit", ""))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    with LOCK:
        source = LONG_SOURCES.get(source_id)
        if not source:
            abort(404)
        duration = source["duration"]
        # A browser's compressed-audio duration can differ slightly at the final endpoint.
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not 0 <= start < end <= duration + 0.25
                or not 0.01 - 1e-9 <= min(end, duration) - start <= MAX_SECONDS + 1e-9):
            return jsonify(error="請選擇音檔範圍內的段落，單段須為 0.01 秒至 30 分鐘。"), 400
        existing = source["clips"].get(segment_id)
        if existing and existing in JOBS and not JOBS[existing].get("removed"):
            return jsonify(id=existing, filename=JOBS[existing]["filename"]), 202
        try:
            preview = (preview_bounds(data["preview_start"], min(end, duration) - start)
                       if "preview_start" in data else None)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        job_id = uuid.uuid4().hex
        try:
            (Path(WORKSPACE.name) / job_id).mkdir()
        except OSError:
            return jsonify(error="無法建立段落，請檢查暫存空間。"), 500
        enqueue_job(job_id, name, workflow, source_clip=(source_id, start, min(end, duration)),
                    preview_range=preview, segment_id=segment_id)
        source["clips"][segment_id] = job_id
    return jsonify(id=job_id, filename=name), 202


@APP.get("/jobs/<job_id>")
def status(job_id):
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        previous = job.get("undo")
        previous_modes = ["tracks", "piano"] if previous else []
        if previous and any(track["program"] in (100, 101) for track in previous):
            previous_modes.append("lead")
        return jsonify({key: value for key, value in job.items()
                        if key not in ("undo", "source_clip", "variants", "previews", "binding", "binding_pending",
                                       "prepared", "working", "rendering", "queue_order", "export_info", "crop_plan")}
                       | analysis_info(job_id, job)
                       | {"can_undo": previous is not None, "previous_modes": previous_modes,
                          "yamaha_preview": job["workflow"] == PIANO_SOLO and yamaha_available(),
                          "is_segment": bool(job.get("source_clip")),
                          "crop_duration": job["sample_count"] / RATE if job.get("sample_count") else None,
                          "bound_audio_name": (job.get("binding") or {}).get("name"),
                          "fast_phrase_available": job.get("workflow") == PIANO_SOLO and
                          bool(job.get("repair_available")),
                          "attack_review_available": job.get("workflow") == PIANO_SOLO and
                          bool(job.get("repair_available") and job.get("original")),
                          "piano_touch_available": job.get("workflow") == PIANO_SOLO and
                          bool(job.get("repair_available") and job.get("original")),
                          "note_text_available": job["state"] == "done" and not job.get("preview_range")})


@APP.post("/jobs/<job_id>/crop")
def crop_job(job_id):
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="請選擇要保留的段落。"), 400
    start, end = data.get("start"), data.get("end")
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        if (job["state"] != "done" or job.get("preview_range") or job.get("edit_state")
                or job["workflow"] == midi_library.WORKFLOW or not job.get("tracks")
                or type(data.get("revision")) is not int or data["revision"] != job["revision"]):
            return jsonify(error="請選擇目前已完成的音訊轉譜版本。"), 409
        root_id = job.get("arranged_from", job_id)
        source, origin, stop = audio_source(root_id, JOBS[root_id])
        workspace = Path(WORKSPACE.name)
        if not source.is_file():
            source, origin, stop = workspace / job_id / "original.mp3", 0., None
        if not source.is_file():
            return jsonify(error="找不到可裁切的原音。"), 409
        try:
            limit = stop - origin if stop is not None else source_duration(source)
        except ValueError as error:
            return jsonify(error=str(error)), 409
        if job.get("sample_count"):
            limit = min(limit, job["sample_count"] / RATE)
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not 0 <= start < end <= limit + .002 or min(end, limit) - start < .01 - 1e-9):
            return jsonify(error="請選擇原音範圍內至少 0.01 秒的段落。"), 400
        revision = workspace / job_id / f"r{job['revision']}"
        if not (revision / "piano.mid").is_file():
            return jsonify(error="找不到目前版本的 MIDI。"), 409
        modes = [name for name in ("piano", "tracks", "lead") if (revision / f"{name}.mid").is_file()]
        plan = {"range": (start, min(end, limit)), "audio_origin": origin, "tracks": job["tracks"], "modes": modes}
        crop_id = uuid.uuid4().hex
        folder = workspace / crop_id
        filename = f"{Path(job['filename']).stem if not job.get('source_clip') else job['filename']} - 裁切.wav"
        try:
            folder.mkdir()
            reuse_file(source, folder / "crop-source")
            for name in modes:
                reuse_file(revision / f"{name}.mid", folder / f"crop-{name}.mid")
            settings = {key: job[key] for key in ("bpm", "rhythmSource", "piano_model", "repair_available") if key in job}
            enqueue_job(crop_id, filename, job["workflow"], result_kind="crop", crop_plan=plan, **settings)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            return jsonify(error="無法建立裁切結果，請檢查儲存空間。"), 500
    return jsonify(id=crop_id), 202


@APP.post("/jobs/<job_id>/regenerate")
def regenerate_job(job_id):
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        workflow = job["workflow"]
        if job["state"] != "done" or workflow not in (*IMPORT_WORKFLOWS, ANIME_STEADY):
            return jsonify(error="請選擇已完成的音訊轉譜。"), 409
        root_id = job.get("arranged_from", job_id)
        root = JOBS[root_id]
        source, _, _ = audio_source(root_id, root)
        if not source.is_file():
            return jsonify(error="找不到最初的來源音訊，請重新匯入。"), 409
        span = job.get("preview_range")
        variants = root.setdefault("previews" if span else "variants", {})
        key = (workflow, *span) if span else workflow
        pending_id = variants.get(key)
        pending = JOBS.get(pending_id, {})
        if (pending.get("regenerated_from") and pending["state"] in ("queued", "running")
                and not pending.get("cancel_requested") and not pending.get("removed")):
            return jsonify(id=pending_id), 202
        regenerated_id = uuid.uuid4().hex
        folder = Path(WORKSPACE.name) / regenerated_id
        try:
            folder.mkdir()
            enqueue_job(regenerated_id, job["filename"], workflow, arranged_from=root_id,
                        source_clip=root.get("source_clip"), preview_range=span, result_kind="regenerate",
                        regenerated_from=job_id)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            return jsonify(error="無法建立重新生成的任務，請檢查儲存空間。"), 500
        variants[key] = regenerated_id
    return jsonify(id=regenerated_id), 202


@APP.post("/jobs/<job_id>/arrange")
def arrange_job(job_id):
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    workflows = list(dict.fromkeys(request.args.getlist("workflow") or [TSUMUGI_V2]))
    if any(workflow not in IMPORT_WORKFLOWS for workflow in workflows):
        return jsonify(error="轉錄模式無效。"), 400
    start = request.args.get("preview_start")
    preview_end = request.args.get("preview_end")
    if start is None and (preview_end is not None or len(workflows) > 1):
        return jsonify(error="請提供試聽起點。"), 400
    workflow = workflows[0]
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        if job["state"] != "done" and not (job["state"] == "error" and (job.get("preview_range") or job.get("prepared"))):
            return jsonify(error="辨識完成後即可加入其他風格對照。"), 409
        info = analysis_info(job_id, job)
        variant = info["analysis_variants"].get(workflow)
        if (start is None and variant and variant["state"] in ("queued", "running", "done")
                and not JOBS[variant["id"]].get("cancel_requested")):
            return jsonify(id=variant["id"]), 202
        root_id = info["analysis_group"]
        root = JOBS[root_id]
        workspace = Path(WORKSPACE.name)
        clip = root.get("source_clip")
        source, origin, end = audio_source(root_id, root)
        if not source.is_file():
            return jsonify(error="找不到這首歌的原音，請重新匯入。"), 409
        preview = None
        if start is not None:
            try:
                duration = end - origin if end is not None else source_duration(source)
                preview = preview_bounds(start, duration, preview_end)
            except ValueError as error:
                return jsonify(error=str(error)), 400
            matches = {}
            for style in workflows:
                existing = root.get("previews", {}).get((style, *preview))
                if not existing and style == root["workflow"] and preview == root.get("preview_range"):
                    existing = root_id
                existing = available_result(root_id, style, preview, existing)
                if (existing and not JOBS[existing].get("removed") and not JOBS[existing].get("cancel_requested")
                        and JOBS[existing]["state"] in ("queued", "running", "done")):
                    matches[style] = existing
            try:
                new = make_job_folders(style for style in workflows if style not in matches)
            except OSError:
                return jsonify(error="無法建立試聽任務，請檢查暫存空間。"), 500
            for style, new_id in new.items():
                register_preview(root_id, style, preview, new_id)
            matches.update(new)
            ids = [matches[style] for style in workflows]
            return jsonify(id=ids[0], ids=ids) if len(ids) > 1 else jsonify(id=ids[0]), 202
        arranged_id = uuid.uuid4().hex
        try:
            (workspace / arranged_id).mkdir()
        except OSError:
            return jsonify(error="無法建立改編任務，請檢查暫存空間。"), 500
        enqueue_job(arranged_id, root["filename"], workflow, arranged_from=root_id, source_clip=clip,
                    preview_range=None)
        root.setdefault("variants", {})[workflow] = arranged_id
    return jsonify(id=arranged_id), 202


@APP.post("/jobs/<job_id>/review")
def review_piano(job_id):
    from local_review import analyse, preview, selected_tracks
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get("revision")) is not int:
        abort(400)
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        if (job.get("workflow") != PIANO_SOLO or job.get("preview_range")
                or job["state"] != "done" or job.get("edit_state") or job["revision"] != data["revision"]):
            return jsonify(error="請重新開啟已完成的純鋼琴版本。"), 409
        tracks, duration, bpm = job["tracks"], job["duration"], job.get("bpm", 120)
        folder = Path(WORKSPACE.name) / job_id
    try:
        candidates = analyse(folder, tracks, data.get("ranges"), duration)
        mode = data.get("mode")
        if mode is None:
            return jsonify(candidates=candidates)
        index = data.get("index")
        if (mode not in ("original", "before", "after") or type(index) is not int
                or not any(item["index"] == index for item in candidates)):
            abort(400)
        onset = tracks[0]["notes"][index][0]
        if mode == "after":
            tracks = selected_tracks(tracks, candidates, data.get("indices"))
        return Response(preview(folder, tracks, bpm, duration, onset, mode), mimetype="audio/wav")
    except (ValueError, OSError) as exc:
        return jsonify(error=str(exc)), 400


@APP.post("/jobs/<job_id>/edit")
def edit_job(job_id):
    if request.headers.get("X-MIDI-Studio") != "1":
        abort(403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.get("action") not in (
        "shift", "add", "delete", "rerun", "voice", "undo", "review_remove",
        PIANO_REPAIR, PIANO_FAST_REPAIR, PIANO_ROOM_CLEANUP, PIANO_ATTACK_REPAIR, PIANO_TOUCH_REPAIR, *REPAIR_ACTIONS
    ):
        return jsonify(error="編修操作無效。"), 400
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        if job.get("preview_range"):
            return jsonify(error="試聽片段可比較原音與 MIDI，完整轉錄後即可編修或匯出。"), 409
        if job.get("workflow") in (*COVER_WORKFLOWS, midi_library.WORKFLOW):
            return jsonify(error="這個改編模式支援試聽與匯出。"), 409
        if (job["state"] != "done" or job.get("edit_state")
                or type(data.get("revision")) is not int or data["revision"] != job["revision"]):
            return jsonify(error="歌曲正在處理，或已有更新。"), 409
        if (GLOW_TASKS.get(job_id, {}).get("state") == "working"
                or GLOW_PREVIEWS.get(job_id, {}).get("state") == "working"):
            return jsonify(error="正在製作 PianoGlow 混音，完成後即可編修。"), 409
        action = data["action"]
        if action == "review_remove" and job.get("workflow") != PIANO_SOLO:
            return jsonify(error="本機校對只支援純鋼琴。"), 400
        if action in (*REPAIR_ACTIONS, PIANO_REPAIR, PIANO_FAST_REPAIR, PIANO_ROOM_CLEANUP,
                      PIANO_ATTACK_REPAIR, PIANO_TOUCH_REPAIR):
            required = "basic_pitch" if action in REPAIR_ACTIONS else PIANO_SOLO
            if job.get("workflow") != required or not job.get("repair_available"):
                return jsonify(error="這首歌沒有可用的編修音訊快取。"), 409
            if action in (PIANO_ATTACK_REPAIR, PIANO_TOUCH_REPAIR) and not job.get("original"):
                return jsonify(error="這首歌沒有可供落鍵比對的原音。"), 409
            if action != PIANO_ROOM_CLEANUP or "start" in data or "end" in data:
                start, end = data.get("start"), data.get("end")
                limit = job["duration"] if action == PIANO_ROOM_CLEANUP else MAX_REGION
                if (type(start) not in (int, float) or type(end) not in (int, float)
                        or not 0 <= start < end <= job["duration"] + 0.00001
                        or not 0.00999 <= end - start <= limit + 0.00001):
                    error = ("請選擇歌曲內至少 0.01 秒的段落。" if action == PIANO_ROOM_CLEANUP
                             else "請選擇 0.01 至 90 秒的段落。")
                    return jsonify(error=error), 400
        job.update(edit_state="queued", edit_message="等待編修", edit_error=False)
        TASKS.put((0, next(TASK_ORDER), job_id, data))
    return jsonify(accepted=True, revision=data["revision"], edit_state="queued"), 202


def indexed_audio(source):
    # Raw VBR MP3 seeking can land seconds away on long recordings even when
    # both media elements report the requested currentTime. MP4 indexes every packet.
    indexed = source.with_suffix(".seek.m4a")
    with PREVIEW_INDEX_LOCK:
        if not indexed.exists() or indexed.stat().st_mtime_ns < source.stat().st_mtime_ns:
            with tempfile.TemporaryDirectory(dir=source.parent) as staging:
                output = Path(staging) / "indexed.m4a"
                subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(source),
                                "-map", "0:a:0", "-c:a", "copy", "-movflags", "+faststart", "-f", "mp4", str(output)],
                               check=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                output.replace(indexed)
        return send_file(indexed, mimetype="audio/mp4", conditional=True)


@APP.get("/jobs/<job_id>/<name>")
def output(job_id, name):
    indexed = name in {"original.m4a", "piano.m4a", "tracks.m4a", "lead.m4a"}
    if indexed:
        name = Path(name).with_suffix(".mp3").name
    extension = Path(name).suffix
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed"):
            abort(404)
        folder = Path(WORKSPACE.name) / job_id
        sample = job.get("preview_range")
        if sample and extension in (".mid", ".txt") and not (name == "piano.mid" and request.args.get("sample") == "1"):
            return jsonify(error="請先產生完整轉錄，才能下載正式 MIDI 與 TXT。"), 409
        if name == "original.mp3" and job.get("original"):
            path = folder / name
        elif name in EXPORTS and job["state"] == "done":
            revision = request.args.get("v", default=job["revision"], type=int)
            if revision < 0 or revision > job["revision"]:
                abort(404)
            path = folder / f"r{revision}" / name
            if extension == ".txt":
                path = path.with_suffix(".mid")
            if job["workflow"] == midi_library.WORKFLOW and name in ("piano.mid", "piano.txt"):
                path = midi_library.ROOT / job["midi_key"] / "original.mid"
        else:
            abort(404)
        filename = job["filename"] if job.get("source_clip") else Path(job["filename"]).stem
        if job.get("workflow") == GROOVE_BETA:
            filename += " - Groove"
        elif job.get("workflow") == ANIME_STEADY:
            filename += " - 動畫歌穩定伴奏"
        elif job.get("arranged_from"):
            filename += " - 動畫歌鋼琴改編" if job["workflow"] == TSUMUGI_V2 else " - 純鋼琴"
        if sample:
            filename = f"{filename} - 試聽 {sample[0]:.3f}-{sample[1]:.3f}s"
        segment = bool(job.get("source_clip") or sample)
    if not path.is_file():
        abort(404)
    if indexed:
        return indexed_audio(path)
    if job.get("workflow") == midi_library.WORKFLOW and name == "piano.mid":
        return send_file(path, as_attachment=True, download_name=job["filename"], mimetype="audio/midi")
    if extension == ".txt":
        import mido
        from midi_text import midi_text

        try:
            info = job.get("export_info", {}).get(str(revision), {})
            timestamp = (datetime.fromtimestamp(info["at"], timezone.utc).astimezone().isoformat(
                timespec="seconds") if "at" in info else None)
            data = midi_text(mido.MidiFile(path), metadata={"completed_at": timestamp,
                                                           "studio_version": info.get("version"),
                                                           "revision": revision})
        except FileNotFoundError:
            abort(404)
        except (EOFError, OSError, ValueError):
            return jsonify(error="無法從這個 MIDI 版本產生音符報告。"), 422
        export_name = f"{filename}{extension}" if segment else f"{filename}-{path.stem}{extension}"
        return send_file(BytesIO(data.encode("utf-8")), as_attachment=True,
                         download_name=export_name, mimetype="text/plain")
    export_name = f"{filename}{extension}" if segment and extension == ".mid" else f"{filename}-{path.stem}{extension}"
    return send_file(path, conditional=True, as_attachment=extension == ".mid", download_name=export_name,
                     mimetype="audio/mpeg" if extension == ".mp3" else "audio/midi")


@APP.get("/jobs/<job_id>/piano-yamaha.m4a")
@APP.get("/jobs/<job_id>/piano-yamaha.mp3")
def yamaha_audio(job_id):
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed") or job["workflow"] != PIANO_SOLO or job["state"] != "done":
            abort(404)
        revision = request.args.get("v", default=job["revision"], type=int)
        if not 0 <= revision <= job["revision"]:
            abort(404)
        folder = Path(WORKSPACE.name) / job_id / f"r{revision}"
        duration = job["duration"]
    path = folder / YAMAHA_PREVIEW
    if not path.is_file():
        with YAMAHA_LOCK:
            if not (folder / "piano.mid").is_file() or not (folder / "piano.mp3").is_file():
                abort(404)
            if not path.is_file():
                if not yamaha_available():
                    abort(503)
                try:
                    render_yamaha_preview(folder, duration)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    logging.getLogger(__name__).warning("Unable to render Yamaha preview", exc_info=True)
                    abort(503)
    if request.path.endswith(".m4a"):
        return indexed_audio(path)
    return send_file(path, mimetype="audio/mpeg", conditional=True)


@APP.get("/jobs/<job_id>/live/<int:index>")
def live_audio(job_id, index):
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("removed") or index >= len(job.get("live_chunks", ())):
            abort(404)
        path = Path(WORKSPACE.name) / job_id / f"live-{index}.mp3"
    return send_file(path, mimetype="audio/mpeg", conditional=True)


def existing_studio(root, requested_port):
    # Verify the responding service owns this library. The default port also
    # covers instances started before the startup record was introduced.
    for _ in range(4):
        port = song_library.read_record(root / "server.json").get("port")
        for candidate in dict.fromkeys((port, requested_port, DEFAULT_PORT)):
            if type(candidate) is not int or not 1 <= candidate <= 65535:
                continue
            connection = HTTPConnection(LOCAL_HOST, candidate, timeout=.75)
            try:
                connection.request("GET", "/session-cache")
                response = connection.getresponse()
                if response.status != 200:
                    continue
                record = json.loads(response.read())
                if (isinstance(record, dict) and record.get("persistent") is True
                        and isinstance(record.get("location"), str)
                        and Path(record["location"]).resolve() == root.resolve()):
                    return f"http://{LOCAL_HOST}:{candidate}/"
            except (OSError, HTTPException, ValueError):
                continue
            finally:
                connection.close()
        time.sleep(.25)
    return None


def open_studio(url, no_browser, *, existing=False):
    message = "MIDI Studio 已在執行，工作區網址" if existing else "MIDI Studio 工作區網址"
    print(f"{message}  {url}", flush=True)
    if not no_browser:
        webbrowser.open(url)


def run_server(args):
    for _ in range(args.prepare_workers):
        threading.Thread(target=preparation_worker, daemon=True).start()
    threading.Thread(target=worker, daemon=True).start()
    server = create_server(APP, host=LOCAL_HOST, port=args.port, max_request_body_size=LONG_UPLOAD_LIMIT)
    port = int(server.effective_port)
    song_library.write_record(LIBRARY / "server.json", {"port": port})
    if getattr(args, "desktop", False):
        stopping = threading.Event()
        def desktop_commands():
            for line in sys.stdin:
                if line.strip() == "exit":
                    with LOCK:
                        if any(item["busy"] for item in cache_snapshot().values()):
                            print("BUSY", flush=True)
                            continue
                    stopping.set()
                    server.pull_trigger()
                    return
        threading.Thread(target=desktop_commands, daemon=True).start()
    open_studio(f"http://{LOCAL_HOST}:{port}/", args.no_browser)
    try:
        if getattr(args, "desktop", False):
            while not stopping.is_set():
                server.asyncore.loop(timeout=1, map=server._map, count=1)
            server.task_dispatcher.shutdown()
            server.close()
        else:
            server.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--prepare-workers", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("WANDB_MODE", "disabled")
    sys.dont_write_bytecode = True
    os.chdir(ROOT / "engine")

    with ExitStack() as startup:
        try:
            startup.enter_context(song_library.open_library(song_library.ROOT))
            WORKSPACE.cleanup()
            LIBRARY = song_library.ROOT.resolve()
            WORKSPACE = SimpleNamespace(name=str(LIBRARY))
            JOBS, LONG_SOURCES = song_library.restore(LIBRARY)
            for source in LONG_SOURCES.values():
                source["preview_lock"] = threading.Lock()
            run_server(args)
        except song_library.LibraryInUse as error:
            if url := existing_studio(song_library.ROOT, args.port):
                open_studio(url, args.no_browser, existing=True)
            else:
                sys.exit(f"{error} 請回到原先的視窗查看工作區網址。")
        except (ValueError, OSError) as error:
            sys.exit(str(error))
