"""Polyphonic transcription and local redraw for a solo piano recording."""
from collections import defaultdict
import logging
import math
import subprocess
from subprocess import SubprocessError

import mido
import numpy as np

from accompaniment import bytedance_output
from basic_pitch_workflow import CONTEXT, MAX_REGION, Preset, predict_notes
from piano_decay import merge_decaying_repeats
from rhythm import analyze_rhythm, load_rhythm
from separation import RATE

LOGGER = logging.getLogger(__name__)
PIANO_SOLO = "piano_solo"
PIANO_REPAIR = "rebuild_piano"
PIANO_FAST_REPAIR = "repair_fast_phrase"
PIANO_ATTACK_REPAIR = "review_piano_attacks"
PIANO_TOUCH_REPAIR = "repair_piano_touch"
PIANO_ROOM_CLEANUP = "remove_piano_room"
PIANO_MODEL = "ByteDance Piano"
FALLBACK_PIANO = Preset(.50, .30, 127.7)
SPLIT_KEY = 60


def clean_piano(notes):
    """Only resolve actual same-key overlaps. Keep ornaments, repeats and chord timing."""
    by_pitch = defaultdict(list)
    for a, b, pitch, *extra in notes:
        if b > a:
            by_pitch[pitch].append([a, b, pitch, extra[0] if extra else 90])
    result = []
    for group in by_pitch.values():
        lane = []
        for note in sorted(group):
            if lane and note[0] == lane[-1][0]:
                lane[-1][1] = max(lane[-1][1], note[1])
                lane[-1][3] = max(lane[-1][3], note[3])
                continue
            if lane and note[0] < lane[-1][1]:
                lane[-1][1] = note[0]
            lane.append(note)
        result.extend(lane)
    return sorted(result)


def piano_events(output, origin, start, stop):
    def times(event):
        return (max(start, origin + float(event["onset_time"]) - CONTEXT),
                min(stop, origin + float(event["offset_time"]) - CONTEXT))

    notes = clean_piano([
        [*times(event), int(event["midi_note"]), int(np.clip(event["velocity"], 1, 127))]
        for event in output["est_note_events"]
    ])
    pedals = [list(interval) for event in output["est_pedal_events"] or []
              if (interval := times(event))[1] > interval[0]]
    return notes, pedals


def infer_piano(audio, *, origin=0.0, preview=None):
    try:
        import torch

        padded = np.pad(audio, (round(CONTEXT * RATE), 0))
        device = "cuda" if torch.cuda.is_available() else "cpu"
        output, _ = bytedance_output(padded, device, onset_threshold=.30, frame_threshold=.10, preview=preview)
    except (ImportError, OSError, ValueError, RuntimeError, SubprocessError) as error:
        LOGGER.warning("Solo piano model unavailable; using direct Basic Pitch: %s", error)
    else:
        notes, pedals = piano_events(output, origin, origin, origin + len(audio) / RATE)
        return notes, pedals, PIANO_MODEL
    notes = predict_notes(audio, FALLBACK_PIANO, origin=origin, include_velocity=True)
    return clean_piano(notes), [], "Basic Pitch"


