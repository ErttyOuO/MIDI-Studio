"""Basic Pitch two-hand V1 and edits against cached, drumless audio."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

from postprocess import monophonic, piano_hands
from rhythm import analyze_rhythm, load_rhythm, soft_quantize
from separation import RATE, read_stems, separate

CONTEXT = 0.5
JOIN_CONTEXT = 0.2
MAX_REGION = 90
MIN_BACKING = 0.080
RETRIGGER = 0.065
GUARD = 0.030
EPSILON = 1e-9
REPAIR_ACTIONS = (
    "boost_vocal_keep_rhythm",
    "rebuild_rhythm_keep_vocal",
    "rebuild_both",
)


@dataclass(frozen=True)
class Preset:
    onset: float
    frame: float
    length_ms: int
    minimum_frequency: float | None = None
    maximum_frequency: float | None = None
    melodia: bool = True


VOCAL_V1 = Preset(.40, .30, 80)
BACKING_V1 = Preset(.55, .55, 125, 65.41, 1046.50, melodia=False)
VOCAL_REPAIR = Preset(.25, .20, 65)
BACKING_REPAIR = Preset(.62, .62, 140, 65.41, 1046.50, melodia=False)


@lru_cache(maxsize=1)
def load_basic_pitch():
    vendor = Path(__file__).resolve().parents[1] / ".downloads/basic-pitch"
    if vendor.is_dir() and str(vendor) not in sys.path:
        sys.path.insert(0, str(vendor))
    try:
        from basic_pitch import ICASSP_2022_MODEL_PATH
        from basic_pitch.inference import Model
    except ImportError as error:
        raise ValueError("找不到 Basic Pitch 或 ONNX 依賴。請執行 setup.ps1 後重新啟動。") from error

    # Select the ONNX export of Spotify's ICASSP 2022 checkpoint on Windows.
    path = Path(ICASSP_2022_MODEL_PATH).with_suffix(".onnx")
    return Model(path)


def predict_notes(audio, preset, *, origin=0.0, include_velocity=False):
    import soundfile

    model = load_basic_pitch()
    from basic_pitch.constants import AUDIO_SAMPLE_RATE, FFT_HOP
    from basic_pitch.inference import run_inference
    from basic_pitch.note_creation import model_output_to_notes

    pad = round(CONTEXT * RATE)
    with TemporaryDirectory() as folder:
        source = Path(folder) / "padded.wav"
        soundfile.write(source, np.pad(audio, (pad, 0)), RATE, subtype="FLOAT")
        output = run_inference(source, model)
    _, events = model_output_to_notes(
        output, onset_thresh=preset.onset, frame_thresh=preset.frame,
        min_note_len=round(preset.length_ms / 1000 * AUDIO_SAMPLE_RATE / FFT_HOP),
        min_freq=preset.minimum_frequency, max_freq=preset.maximum_frequency,
        include_pitch_bends=False, melodia_trick=preset.melodia,
    )
    stop = origin + len(audio) / RATE
    notes = []
    for onset, end, pitch, amplitude, _ in events:
        a = round(max(origin, origin + float(onset) - CONTEXT), 6)
        b = round(min(stop, origin + float(end) - CONTEXT), 6)
        if b > a:
            note = [a, b, int(pitch)]
            if include_velocity:
                note.append(max(1, min(127, round(float(amplitude) * 127))))
            notes.append(note)
    return sorted(notes)


def hand_tracks(voice, backing):
    tracks = ((0, "Piano", backing), (100, "Singing Voice", voice))
    return [{"program": program, "name": name, "drum": False, "notes": notes}
            for program, name, notes in tracks if notes]


def arrange_v1(tracks):
    right, left = piano_hands(tracks, focus_voice=True)
    return hand_tracks(right, left)


def run_v1(job_dir, report, alignment):
    from transcription import export_tracks, prepare_audio

    audio, duration = prepare_audio(job_dir, report)
    report("分離人聲與無鼓伴奏", 5)
    stems = separate(job_dir, len(audio), report, drumless=True)
    if stems is None:
        raise ValueError("無法取得人聲與無鼓伴奏快取。")
    vocals, accompaniment = stems
    report("分析 BPM 與拍點", 35, separation="demucs")
    rhythm = analyze_rhythm(job_dir, accompaniment, alignment, "accompaniment")
    report("Basic Pitch 辨識人聲", 45, bpm=rhythm["bpm"], rhythmSource=rhythm["rhythmSource"],
           device="ONNX CPU")
    voice = predict_notes(vocals, VOCAL_V1)
    report("Basic Pitch 辨識無鼓伴奏", 68)
    backing = predict_notes(accompaniment, BACKING_V1)
    tracks = arrange_v1(soft_quantize(hand_tracks(voice, backing), rhythm, duration))
    report("產生雙手 MIDI 與試聽", 90, repair_available=True)
    export_tracks(tracks, job_dir / "r0", duration, rhythm["bpm"], arranged=True)
    return tracks


def retained(notes, start, end, *, minimum=0.0):
    """Keep attacks outside the selection, trimming a note entering it from the left."""
    result = []
    for onset, offset, key in notes:
        if onset >= end:
            result.append([onset, offset, key])
        elif onset < start:
            stop = min(offset, start)
            if stop > onset and stop - onset >= minimum - EPSILON:
                result.append([onset, stop, key])
    return result


def protect_voice(candidates, frozen_backing, start, end):
    """Keep the backing intact. Shorten or reject only new conflicting vocal notes."""
    by_key = defaultdict(list)
    for onset, offset, key in frozen_backing:
        if offset + GUARD > start - JOIN_CONTEXT:
            by_key[key].append((onset, offset + GUARD))
    for regions in by_key.values():
        regions.sort()
    ends = {key: [offset for _, offset in regions] for key, regions in by_key.items()}
    protected = []
    for onset, offset, key in candidates:
        i = bisect_right(ends.get(key, ()), onset + EPSILON)
        regions = by_key.get(key, ())
        if i < len(regions):
            # The shared guard is before a melody onset. A backing note may start
            # immediately after the melody releases the key.
            offset = min(offset, regions[i][0])
        if onset < end and offset - onset >= VOCAL_REPAIR.length_ms / 1000 - EPSILON:
            protected.append([onset, offset, key])
    return protected


def splice_region(original, candidates, start, end, *, backing=False):
    """Check the join with immutable outside attacks; return the old lane on an empty repair."""
    minimum = MIN_BACKING if backing else VOCAL_REPAIR.length_ms / 1000
    saved = retained(original, start, end, minimum=MIN_BACKING if backing else 0.0)
    first_after = {}
    # Include the following attack even if it is beyond the local margin: a long note can reach it.
    for onset, _, key in saved:
        if onset >= end:
            first_after.setdefault(key if backing else None, onset)
    previous = {key: onset for onset, offset, key in saved
                if backing and start - JOIN_CONTEXT <= onset < start and offset > start - JOIN_CONTEXT}
    accepted = []
    for onset, offset, key in sorted(candidates):
        if not start <= onset < end:
            continue
        following = first_after.get(key if backing else None, float("inf"))
        if backing:
            if (onset - previous.get(key, float("-inf")) < RETRIGGER - EPSILON
                    or following - onset < RETRIGGER - EPSILON):
                continue
            if offset > following:
                offset = following - GUARD
        else:
            offset = min(offset, following)
        if offset - onset >= minimum - EPSILON:
            accepted.append([onset, offset, key])
    return sorted(saved + accepted) if accepted else original


def check_join(voice, backing, start, end):
    lower, upper = max(0.0, start - JOIN_CONTEXT), end + JOIN_CONTEXT
    local = [note for note in backing if note[0] < upper and note[1] > lower]
    # Re-run the same-key and melody guards without re-ranking chords. This is a check,
    # so an outside attack or a frozen hand is never changed by the second pass.
    _, checked = piano_hands(hand_tracks(voice, local), focus_voice=True, backing_limit=len(local))
    if sorted(checked) != sorted(local):
        raise ValueError("新舊音符在選取邊界衝突，已保留目前版本。")


def repair_region(job_dir, tracks, data, duration, report, *, sample_count=None, separated_f0=False):
    from transcription import number

    start = number(data, "start", 0, duration)
    end = min(duration, number(data, "end", start, duration + 0.00001))
    if not 0.00999 <= end - start <= MAX_REGION:
        raise ValueError("請選擇 0.01 至 90 秒的段落。")
    # Older job state may have only the duration computed by prepare_audio().
    samples = round(duration * RATE) if sample_count is None else sample_count
    stems = (read_stems(job_dir, samples, isolated=True, rhythm_drums=True)
             if separated_f0 else read_stems(job_dir, samples))
    if stems is None:
        raise ValueError("找不到此工作階段的分軌快取。請重新匯入音訊。")
    first = max(0, round((start - CONTEXT) * RATE))
    last = min(len(stems[0]), round((end + CONTEXT) * RATE))
    origin = first / RATE
    old = {track["program"]: track["notes"] for track in tracks}
    voice, backing = old.get(100, []), old.get(0, [])
    action = data["action"]
    new_voice = []
    new_backing = []
    if separated_f0:
        from vocal_workflow import transcribe_parts

        new_voice, new_backing, _, _ = transcribe_parts(
            tuple(stem[first:last] for stem in stems), report,
            voice=action != "rebuild_rhythm_keep_vocal", backing=action != "boost_vocal_keep_rhythm",
        )
        new_voice = [[a + origin, b + origin, key] for a, b, key in new_voice if start <= a + origin < end]
        new_backing = [[a + origin, b + origin, key] for a, b, key in new_backing if start <= a + origin < end]
    elif action != "rebuild_rhythm_keep_vocal":
        report("重算選取段落的人聲", 20)
        new_voice = [note for note in predict_notes(stems[0][first:last], VOCAL_REPAIR, origin=origin)
                     if start <= note[0] < end]
    if not separated_f0 and action != "boost_vocal_keep_rhythm":
        report("重算選取段落的無鼓伴奏", 45)
        new_backing = [note for note in predict_notes(stems[1][first:last], BACKING_REPAIR, origin=origin)
                       if start <= note[0] < end]
    aligned = soft_quantize(hand_tracks(new_voice, new_backing), load_rhythm(job_dir), duration,
                            region=(start, end))
    detected = {track["program"]: track["notes"] for track in aligned}
    new_voice = monophonic(detected.get(100, []))
    new_backing = detected.get(0, [])

    def replace_voice(protected):
        candidates = protect_voice(new_voice, protected, start, end)
        return splice_region(voice, candidates, start, end)

    fixed_voice = replace_voice(retained(backing, start, end, minimum=MIN_BACKING) if new_backing else backing)
    _, cleaned_backing = piano_hands(hand_tracks(fixed_voice, new_backing), focus_voice=True, backing_limit=4)
    fixed_backing = splice_region(backing, cleaned_backing, start, end, backing=True)
    if fixed_backing is backing and new_backing:
        fixed_voice = replace_voice(backing)
    if fixed_voice == voice and fixed_backing == backing:
        raise ValueError("這次重算沒有可安全套用的變更，已保留目前版本。")
    report("檢查拼接與雙手避讓", 75)
    check_join(fixed_voice, fixed_backing, start, end)
    return hand_tracks(fixed_voice, fixed_backing)
