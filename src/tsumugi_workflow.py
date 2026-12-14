"""Run the separately installed Tsumugi transcriber and V2 cover generator."""
import json
import logging
import math
import os
import shutil
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
import wave

import mido
import numpy as np
from long_audio import FORMATS
from melody_sustain import extend_cover_melody
from separation import RATE
from song_library import read_record, write_record


TSUMUGI_V2 = "tsumugi_v2"
GROOVE_BETA = "groove_beta"
ANIME_STEADY = "anime_steady"
COVER_WORKFLOWS = (TSUMUGI_V2, GROOVE_BETA, ANIME_STEADY)
CHECKPOINT = "anime-song/tsumugi-piano-cover-v2"
VELOCITY_FALLBACK = "source-velocity-fallback.json"
VELOCITY_MIN_SECONDS, VELOCITY_MAX_SECONDS = 60, 240
GROOVE_VOCAL_FRAMES = "groove-vocal-frames.npy"
COVER_PROGRESS_ENTRY = """
from functools import wraps
from inspect import signature
from piano_cover import generate

def trace(name, stage):
    original = getattr(generate, name)

    @wraps(original)
    def traced(*args, **kwargs):
        print("@@" + stage, flush=True)
        if name == "generate_covers" and "progress" in signature(original).parameters:
            kwargs["progress"] = lambda done, total: print(f"@@cover_patch {done} {total}", flush=True)
        return original(*args, **kwargs)

    setattr(generate, name, traced)

trace("load_cover", "cover_model")
trace("analyze_audio", "cover_audio")
trace("generate_covers", "cover_generate")
generate.main()
"""


def runtime_home():
    return Path(os.environ.get("MIDI_STUDIO_TSUMUGI_HOME") or
                Path(os.environ["LOCALAPPDATA"]) / "MIDI-Studio" / "tsumugi-v2")