def run_piano(job_dir, report, *, prepared=None):
    from transcription import export_tracks, prepare_audio, render_midi

    audio, duration = prepare_audio(job_dir, report, prepared=prepared)
    if prepared is None:
        audio.astype("<f4", copy=False).tofile(job_dir / "piano.f32")
    report("辨識原音的鋼琴和弦與起音", 30)
    chunks, rolling_notes = [], []
    live_failed = False

    def preview(output, origin, start, end):
        nonlocal live_failed
        percent = 30 + 40 * end / duration
        report("辨識原音的鋼琴和弦與起音", percent)
        if live_failed:
            return
        notes, pedals = piano_events(output, origin, origin, end + 1.5)
        # The decoder provides three seconds of prior context and two seconds of lookahead.
        last = min(duration, end + 1.5)
        segment = audio[round(origin * RATE):round(last * RATE)]
        notes = merge_decaying_repeats(notes, segment, origin=origin)
        notes, _, _ = verify_piano_articulation(job_dir, notes, origin, last, duration, pedals=pedals)
        clip = [{"notes": [[a - origin, min(b, end) - origin, pitch, velocity]
                           for a, b, pitch, velocity in notes if a < end],
                 "pedals": [[a - origin, min(b, end) - origin] for a, b in pedals if a < end]}]
        midi = job_dir / "live-render.mid"
        wav = job_dir / "live-render.wav"
        try:
            write_piano(clip, midi, 120, hands=True)
            render_midi(midi, wav, end - origin)
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav),
                            "-ss", str(start - origin), "-t", str(end - start),
                            "-c:a", "libmp3lame", "-q:a", "5", str(job_dir / f"live-{len(chunks)}.mp3")],
                           capture_output=True, check=True)
        except (OSError, ValueError, RuntimeError, SubprocessError) as error:
            LOGGER.warning("Live piano preview unavailable for %s: %s", job_dir.name, error)
            live_failed = True
            return
        finally:
            midi.unlink(missing_ok=True)
            wav.unlink(missing_ok=True)
        chunks.append(end)
        rolling_notes.extend(note for note in notes if start <= note[0] < end)
        report("邊辨識邊更新試聽", percent, processed=end, live_chunks=chunks.copy(),
               live_notes=rolling_notes.copy(), step_done=end, step_total=duration, step_unit="秒音訊")

    notes, pedals, model = infer_piano(audio, preview=preview if duration > 12 else None)
    piano_decay_joins = None
    piano_fragments = 0
    if model == PIANO_MODEL:
        report("檢查同鍵延音與再次落鍵", 72)
        before = len(notes)
        notes = merge_decaying_repeats(notes, audio)
        piano_decay_joins = before - len(notes)
        notes, piano_fragments, joined = verify_piano_articulation(job_dir, notes, 0, duration, duration, pedals=pedals)
        piano_decay_joins += joined
    else:
        notes, _, _ = verify_piano_articulation(job_dir, notes, 0, duration, duration, only_keys=True)
    rhythm = load_rhythm(job_dir) if prepared else analyze_rhythm(job_dir, audio, "off", "mixture")
    tracks = [{"program": 0, "name": "Piano", "drum": False, "notes": notes, "pedals": pedals}] if notes else []
    report("產生鋼琴 MIDI 與試聽", 90, bpm=rhythm["bpm"], rhythmSource=rhythm["rhythmSource"],
           alignment="off", piano_model=model, piano_decay_joins=piano_decay_joins,
           piano_fragments=piano_fragments, repair_available=True)
    export_tracks(tracks, job_dir / "r0", duration, rhythm["bpm"], piano_solo=True)
    return tracks


def read_piano_cache(job_dir, duration, sample_count):
    path = job_dir / "piano.f32"
    if not path.is_file():
        path = job_dir / "prepared.f32"
    samples = round(duration * RATE) if sample_count is None else sample_count
    if not path.is_file() or path.stat().st_size != samples * 4:
        raise ValueError("找不到鋼琴原音快取，請重新匯入。")
    return np.memmap(path, dtype="<f4", mode="r")


def piano_source(job_dir):
    source = job_dir / "input"
    return source if source.is_file() else job_dir / "original.mp3"


def verify_piano_articulation(job_dir, notes, start, end, duration, *, only_keys=False, region_review=False, pedals=None):
    from piano_verify import verify_recorded_keys
    from piano_attacks import discard_release_echoes, refine_articulation
    from transcription import read_section

    source = piano_source(job_dir)
    if not notes or not source.is_file():
        return notes, 0, 0
    discarded = joined = 0
    for offset in range(0, math.ceil(end - start), 90):
        block_start = start + offset
        block_end = min(end, block_start + 90)
        origin = max(0, block_start - (6.15 if region_review else 1.9))
        try:
            # The last sustain window reads up to 280 ms after the target onset.
            audio = read_section(source, origin, min(duration, block_end + .28), channels=2)
        except (OSError, ValueError, SubprocessError) as error:
            LOGGER.warning("Piano articulation check unavailable: %s", error)
            break
        # Keep the user's edit bounds independent of the 90 second I/O chunks.
        # A disputed pair may straddle an internal chunk boundary.
        if not only_keys:
            notes, removed, merged = refine_articulation(notes, audio, origin=origin,
                                                        start=block_start, end=block_end)
            if pedals:
                kept = discard_release_echoes(notes, pedals, audio, origin=origin,
                                              start=block_start, end=block_end)
                removed += len(notes) - len(kept)
                notes = kept
            discarded += removed
            joined += merged
        notes = verify_recorded_keys(notes, audio, origin=origin, start=max(start, block_start - .085),
                                     end=block_end)
        if region_review:
            from piano_attacks import edit_piano_touch, review_attacks

            notes = review_attacks(notes, audio, origin=origin, start=block_start, end=block_end)
            notes, _, _ = edit_piano_touch(notes, audio, origin=origin, start=block_start, end=block_end)
    return notes, discarded, joined


