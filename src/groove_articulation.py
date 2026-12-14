"""Use isolated vocal and bass envelopes to phrase the opt-in groove arrangement."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from math import ceil

import mido
import numpy as np
from scipy.ndimage import median_filter

from melody import PITCH_HOP, RATE, frame_rms, pitch_frames

STEP = PITCH_HOP / RATE


@dataclass
class StemFrames:
    pitch: np.ndarray
    confidence: np.ndarray
    rms: np.ndarray

    @classmethod
    def analyze(cls, audio, *, bass, device, check_cancel=None):
        frequency, confidence = pitch_frames(audio, bass=bass, device=device, check_cancel=check_cancel)
        return cls(69 + 12 * np.log2(np.maximum(frequency, 1) / 440),
                   median_filter(confidence, size=3), frame_rms(audio, PITCH_HOP, len(frequency)))


def same_pitch(pitches, pitch, bass):
    difference = pitches - pitch
    if bass:
        difference = (difference + 6) % 12 - 6
    return np.abs(difference) <= (1.0 if bass else 1.35)


def continuous_vowel(frames, key, boundary):
    center = round(boundary / STEP)
    if center < 8 or center + 8 >= len(frames.rms):
        return False
    left = frames.rms[center - 8:center - 2]
    right = frames.rms[center + 2:center + 8]
    middle = slice(center - 3, center + 4)
    peak = max(np.median(left), np.median(right))
    sustained = same_pitch(frames.pitch[middle], key, False) & (frames.confidence[middle] >= .57)
    return (peak >= .008 and sustained.sum() >= 5 and
            np.percentile(frames.rms[middle], 20) >= peak * .58)


def finish_note(frames, start, end, key, next_start, *, bass):
    # Keep the attack time. Search for the stem's release close to the MIDI release.
    lower = start + .085
    stop = min(end + (.25 if bass else .32), next_start, len(frames.rms) * STEP)
    if stop <= lower:
        return end
    first, last = round(start / STEP), min(len(frames.rms), round(stop / STEP))
    base_end = min(last, max(first + 1, round(end / STEP)))
    if last - first < 9:
        return end
    body = frames.rms[first:base_end]
    threshold = max(.008 if bass else .004, .14 * np.percentile(body, 80))
    levels = frames.rms[first:last]
    support = (same_pitch(frames.pitch[first:last], key, bass) &
               (frames.confidence[first:last] >= (.42 if bass else .53)) & (levels >= threshold))
    boundary = base_end - first
    if support[:boundary].sum() < max(5, boundary * .25):
        return end
    candidates = np.flatnonzero(support[max(0, boundary - 10):boundary])
    if candidates.size:
        chosen = max(0, boundary - 10) + int(candidates[-1])
        for index in np.flatnonzero(support[chosen + 1:]) + chosen + 1:
            if index - chosen > (3 if bass else 5):
                break
            chosen = index
    else:
        # Trim only a genuinely quiet tail. A change of tracked pitch alone could be vibrato.
        if np.percentile(levels[max(0, boundary - 7):boundary], 80) >= threshold:
            return end
        chosen = int(np.flatnonzero(support[:boundary])[-1])
    release = min(stop, max(lower, end - .18, (first + chosen + 1) * STEP))
    if not bass and release < end:
        if end - release < .07 or np.max(levels[max(0, boundary - 4):boundary]) >= threshold:
            return end
        release = max(release, end - .12)
    return release if abs(release - end) >= .028 else end


def phrase_stem(notes, frames, *, bass=False):
    """Return seconds, MIDI pitch and expressive velocity from source notes and acoustic evidence."""
    notes = sorted(notes)
    if not notes or not len(frames.rms):
        return []
    if not bass:
        joined = []
        for start, end, key in notes:
            if (joined and key == joined[-1][2] and -.01 <= start - joined[-1][1] <= .045
                    and continuous_vowel(frames, key, start)):
                joined[-1][1] = max(joined[-1][1], end)
            else:
                joined.append([start, end, key])
        notes = joined
    reference = max(.01, np.percentile(frames.rms, 85))
    shaped = []
    for index, (start, end, key) in enumerate(notes):
        next_start = float("inf")
        if index + 1 < len(notes):
            next_start, _, next_key = notes[index + 1]
            if bass and key == next_key:
                next_start -= .024
        end = finish_note(frames, start, end, key, next_start, bass=bass)
        if start + .085 <= next_start < end:
            end = next_start
        first, last = round((start + .026) / STEP), round(min(end, start + .14) / STEP)
        attack = frames.rms[first:last]
        level = np.percentile(attack, 80) if attack.size else reference
        db = 20 * np.log10(max(.002, level) / reference)
        if bass:
            center = 80 if end - start <= .23 else 73 if end - start >= .42 else 76
            velocity = center + 1.55 * db
        else:
            velocity = 91 + 1.25 * db
        velocity = round(np.clip(velocity, 49 if bass else 62, 84 if bass else 99))
        shaped.append([start, end, key, velocity])
    return shaped


def is_tail_transition(end, key, following, next_key):
    return key != next_key and -.01 <= following - end <= .190


def vocal_tail(frames, start, end, key, following, next_key, *, bass_changes):
    if not is_tail_transition(end, key, following, next_key):
        return end
    gap = following - end
    interval = abs(key - next_key)

    def evidence(first, last, confidence):
        window = slice(max(0, ceil(first / STEP)), max(0, ceil(last / STEP)))
        difference = (frames.pitch[window] - key + 6) % 12 - 6
        pitched = (np.abs(difference) <= 1.25) & (frames.confidence[window] >= .53)
        if confidence < .53:
            pitched |= (np.abs(difference) <= .80) & (frames.confidence[window] >= confidence)
        return frames.rms[window], pitched

    level, pitched = evidence(max(start + .025, end - .045), end, .49 if gap > .012 else .53)
    if len(level) < 3 or pitched.mean() < .60 or np.median(level) < .019:
        return end
    threshold = max(.017, .32 * np.median(level[pitched]))
    if gap > .012:
        # A fading note can still have reliable pitch at a lower level.
        edge, stable = evidence(end - .022, end, .49)
        if len(edge) >= 2 and stable.all():
            threshold = max(.017, min(threshold, .60 * np.median(edge)))
        limit = min(end + .070, following - (.018 if bass_changes else .010))
    else:
        overlap = .022 if interval == 1 else .040 if interval <= 3 else .033
        limit = following + (min(overlap, .020) if bass_changes else overlap)

    level, pitched = evidence(end, limit, .53)
    unsupported = np.flatnonzero(~(pitched & (level >= threshold)))
    supported = unsupported[0] if len(unsupported) else len(level)
    target = min(limit, end + supported * STEP)
    return target if supported >= 2 and target - end >= .015 else end


def connect_groove_tails(path, load_frames):
    """Extend supported right-hand releases without changing any note-on or left-hand event."""
    from groove_register import note_spans
    from melody_sustain import TempoMap, absolute_tracks, key_lanes, paired_notes

    midi = mido.MidiFile(path)
    right_index = next(i for i, track in enumerate(midi.tracks) if track.name.startswith("Right Hand"))
    left_track = next(track for track in midi.tracks if track.name.startswith("Left Hand"))
    tracks = absolute_tracks(midi)
    tempo = TempoMap(midi, tracks)
    notes = sorted((tempo.seconds(start), tempo.seconds(end), pitch, position)
                   for (_, pitch), lane in key_lanes(tracks, [right_index]).items()
                   for start, end, _, position in paired_notes(lane))
    if not any(is_tail_transition(end, key, following, next_key)
               for (_, end, key, _), (following, _, next_key, _) in zip(notes, notes[1:])):
        return 0
    frames = load_frames()
    if frames is None:
        return 0
    left = [(tempo.seconds(start), tempo.seconds(end), pitch) for start, end, pitch in note_spans(left_track)]
    by_key = defaultdict(list)
    for start, end, pitch in left:
        by_key[pitch].append((start, end))
    bass = [(start, pitch) for start, _, pitch in left if pitch <= 50]
    changes = [start for (_, prior), (start, pitch) in zip(bass, bass[1:]) if (pitch - prior) % 12]
    right_starts = defaultdict(list)
    for start, _, pitch, _ in notes:
        right_starts[pitch].append(start)

    releases = {}
    for (start, end, key, position), (following, _, next_key, _) in zip(notes, notes[1:]):
        bass_changes = bisect_left(changes, following + .040) > bisect_right(changes, following - .040)
        target = vocal_tail(frames, start, end, key, following, next_key, bass_changes=bass_changes)
        if target <= end:
            continue
        for onset, release in by_key[key]:
            if onset >= target:
                break
            if release > end:
                target = min(target, onset - .010)
                break
        following_key = bisect_right(right_starts[key], start)
        if following_key < len(right_starts[key]):
            target = min(target, right_starts[key][following_key] - .010)
        if target - end >= .015:
            releases[position] = tempo.tick(target)

    if releases:
        events = tracks[right_index]
        adjusted = [(releases.get(i, tick), i, event)
                    for i, (tick, event) in enumerate(events) if event.type != "end_of_track"]
        previous = 0
        track = mido.MidiTrack()
        for tick, _, event in sorted(adjusted):
            track.append(event.copy(time=tick - previous))
            previous = tick
        last_tick, event = events[-1]
        if event.type == "end_of_track":
            track.append(event.copy(time=max(0, last_tick - previous)))
        midi.tracks[right_index] = track
        midi.save(path)
    return len(releases)
