"""Add acoustically supported accompaniment only inside long, empty left-hand spans."""
from bisect import bisect_right
from collections import defaultdict
from math import ceil

import mido
import numpy as np
import pretty_midi

from separation import RATE


def gap_candidates(source_path, arrangement, duration, bpm):
    parts = pretty_midi.PrettyMIDI(str(arrangement)).instruments
    left = sorted((n.start, n.end) for part in parts if part.name.startswith("Left Hand") for n in part.notes)
    gaps = []
    cursor = 0.
    for start, end in [*left, (duration, duration)]:
        if start - cursor >= max(1.2, 120 / bpm):
            # Preserve the space immediately before/after an established accompaniment phrase.
            gaps.append((cursor + (.12 if cursor else 0), start - (.12 if start < duration else 0)))
        cursor = max(cursor, end)
    if not gaps:
        return []
    starts = [a for a, _ in gaps]
    candidates = []
    for part in pretty_midi.PrettyMIDI(str(source_path)).instruments:
        # Pitched backing families: keys, guitars, bass, strings and synth pads.
        if (part.is_drum or not (0 <= part.program <= 51 or 88 <= part.program <= 95)
                or any(label in part.name.casefold() for label in ("melody", "vocal", "voice", "choir"))):
            continue
        bass = 32 <= part.program <= 39
        for note in part.notes:
            i = bisect_right(starts, note.start) - 1
            if i < 0 or not 32 <= note.pitch <= 76 or note.velocity < 42:
                continue
            end = min(note.end, gaps[i][1])
            if end - note.start >= .085:
                candidates.append((note.start, note.pitch, end, note.velocity, bass))
    return sorted(candidates)


def pitch_supported(stem, vocals, start, end, pitch):
    """Check the recorded pitch before octave folding. Reject silence and vocal bleed."""
    first = max(0, round(start * RATE))
    stop = min(len(stem), len(vocals), round(end * RATE))
    width = min(2560, stop - first)
    if width < .075 * RATE:
        return False
    window = np.hanning(width)
    scale = 2 / window.sum()
    fft_size = 8192
    center = 440 * 2 ** ((pitch - 69) / 12) * fft_size / RATE
    band = slice(round(center * .98), round(center * 1.02) + 1)
    positions = np.linspace(first, stop - width, min(12, 1 + ceil((stop - first - width) / (.08 * RATE))), dtype=int)
    evidence = 0
    for offset in positions:
        signal = np.abs(np.fft.rfft(stem[offset:offset + width] * window, n=fft_size)) * scale
        level = signal[band].max()
        if level < max(.0025, .12 * signal[20:610].max()):
            continue
        voice = np.abs(np.fft.rfft(vocals[offset:offset + width] * window, n=fft_size)) * scale
        if level >= .18 * voice[band].max():
            evidence += 1
    return evidence >= ceil(.25 * len(positions))


def fill_gaps(path, candidates, stems, duration, check_cancel=None, *, protected_bass=None):
    """Insert new events into the final left track, preserving every existing absolute tick."""
    vocals, bass, other = stems
    score = mido.MidiFile(path)
    tempo = next(m.tempo for m in score.tracks[0] if m.type == "set_tempo")
    ticks_per_sec = score.ticks_per_beat * 1_000_000 / tempo
    right = defaultdict(list)
    for part in pretty_midi.PrettyMIDI(str(path)).instruments:
        if part.name.startswith("Right Hand"):
            for n in sorted(part.notes, key=lambda n: n.start):
                right[n.pitch].append((n.start, n.end))
    events = []
    active = []
    last_attack = {}
    for onset, pitch, release, velocity, is_bass in candidates:
        if check_cancel:
            check_cancel()
        root = pitch < 55
        key = pitch if root else pitch - 12
        start, end = onset, release
        if end - start > .25:
            end -= .035 if root else .075
        for attack, stop in right[key]:
            if stop + .030 <= start:
                continue
            if attack >= end + .030:
                break
            if start >= attack:
                start = stop + .030
            else:
                end = min(end, attack - .030)
                break
        a = round(start * ticks_per_sec)
        b = min(round(end * ticks_per_sec), int(duration * ticks_per_sec))
        if b - a < ceil(.08 * ticks_per_sec) or start - last_attack.get(key, -1) < .20:
            continue
        # A delayed start after a vocal collision can reorder candidates: compare full intervals.
        active = [item for item in active if item[1] > round(onset * ticks_per_sec)]
        overlapping = [(s, e, k) for s, e, k in active if s < b and e > a]
        if any(abs(k - key) <= 1 for _, _, k in overlapping):
            continue
        if any(sum(s <= t < e for s, e, _ in overlapping) >= 2 for t in (a, *(s for s, _, _ in overlapping if s > a))):
            continue
        if not pitch_supported(bass if is_bass else other, vocals, start, end, pitch):
            continue
        strength = round(np.clip(.60 * velocity + 19 if root else .55 * velocity + 12, 43, 72))
        active.append((a, b, key))
        if is_bass and protected_bass is not None:
            protected_bass.add((a, key))
        last_attack[key] = start
        events.extend([(a, mido.Message("note_on", channel=1, note=key, velocity=strength)),
                       (b, mido.Message("note_off", channel=1, note=key, velocity=0))])
    if not events:
        return 0
    added = len(events) // 2
    left = next(t for t in score.tracks if t.name.startswith("Left Hand"))
    tick = 0
    existing = []
    for msg in left:
        tick += msg.time
        if msg.type != "end_of_track":
            existing.append((tick, msg))
    left.clear()
    previous = 0
    for when, msg in sorted(existing + events, key=lambda item: item[0]):
        left.append(msg.copy(time=when - previous))
        previous = when
    left.append(mido.MetaMessage("end_of_track", time=max(0, tick - previous)))
    score.save(path)
    return added