def cleanup_piano_room(job_dir, tracks, data, duration, report, *, sample_count=None):
    from piano_attacks import ROOM_CONTEXT, review_attacks
    from piano_room import remove_room_notes
    from transcription import read_section

    if not tracks:
        return tracks

    audio = read_piano_cache(job_dir, duration, sample_count)
    region = (data["start"], min(data["end"], duration)) if "start" in data else None
    track = tracks[0]
    before = track["notes"]
    report("分析原音的延音與重擊", 25)
    mono = remove_room_notes(before, audio, region=region)
    source = job_dir / "original.mp3"
    notes = mono
    if source.is_file():
        suspects = set(map(tuple, before)) - set(map(tuple, mono))
        start, end = region or (0.0, duration)
        notes = before
        # Decode bounded stereo blocks so a long recording does not need a
        # second full-size audio cache. Read past each boundary for attack evidence.
        for offset in range(0, math.ceil(end - start), 90):
            block_start = start + offset
            block_end = min(block_start + 90, end)
            origin = max(0, block_start - ROOM_CONTEXT)
            report("比對雙聲道落鍵、泛音與相位", 35 + 45 * offset / (end - start))
            stereo = read_section(source, origin, min(block_end + .20, duration), channels=2)
            notes = review_attacks(notes, stereo, origin=origin, start=block_start, end=block_end,
                                   room_candidates=suspects)
    removed = len(before) - len(notes)
    report("完成殘響雜音檢查", 85, piano_room_removed=removed)
    return [{**track, "notes": notes}] if removed else tracks


def repair_piano_attacks(job_dir, tracks, data, duration, report):
    from piano_attacks import review_attacks
    from transcription import read_section

    if not tracks:
        return tracks
    start, end = data["start"], min(data["end"], duration)
    origin = max(0, start - .80)
    report("比對左右聲道的落鍵與延音相位", 35)
    audio = read_section(job_dir / "original.mp3", origin, min(end + .20, duration), channels=2)
    track = tracks[0]
    notes = review_attacks(track["notes"], audio, origin=origin, start=start, end=end)
    removed = len(track["notes"]) - len(notes)
    report("完成落鍵比對", 85, piano_attacks_removed=removed)
    return [{**track, "notes": notes}] if removed else tracks


def repair_piano_touch(job_dir, tracks, data, duration, report):
    from piano_attacks import edit_piano_touch
    from transcription import read_section

    if not tracks:
        return tracks
    start, end = data["start"], min(data["end"], duration)
    origin = max(0, start - 6.15)
    source = job_dir / "input"
    if not source.is_file():
        source = job_dir / "original.mp3"
    report("比對輕彈力度與高八度的原音", 35)
    audio = read_section(source, origin, min(end + .24, duration), channels=2)
    track = tracks[0]
    notes, softened, removed = edit_piano_touch(track["notes"], audio, origin=origin, start=start, end=end)
    report("完成輕彈與八度校對", 85, piano_touch_softened=softened, piano_touch_removed=removed)
    return [{**track, "notes": notes}, *tracks[1:]] if softened or removed else tracks