def run_command(args, folder, log, phase, env=None, *, check_cancel=None, on_line=None, check_timeout=None):
    with log.open("ab") as output:
        try:
            command = [str(arg) for arg in args]
            options = dict(cwd=folder, env=env, stdout=output, stderr=subprocess.STDOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if check_cancel is None and on_line is None and check_timeout is None:
                subprocess.run(command, check=True, **options)
            else:
                if check_cancel:
                    check_cancel()
                log_start = log.stat().st_size
                with log.open("rb") as reader, subprocess.Popen(command, **options) as process:
                    reader.seek(log_start)
                    pending = b""
                    timeout_pending = False

                    def read_progress():
                        nonlocal pending
                        if on_line:
                            *lines, pending = (pending + reader.read()).split(b"\n")
                            for line in lines:
                                on_line(line.decode("utf-8", errors="replace").strip())

                    try:
                        while True:
                            try:
                                status = process.wait(timeout=.25)
                                break
                            except subprocess.TimeoutExpired:
                                if check_cancel:
                                    check_cancel()
                                read_progress()
                                if check_timeout:
                                    try:
                                        check_timeout()
                                    except VelocityTimeout:
                                        if timeout_pending:
                                            raise
                                        # Give a completion message in transit one poll to arrive.
                                        timeout_pending = True
                                    else:
                                        timeout_pending = False
                        read_progress()
                    finally:
                        if process.poll() is None:
                            if os.name == "nt":
                                try:
                                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                                   capture_output=True, timeout=10, check=False,
                                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                                except (OSError, subprocess.SubprocessError):
                                    pass
                            if process.poll() is None:
                                process.kill()
                            process.wait()
                    if status:
                        raise subprocess.CalledProcessError(status, command)
        except (OSError, subprocess.CalledProcessError) as error:
            with log.open("rb") as details:
                details.seek(max(0, log.stat().st_size - 4096))
                tail = details.read().decode("utf-8", errors="replace").splitlines()
            detail = next((line.strip() for line in reversed(tail) if line.strip()), str(error))
            raise ValueError(f"{phase}失敗。{detail}") from error


class VelocityTimeout(Exception):
    pass


class TsumugiProgress:
    STEMS = {"bass": "低音", "drums": "鼓組", "guitar": "吉他", "other": "其他樂器",
             "piano": "鋼琴", "vocals": "人聲"}

    def __init__(self, report, *, velocity_seconds=None):
        self.report = report
        self.finished = set()
        self.durations = {}
        self.velocity_seconds = velocity_seconds
        self.velocity_deadline = None

    def check_timeout(self):
        if self.velocity_deadline is not None and time.monotonic() >= self.velocity_deadline:
            raise VelocityTimeout()

    def __call__(self, line):
        if line.startswith("@@"):
            event, _, payload = line.partition(" ")
            try:
                data = json.loads(payload)
                if event == "@@progress" and data.get("stage") == "separate":
                    self.separation(float(data["done"]), float(data["total"]))
                elif event in ("@@stem", "@@notes", "@@stem_done"):
                    self.stem(event, data)
            except (KeyError, TypeError, ValueError):
                return
        else:
            if line.startswith(("Updated merged MIDI with predicted velocities",
                                "Warning: Velocity prediction skipped due to error",
                                "Predicting beats and meters", "Predicting beat, chord, key")):
                self.velocity_deadline = None
            for text, stage, percent in (
                ("Loading Separation model", "載入分軌模型", 12),
                ("Predicting vocal melody", "校對人聲主旋律", 45),
                ("Refining stem instrument labels", "校對樂器音軌", 48),
                ("Predicting note velocities", "估算音符力度", 50),
                ("Predicting beats and meters", "偵測節拍與拍號", 52),
                ("Predicting beat, chord, key", "分析拍點、和弦與調性", 53),
            ):
                if line.startswith(text):
                    if percent == 50 and self.velocity_seconds is not None:
                        if self.velocity_deadline is None:
                            self.velocity_deadline = time.monotonic() + self.velocity_seconds
                        self.report("Tsumugi V2 · " + stage, percent,
                                    velocity_limit=self.velocity_seconds)
                    else:
                        self.report("Tsumugi V2 · " + stage, percent)
                    break

    def separation(self, done, total):
        if math.isfinite(done) and math.isfinite(total) and 0 <= done <= total and total > 0:
            self.report("Tsumugi V2 · 分離原曲音軌", 12 + 16 * done / total,
                        step_done=done, step_total=total, step_unit="批")

    def stem(self, event, data):
        name = data["stem"]
        if name not in self.STEMS or name in self.finished:
            return
        base = 28 + 17 * len(self.finished) / len(self.STEMS)
        stage = "Tsumugi V2 · 辨識" + self.STEMS[name]
        if event == "@@stem":
            duration = float(data["duration"])
            if math.isfinite(duration) and duration > 0:
                self.durations[name] = duration
            self.report(stage, base)
        elif event == "@@notes":
            done, total = float(data["pos"]), self.durations.get(name, 0)
            if math.isfinite(done) and 0 <= done <= total and total > 0:
                self.report(stage, base + 17 * done / total / len(self.STEMS),
                            step_done=done, step_total=total, step_unit="秒音訊")
        else:
            self.finished.add(name)
            self.report(stage + "完成", base + 17 / len(self.STEMS))


def report_cover_progress(line, report):
    stages = {"@@cover_model": ("載入鋼琴改編模型", 55),
              "@@cover_audio": ("分析改編用節拍與旋律", 57),
              "@@cover_generate": ("生成鋼琴樂句", 60)}
    if line in stages:
        stage, percent = stages[line]
        report("Tsumugi V2 · " + stage, percent)
    elif line.startswith("@@cover_patch "):
        try:
            _, done, total = line.split()
            done, total = int(done), int(total)
        except ValueError:
            return
        if 0 <= done <= total and total > 0:
            report("Tsumugi V2 · 生成鋼琴樂句", 60 + 6 * done / total,
                   step_done=done, step_total=total, step_unit="區塊")


def read_cover_notes(path):
    midi = mido.MidiFile(path)
    notes, active = [], {}
    elapsed, tempo = 0., 500000
    for message in mido.merge_tracks(midi.tracks):
        elapsed += mido.tick2second(message.time, midi.ticks_per_beat, tempo)
        if message.type == "set_tempo":
            tempo = message.tempo
        elif message.type in ("note_on", "note_off") and message.channel != 9:
            key = message.channel, message.note
            previous = active.pop(key, None)
            if previous is not None and elapsed > previous[0]:
                notes.append([previous[0], elapsed, message.note, previous[1]])
            if message.type == "note_on" and message.velocity:
                active[key] = elapsed, message.velocity
    return sorted(notes)


def existing_beat_tempo(path):
    beats = read_record(path).get("beats")
    if not isinstance(beats, list) or not all(
        isinstance(beat, (int, float)) and math.isfinite(beat) for beat in beats
    ):
        return None
    intervals = np.diff(beats)
    measured = intervals[(intervals >= 60 / 220) & (intervals <= 60 / 45)]
    return round(60 / float(np.median(measured)), 3) if len(measured) >= 3 else None


def transcribe_source(python, worker, transcriber, cover, folder, source_audio, source_midi, ffmpeg_bin,
                      log, env, report, duration, check_cancel):
    work = folder / "stem-work"
    fallback = folder / VELOCITY_FALLBACK
    fallback.unlink(missing_ok=True)
    # Short excerpts get up to a minute, and full tracks have a four-minute ceiling.
    seconds = round(max(VELOCITY_MIN_SECONDS, min(VELOCITY_MAX_SECONDS, 30 + .75 * duration)))
    progress = TsumugiProgress(report, velocity_seconds=seconds)
    try:
        run_command([python, worker, "--tsumugi-dir", transcriber, "--audio", source_audio,
                     "--out", source_midi, "--work", work, "--window-batch-size", "1",
                     "--ffmpeg-dir", ffmpeg_bin], cover, log, "Tsumugi 分軌與辨識", env,
                    check_cancel=check_cancel, on_line=progress, check_timeout=progress.check_timeout)
    except VelocityTimeout:
        if check_cancel:
            check_cancel()
        checkpoint = work / source_audio.stem / "merged" / source_midi.name
        try:
            if not read_cover_notes(checkpoint):
                raise ValueError("沒有已完成的有音高音符")
        except (OSError, ValueError, EOFError) as error:
            raise ValueError(f"估算音符力度超過 {seconds} 秒，且無法讀取已辨識的音符。") from error
        temporary = source_midi.with_suffix(".partial")
        try:
            shutil.copyfile(checkpoint, temporary)
            beat_tempo = existing_beat_tempo(checkpoint.with_name(f"{source_audio.stem}_sheetsage2.beats.json"))
            write_record(fallback, {"seconds": seconds, "bpm": beat_tempo})
            temporary.replace(source_midi)
        finally:
            temporary.unlink(missing_ok=True)
        with log.open("a", encoding="utf-8") as output:
            print(f"MIDI Studio: velocity timeout ({seconds}s), restored the pre-velocity MIDI.", file=output)


def run_tsumugi(folder, report, *, groove=False, steady=False, accent_share=0., check_cancel=None, prepared=None):
    from transcription import prepare_audio

    runtime = runtime_home()
    transcriber = runtime / "transcriber"
    cover = runtime / "cover"
    python = transcriber / ".venv" / "Scripts" / "python.exe"
    worker = cover / "cover_studio" / "tsumugi_worker.py"
    ffmpeg_bin = runtime / "ffmpeg-shared" / "bin"
    if not (python.is_file() and worker.is_file() and (runtime / "ready").is_file()):
        raise ValueError("Tsumugi V2 環境尚未就緒。請在 MIDI Studio 資料夾執行 setup-tsumugi.ps1。")

    media = {}

    def ready_original(stage, percent, **detail):
        media.update(detail)
        report(stage, percent)

    audio, duration = prepare_audio(folder, ready_original, prepared=prepared)
    log = folder / "tsumugi.log"
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "HF_HUB_OFFLINE": "0",
           "PYTHONDONTWRITEBYTECODE": "1"}
    if ffmpeg_bin.is_dir():
        env["PATH"] = str(ffmpeg_bin) + os.pathsep + env.get("PATH", "")
    source_audio = folder / "source.wav"
    source_midi = folder / "source.mid"
    generated = folder / "cover"
    anime = generated / "source_ch0_0.mid"
    needs_cover = not groove and not (steady and anime.is_file())
    try:
        if needs_cover or not source_midi.is_file():
            report("Tsumugi V2 · 準備分軌用音訊", 9)
            run_command(["ffmpeg", "-nostdin", "-v", "error", "-y", *FORMATS, "-i", folder / "input",
                         "-map", "0:a:0", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", source_audio],
                        folder, log, "準備 Tsumugi 音訊", env, check_cancel=check_cancel)
        if not source_midi.is_file():
            report("Tsumugi V2 · 載入模型或準備首次下載", 12)
            transcribe_source(python, worker, transcriber, cover, folder, source_audio, source_midi,
                              ffmpeg_bin, log, env, report, duration, check_cancel)
        fallback = read_record(folder / VELOCITY_FALLBACK)
        fallback_seconds = fallback.get("seconds")
        if fallback_seconds:
            report("Tsumugi V2 · 沿用已辨識音符，繼續改編", 52, velocity_fallback=fallback_seconds)
        if (groove or steady) and not (folder / "groove.mid").is_file():
            import pretty_midi
            from groove_cover import source_melody

            source_melody(pretty_midi.PrettyMIDI(str(source_midi)).instruments)
        if needs_cover:
            report("Tsumugi V2 · 準備鋼琴改編", 55)
            run_command([python, "-u", "-c", COVER_PROGRESS_ENTRY, "--checkpoint", CHECKPOINT,
                         "--source", source_midi, "--audio", source_audio, "--out-dir", generated,
                         "--num-samples", "1", "--seed", "42", "--dynamics", "1",
                         "--fill", "0", "--span", "0"], cover, log, "Tsumugi V2 鋼琴改編", env,
                        check_cancel=check_cancel, on_line=lambda line: report_cover_progress(line, report))
    finally:
        source_audio.unlink(missing_ok=True)

    if groove or steady:
        candidate = arrange_cover(folder, anime, duration, report, steady, accent_share, check_cancel,
                                  tempo_hint=fallback.get("bpm"))
        return publish_cover(folder, candidate, audio, duration, report, media, log, env, groove=True,
                             label="穩定伴奏" if steady else "Groove")
    return publish_cover(folder, anime, audio, duration, report, media, log, env,
                         melody_path=source_midi)


def arrange_cover(folder, anime, duration, report, steady, accent_share, check_cancel, *, tempo_hint=None):
    from groove_articulation import STEP, StemFrames, connect_groove_tails
    from groove_cover import analyze_stems, isolated_song, phrase_groove_backing, stabilize_anime, write_groove_cover
    from groove_gaps import fill_gaps, gap_candidates
    from groove_register import restore_chord_tails, shade_backing_attacks, vocal_activity, voice_first

    source = folder / "source.mid"
    base = folder / "groove.mid"
    activity_path = folder / "groove-vocals.npy"
    frames_path = folder / GROOVE_VOCAL_FRAMES
    keep_backing = {} if steady else {"keep_backing": folder / "pianoglow"}

    def cache_frames(frames):
        temporary = frames_path.with_suffix(".tmp.npy")
        try:
            np.save(temporary, np.stack((frames.pitch, frames.confidence, frames.rms)).astype(np.float32))
            temporary.replace(frames_path)
        except OSError:
            logging.getLogger(__name__).warning("Unable to cache Groove vocal frames", exc_info=True)
        finally:
            temporary.unlink(missing_ok=True)

    with ExitStack() as resources:
        stems = None
        vocal_frames = None
        if base.is_file():
            bpm = mido.tempo2bpm(next(e.tempo for e in mido.MidiFile(base).tracks[0] if e.type == "set_tempo"))
        else:
            label = "穩定伴奏" if steady else "Groove"

            def progress(stage, percent, **detail):
                if steady:
                    stage = stage.replace("Groove · ", label + " · ", 1)
                    percent = 66 + (percent - 55) * 21 / 33
                report(stage, percent, **detail)

            progress("Groove · 準備人聲與貝斯分析", 55)
            stems = resources.enter_context(isolated_song(folder / "input", progress, **keep_backing))
            np.save(activity_path, vocal_activity(stems[0]))
            phrasing = analyze_stems(stems, progress, check_cancel)
            vocal_frames = phrasing[0]
            cache_frames(vocal_frames)
            report(f"{label} · 編排雙手鋼琴", 88)
            bpm = write_groove_cover(source, base, stems=phrasing, tempo_hint=tempo_hint)
        if steady:
            report("套用動畫主旋律與穩定伴奏", 89)
            held = folder / "melody-held.mid"
            lead = held if extend_cover_melody(anime, source, held) else anime
            combined = folder / "steady.mid"
            stabilize_anime(base, read_cover_notes(lead), combined, bpm, accent_share=accent_share)
            return combined

        report("Groove · 修整吉他收音與低音交替", 89)
        expressive = folder / "groove-expressive.mid"
        phrase_groove_backing(source, base, expressive, bpm)
        candidates = gap_candidates(source, expressive, duration, bpm)
        unavailable = False
        def optional_stems(stage):
            nonlocal stems, unavailable
            if stems is None and not unavailable:
                def check_progress(_stage, _percent, **detail):
                    report(stage, 89, **detail)

                try:
                    stems = resources.enter_context(isolated_song(folder / "input", check_progress, **keep_backing))
                except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
                    unavailable = True
                    logging.getLogger(__name__).warning("Skipping optional Groove stem review: %s", error)
                    report("Groove · 沿用已完成的雙手編曲", 89,
                           separationNotice="這次無法讀取分軌做校對，已保留現有 Groove 編曲。")
            return stems

        protected_bass = set()
        if candidates:
            stage = "Groove · 核對左手空段的原曲伴奏"
            report(stage, 89)
            if optional_stems(stage) is None:
                return expressive
            added = fill_gaps(expressive, candidates, stems, duration, check_cancel, protected_bass=protected_bass)
            report("Groove · 左手伴奏核對完成", 89, groove_gap_notes=added)

        def activity():
            stage = "Groove · 核對主唱段落與伴奏音域"
            report(stage, 89)
            if activity_path.is_file():
                try:
                    mask = np.load(activity_path, allow_pickle=False)
                    if mask.dtype == np.bool_ and mask.shape == ((round(duration * RATE) + 319) // 320,):
                        return mask
                except (OSError, ValueError, EOFError):
                    pass
            if optional_stems(stage) is None:
                return None
            mask = vocal_activity(stems[0])
            # A reused cache can be hard-linked to another job. Replace the local entry.
            temporary = activity_path.with_suffix(".tmp.npy")
            np.save(temporary, mask)
            temporary.replace(activity_path)
            return mask

        restore_chord_tails(expressive, source, lambda: optional_stems("Groove · 核對和弦延音"),
                            protected_bass, check_cancel)
        voice_first(expressive, activity, protected_bass)
        softened = shade_backing_attacks(
            expressive, source, lambda: optional_stems("Groove · 校對伴奏重音"), protected_bass, check_cancel)
        if softened:
            report("Groove · 伴奏重音校對完成", 89, groove_attack_edits=softened)
        def load_vocal_frames():
            stage = "Groove · 核對主旋律音尾"
            if check_cancel:
                check_cancel()
            report(stage, 89)
            if vocal_frames is not None:
                return vocal_frames
            if frames_path.is_file():
                try:
                    frames = np.load(frames_path, allow_pickle=False)
                    if (frames.dtype == np.float32 and frames.ndim == 2 and frames.shape[0] == 3
                            and abs(frames.shape[1] * STEP - duration) < STEP * 2
                            and np.isfinite(frames).all()):
                        return StemFrames(*frames)
                except (OSError, ValueError, EOFError):
                    pass
            separation = optional_stems(stage)
            if separation is None:
                return None
            try:
                import torch
                from melody import release_pitch_model
                device = "cuda" if torch.cuda.is_available() else "cpu"
                try:
                    frames = StemFrames.analyze(separation[0], bass=False, device=device, check_cancel=check_cancel)
                finally:
                    release_pitch_model()
                cache_frames(frames)
                return frames
            except (ImportError, OSError, ValueError, RuntimeError):
                logging.getLogger(__name__).warning("Skipping optional Groove vocal-tail review", exc_info=True)
                report("Groove · 沿用原本的主旋律音尾", 89)
                return None

        connected = connect_groove_tails(expressive, load_vocal_frames)
        if connected:
            report("Groove · 主旋律音尾核對完成", 89, groove_vocal_tails=connected)
        return expressive


def publish_cover(folder, midi_path, audio, duration, report, media, log, env=None, *, melody_path=None,
                  groove=False, label=None):
    from transcription import render_midi, waveform_peaks

    label = label or ("Groove" if groove else "Tsumugi V2")
    if not midi_path.is_file():
        raise ValueError(f"{label} 沒有產生可試聽的鋼琴音符。")
    exports = folder / "r0"
    exports.mkdir(exist_ok=True)
    piano = exports / "piano.mid"
    holds = extend_cover_melody(midi_path, melody_path, piano) if melody_path and melody_path.is_file() else 0
    if not holds:
        shutil.copyfile(midi_path, piano)
    notes = read_cover_notes(piano)
    if not notes:
        raise ValueError(f"{label} 沒有產生可試聽的鋼琴音符。")
    report(f"{label} · 渲染鋼琴試聽", 90)
    wav = exports / "piano.wav"
    render_midi(piano, wav, duration)
    with wave.open(str(wav), "rb") as rendered:
        preview_duration = rendered.getnframes() / rendered.getframerate()
    run_command(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", wav, "-c:a", "libmp3lame",
                 "-q:a", "4", exports / "piano.mp3"], folder, log, "渲染鋼琴試聽", env)
    wav.unlink()
    # A complete final bar or reverb can outlast the source. Keep both players seekable to the same time.
    padding = max(0, round(preview_duration * RATE) - len(audio))
    if padding:
        run_command(["ffmpeg", "-nostdin", "-v", "error", "-y", *FORMATS, "-i", folder / "input",
                     "-map", "0:a:0", "-af", f"apad=whole_dur={preview_duration:.6f}",
                     "-c:a", "libmp3lame", "-q:a", "4", "-ac", "2", folder / "original.mp3"],
                    folder, log, "延長原音的試聽時間軸", env)
        media.update(duration=preview_duration, waveform=waveform_peaks(np.pad(audio, (0, padding))))
    report("鋼琴試聽已就緒", 98, **media, melody_holds=holds)
    if groove:
        import pretty_midi

        return [{"program": 100 if part.name.startswith("Right Hand") else 0,
                 "name": "右手主旋律" if part.name.startswith("Right Hand") else "左手伴奏",
                 "drum": False, "notes": sorted([note.start, note.end, note.pitch, note.velocity]
                                                for note in part.notes)}
                for part in pretty_midi.PrettyMIDI(str(piano)).instruments]
    return [{"program": 0, "name": "Piano", "drum": False, "notes": notes}]
