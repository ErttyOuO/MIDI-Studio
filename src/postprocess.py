"""Automatic cleanup of detected notes and arrangement for two piano hands."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass

VOICE_PROGRAMS = {100, 101}
SEGMENT_SECONDS = 32767 / 16000
HARMONIC_INTERVALS = (11, 12, 13, 23, 24, 25)


@dataclass(frozen=True)
class Cleanup:
    boundary_gap: float = 0.045
    voice_gap: float = 0.035
    voice_min: float = 0.060
    backing_min: float = 0.035
    voice_low: int = 45
    voice_high: int = 88


def monophonic(notes):
    """Resolve co-triggered harmonics and keep successive syllables through reverb."""
    if not notes:
        return []
    notes = sorted(notes)
    starts = [note[0] for note in notes]
    line = []
    for onset, end, pitch in notes:
        if not line or onset >= line[-1][1]:
            line.append([onset, end, pitch])
            continue

        old_onset, old_end, old_pitch = line[-1]
        if onset - old_onset > 0.08 + 1e-9:
            enclosed_harmonic = (end <= old_end and end - onset < 0.12 - 1e-9
                                 and pitch - old_pitch in HARMONIC_INTERVALS)
            if not enclosed_harmonic:
                line[-1][1] = onset
                line.append([onset, end, pitch])
            continue

        surrounding = []
        if len(line) >= 2 and onset - line[-2][1] < 0.40:
            surrounding.append(line[-2][2])
        following = bisect_left(starts, max(old_end, end))
        if following < len(notes) and starts[following] - max(old_end, end) < 0.40:
            surrounding.append(notes[following][2])

        def score(key, length):
            distance = sum(abs(key - other) for other in surrounding) / max(1, len(surrounding))
            harmonic = any(key - other in HARMONIC_INTERVALS for other in surrounding)
            return min(length, 2) - 0.025 * distance - 0.18 * harmonic

        if score(pitch, end - onset) > score(old_pitch, old_end - old_onset):
            line[-1] = [onset, end, pitch]
    return line


def clean_tracks(tracks, *, origin=0, config=Cleanup()):
    cleaned = []
    for track in tracks:
        if track["drum"]:
            cleaned.append(track)
            continue
        voice = track["program"] in VOICE_PROGRAMS
        by_pitch = defaultdict(list)
        for onset, end, pitch in sorted(track["notes"]):
            if voice and not config.voice_low <= pitch <= config.voice_high:
                continue
            same = by_pitch[pitch]
            if same:
                previous = same[-1]
                boundary = origin + round((onset - origin) / SEGMENT_SECONDS) * SEGMENT_SECONDS
                near_boundary = abs(onset - boundary) <= config.boundary_gap
                gap_limit = config.voice_gap if voice else 0.0
                if near_boundary:
                    gap_limit = config.boundary_gap
                gap = onset - previous[1]
                if gap <= 0 or (gap_limit > 0 and gap <= gap_limit + 1e-9):
                    previous[1] = max(previous[1], end)
                    continue
            same.append([onset, end, pitch])
        minimum = config.voice_min if voice else config.backing_min
        notes = sorted(note for group in by_pitch.values() for note in group
                       if note[1] - note[0] >= minimum - 1e-9)
        if track["program"] == 100:
            notes = monophonic(notes)
        if notes:
            cleaned.append({**track, "notes": notes})
    return cleaned


def fold_key(key):
    if key < 21:
        return 21 + (key - 21) % 12
    if key > 108:
        return 108 - (108 - key) % 12
    return key


def limit_backing(notes, limit):
    """Use at most one note per key and keep the bass plus sustained chord tones."""
    active = {}
    output = []
    by_onset = defaultdict(list)
    for note in notes:
        by_onset[note[0]].append(note)
    for onset in sorted(by_onset):
        active = {key: note for key, note in active.items() if note[1] > onset}
        new = {}
        for _, end, key in by_onset[onset]:
            new[key] = [onset, max(end, new.get(key, [0, 0])[1]), key]
        candidates = active | new
        bass = min(candidates)
        keys = sorted(candidates, key=lambda key: (key != bass, abs(key - 58) * 0.012
                      - min(candidates[key][1] - onset, 1), key))
        kept = set(keys[:limit])
        for key, note in active.items():
            if key not in kept or key in new:
                note[1] = onset
        active = {key: candidates[key] for key in kept}
        output.extend(note for key, note in new.items() if key in kept)
    return [note for note in output if note[1] > note[0]]


def debounce_backing(notes, *, retrigger_merge_sec=0.065, sustain_gap_sec=0.040,
                     min_dur_sec=0.080, melody_guard_sec=0.030):
    """Merge spurious attacks per folded piano key before clipping real retriggers."""
    by_pitch = defaultdict(list)
    for onset, end, pitch, *velocities in notes:
        if end > onset:
            by_pitch[pitch].append([onset, end, pitch, velocities[0] if velocities else None])

    result = []
    for same_pitch in by_pitch.values():
        merged = []
        last_attack = float("-inf")
        for note in sorted(same_pitch, key=lambda item: (item[0], item[1])):
            onset, end, _, velocity = note
            if merged:
                previous = merged[-1]
                double_attack = onset - last_attack < retrigger_merge_sec - 1e-9
                broken_sustain = (onset - previous[1] < sustain_gap_sec - 1e-9
                                  and min(previous[1] - previous[0], end - onset) < min_dur_sec - 1e-9)
                if double_attack or broken_sustain:
                    previous[1] = max(previous[1], end)
                    if velocity is not None:
                        previous[3] = velocity if previous[3] is None else max(previous[3], velocity)
                    last_attack = onset
                    continue
                if onset < previous[1]:
                    previous[1] = onset - melody_guard_sec
                    if previous[1] - previous[0] < min_dur_sec - 1e-9:
                        merged.pop()
            merged.append(note)
            last_attack = onset
        result.extend(merged)
    return sorted(result, key=lambda note: (note[0], note[1], note[2]))


def piano_hands(tracks, *, focus_voice=False, backing_limit=6, collision=None,
                retrigger_merge_sec=0.065, sustain_gap_sec=0.040, min_dur_sec=0.080,
                melody_guard_sec=0.030, include_velocity=False):
    if collision is not None:
        melody_guard_sec = collision
    # Prefer the solo vocal track. Use chorus only when the song has no solo vocal track.
    voice = 100 if any(track["program"] == 100 and track["notes"] for track in tracks) else 101
    right = monophonic([[on, off, fold_key(key)] for track in tracks if track["program"] == voice
                        and not track["drum"] for on, off, key, *_ in track["notes"]])
    melody = defaultdict(list)
    for onset, end, key in right:
        melody[key].append((onset, end))
    melody_ends = {key: [note[1] for note in notes] for key, notes in melody.items()}
    raw_backing = ([onset, end, fold_key(key), *velocity]
                   for track in tracks if not track["drum"] and track["program"] != voice
                   for onset, end, key, *velocity in track["notes"])
    merged = debounce_backing(raw_backing, retrigger_merge_sec=retrigger_merge_sec,
                              sustain_gap_sec=sustain_gap_sec, min_dur_sec=min_dur_sec,
                              melody_guard_sec=melody_guard_sec)
    backing = []
    velocities = {}
    for onset, end, key, velocity in merged:
        protected = melody.get(key, ())
        # Reserve space before a melody attack. Its release can hand the key back immediately.
        index = bisect_right(melody_ends.get(key, ()), onset)
        if index < len(protected):
            allowed_end = protected[index][0] - melody_guard_sec
            if end > allowed_end + 1e-9:
                if onset >= allowed_end - min_dur_sec - 1e-9:
                    continue
                end = allowed_end
        if end - onset >= min_dur_sec - 1e-9:
            backing.append([onset, end, key])
            velocities[onset, key] = velocity

    # Polyphony limiting can truncate a note a second time.
    accompaniment = [note for note in limit_backing(backing, backing_limit)
                     if note[1] - note[0] >= min_dur_sec - 1e-9]
    voice_margin = 0.6 + 1e-9
    vocal_ends = [note[1] for note in right]
    right_hand = list(right)
    left_hand = []
    for note in accompaniment:
        onset, end, key = note
        if include_velocity:
            note = note + [velocities[onset, key]]
        if not focus_voice and key >= 60:
            index = bisect_left(vocal_ends, onset - voice_margin)
            if index == len(right) or right[index][0] > end + voice_margin:
                right_hand.append(note)
                continue
        left_hand.append(note)
    return sorted(right_hand), left_hand