def repair_piano(job_dir, tracks, data, duration, report, *, sample_count=None):
    from transcription import number

    start = number(data, "start", 0, duration)
    end = min(duration, number(data, "end", start, duration + .00001))
    if not .00999 <= end - start <= MAX_REGION:
        raise ValueError("請選擇 0.01 至 90 秒的段落。")
    from piano_fast import repair_fast_notes
    from transcription import read_section

    first = max(0, round((start - CONTEXT) * RATE))
    samples = round(duration * RATE) if sample_count is None else sample_count
    last = min(samples, round((end + CONTEXT) * RATE))
    origin = first / RATE
    try:
        audio = read_piano_cache(job_dir, duration, sample_count)
        context_audio = audio[first:last]
    except ValueError:
        source = piano_source(job_dir)
        if not source.is_file():
            raise
        context_audio = read_section(source, origin, last / RATE)
    fast = data.get("action") == PIANO_FAST_REPAIR
    report("比對快速樂句的落鍵與收音" if fast else "重算原音的鋼琴段落", 35)
    found, _, model = infer_piano(context_audio, origin=origin)
    if fast:
        if not tracks:
            return tracks
        track = tracks[0]
        notes, added, trimmed = repair_fast_notes(track["notes"], found, context_audio,
                                                  origin=origin, start=start, end=end)
        verified, _, _ = verify_piano_articulation(job_dir, notes, start, end, duration, only_keys=True)
        corrected = len(set(map(tuple, verified)) - set(map(tuple, notes)))
        report("完成快速樂句校對", 85, fast_added=added, fast_trimmed=trimmed, fast_verified=corrected)
        return [{**track, "notes": verified}] if added or trimmed or corrected else tracks
    selected = [note for note in found if start <= note[0] < end]
    if not selected:
        raise ValueError("這次沒有找到新的鋼琴音符，已保留目前版本。")
    track = tracks[0] if tracks else {"program": 0, "name": "Piano", "drum": False, "notes": []}
    unchanged = [note for note in track["notes"] if not start <= note[0] < end]
    notes = clean_piano(unchanged + selected)
    if model == PIANO_MODEL:
        before = len(notes)
        notes = merge_decaying_repeats(notes, context_audio, origin=origin, region=(start, end))
        joined = before - len(notes)
    else:
        joined = 0
    # An older revision may contain a real attack the new inference missed.
    # Reconsider it only as a candidate, subject to the fast phrase's audio checks.
    notes, added, trimmed = repair_fast_notes(notes, [*found, *track["notes"]], context_audio,
                                             origin=origin, start=start, end=end)
    report("依原音校對音高、落鍵與輕彈", 72)
    notes, discarded, merged = verify_piano_articulation(job_dir, notes, start, end, duration,
                                                        only_keys=model != PIANO_MODEL, region_review=True,
                                                        pedals=track.get("pedals"))
    report("完成鋼琴段落校對", 85, piano_decay_joins=joined + merged, piano_fragments=discarded,
           fast_added=added, fast_trimmed=trimmed)
    return tracks if notes == track["notes"] else [{**track, "notes": notes}, *tracks[1:]]


def write_piano(tracks, path, bpm, *, hands):
    midi = mido.MidiFile(type=1, ticks_per_beat=480)
    tempo = mido.bpm2tempo(bpm)
    meta = midi.add_track("Conductor")
    meta.append(mido.MetaMessage("set_tempo", tempo=tempo, time=0))
    meta.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    source = tracks[0] if tracks else {}
    notes = clean_piano(source.get("notes", []))
    low = [note for note in notes if note[2] < SPLIT_KEY]
    high = [note for note in notes if note[2] >= SPLIT_KEY]
    parts = (("Right Hand", high), ("Left Hand", low)) if hands else (("Piano", notes),)

    def tick(time):
        return mido.second2tick(time, midi.ticks_per_beat, tempo)

    for channel, (name, notes) in enumerate(parts):
        events = []
        track = midi.add_track(name)
        track.append(mido.Message("program_change", channel=channel, program=0))
        for a, b, key, velocity in notes:
            if not (math.isfinite(a) and math.isfinite(b)):
                continue
            first, last = tick(a), tick(b)
            if last > first:
                events.extend(((first, 2, key, velocity), (last, 1, key, 0)))
        for a, b in source.get("pedals", []):
            first, last = tick(a), tick(b)
            if last > first:
                events.extend(((first, 0, 64, 127), (last, 0, 64, 0)))
        cursor = 0
        for at, kind, key, value in sorted(events):
            if kind == 0:
                message = mido.Message("control_change", channel=channel, control=key, value=value)
            else:
                message = mido.Message("note_on" if kind == 2 else "note_off",
                                       channel=channel, note=key, velocity=value)
            track.append(message.copy(time=at - cursor))
            cursor = at
    midi.save(path)
