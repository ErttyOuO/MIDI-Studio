"""Keep the sung melody above the piano accompaniment in the final Groove MIDI."""
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from functools import lru_cache
from math import ceil

import mido
import numpy as np
import pretty_midi
from scipy.ndimage import binary_closing
from separation import RATE
from groove_gaps import pitch_supported


def vocal_activity(audio):
    """One boolean per 20 ms of the isolated vocal; inexpensive to share with cached jobs."""
    hop = RATE // 50
    frames = np.pad(audio, (0, -len(audio) % hop)).reshape(-1, hop)
    if not len(frames):
        return np.zeros(0, dtype=bool)
    rms = np.sqrt(np.einsum("ij,ij->i", frames, frames) / hop)
    active = rms >= max(.004, .08 * np.percentile(rms, 90))
    # Bridge brief consonants within a syllable. Keep leading and trailing frames.
    active = binary_closing(np.pad(active, 5), structure=np.ones(5))[5:-5]
    for first, last in np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2):
        if last - first < 3:
            active[first:last] = False
    return active


def note_spans(track):
    pending = defaultdict(deque)
    spans = []
    tick = 0
    for msg in track:
        tick += msg.time
        if msg.type == "note_on" and msg.velocity:
            pending[msg.channel, msg.note].append(tick)
        elif msg.type in ("note_off", "note_on"):
            starts = pending[msg.channel, msg.note]
            if starts:
                spans.append((starts.popleft(), tick, msg.note))
    return sorted(spans)


def restore_chord_tails(path, source, stem_provider, protected_bass, check_cancel=None):
    """Carry an already struck, recorded keys/organ tone through an unintended full rest."""
    midi = mido.MidiFile(path)
    left_track = next(t for t in midi.tracks if t.name.startswith("Left Hand"))
    left = note_spans(left_track)
    right = note_spans(next(t for t in midi.tracks if t.name.startswith("Right Hand")))
    tempo = next(m.tempo for m in midi.tracks[0] if m.type == "set_tempo")
    ticks = midi.ticks_per_beat * 1e6 / tempo
    cursor = 0
    gaps = []
    for a, b, _ in sorted(right + left):
        if cursor and .24 * ticks <= a - cursor <= 1.5 * ticks:
            gaps.append((cursor, a))
        cursor = max(cursor, b)
    chords = defaultdict(list)
    for part in pretty_midi.PrettyMIDI(str(source)).instruments:
        if part.is_drum or not (0 <= part.program < 8 or 16 <= part.program < 24):
            continue
        for n in part.notes:
            if n.end - n.start >= .5:
                chords[n.pitch].append((round(n.start * ticks), round(n.end * ticks)))
    # Bass and plucked notes can continue under a gap in the held keyboard
    # harmony. Match the keyboard onsets before measuring that gap.
    harmony = [(a, b, key) for a, b, key in left if 51 <= key <= 70
               and (a, key) not in protected_bass
               and any(abs(a - on) < .055 * ticks for on, _ in chords[key])]
    harmony_gaps = []
    cursor = 0
    for a, b, _ in sorted(harmony):
        if cursor and a - cursor >= .45 * ticks:
            harmony_gaps.append((cursor, min(a, cursor + round(3.2 * ticks))))
        cursor = max(cursor, b)
    edits = {}
    all_notes = right + left
    releases = sorted(left, key=lambda n: n[1])
    ends = [n[1] for n in releases]
    full_gaps = set(gaps)
    for start, stop in sorted(full_gaps.union(harmony_gaps)):
        if check_cancel:
            check_cancel()
        harmony_only = (start, stop) not in full_gaps
        recent = releases[bisect_right(ends, start - 1.2 * ticks):bisect_right(ends, start)]
        for a, b, key in sorted(recent, key=lambda n: n[2]):
            if not 51 <= key <= (62 if harmony_only else 70) or (a, key) in protected_bass:
                continue
            if harmony_only and (b - a < 1.5 * ticks or b != start):
                continue
            if edits.get((a, key), (key, b))[1] >= stop:
                continue
            releases_in_source = [off for on, off in chords[key] if abs(on - a) < .055 * ticks and off > b]
            if not releases_in_source:
                continue
            finish = min(stop, max(releases_in_source)) if harmony_only else stop
            if max(releases_in_source) < finish:
                continue
            if harmony_only:
                # Only carry the existing key below the active melody.
                finish = min([finish] + [on - ceil(.03 * ticks) for on, off, k in right
                                        if k <= key and on < finish + .03 * ticks and off > b])
                if finish - b < .4 * ticks:
                    continue
                overlapping = [(on, off) for on, off, _ in left if on < finish and off > b]
                for at in sorted({b, *(max(b, on) for on, _ in overlapping)}):
                    if sum(on <= at < off for on, off in overlapping) >= 4:
                        finish = at
                        break
                if finish - b < .4 * ticks:
                    continue
            if any(k == key and on < finish and off > b for on, off, k in all_notes):
                continue
            stems = stem_provider()
            if stems is None:
                return
            voice, _, other = stems
            recorded = other[round(b / ticks * RATE):round(finish / ticks * RATE)]
            hop = RATE // 25
            blocks = recorded[:len(recorded) // hop * hop].reshape(-1, hop)
            quiet = np.einsum("ij,ij->i", blocks, blocks) < hop * .004 ** 2
            if np.any(quiet[1:] & quiet[:-1]):
                continue
            count = max(1, ceil((finish - b) / (.22 * ticks)))
            edges = np.linspace(b / ticks, finish / ticks, count + 1)
            if all(pitch_supported(other, voice, x, y, key) for x, y in zip(edges, edges[1:])):
                edits[a, key] = (key, max(finish, edits.get((a, key), (key, b))[1]))
                break
    if edits:
        rewrite_left(midi, left_track, edits, path)


def crossed_notes(left, melody, protected):
    """Both the Groove vocal line and its gated subintervals are monophonic."""
    ends = [end for _, end, _ in melody]
    changes = {}
    for start, end, key in left:
        if key <= 50 or (start, key) in protected:
            continue
        first = bisect_right(ends, start)
        hits = []
        i = first
        while i < len(melody) and melody[i][0] < end:
            if key > melody[i][2]:
                hits.append(melody[i])
            i += 1
        if hits:
            already_singing = hits[0][0] <= start
            changes[start, end, key] = (min(h[2] for h in hits), hits[0][0], already_singing)
    return changes


def bridge_breaths(notes, ticks):
    notes = list(notes)
    for i in range(1, len(notes)):
        a, b, key = notes[i - 1]
        start, end, next_key = notes[i]
        if 0 < start - b <= .24 * ticks:
            middle = (b + start) // 2
            notes[i - 1] = (a, middle, key)
            notes[i] = (middle, end, next_key)
    return notes


def voice_first(path, activity_provider, protected_bass):
    """Use original ticks and change only competing notes on the accompaniment track."""
    midi = mido.MidiFile(path)
    right = next(t for t in midi.tracks if t.name.startswith("Right Hand"))
    left_track = next(t for t in midi.tracks if t.name.startswith("Left Hand"))
    melody, left = note_spans(right), note_spans(left_track)
    tempo = next(msg.tempo for msg in midi.tracks[0] if msg.type == "set_tempo")
    ticks = midi.ticks_per_beat * 1e6 / tempo
    if not crossed_notes(left, bridge_breaths(melody, ticks), protected_bass):
        return 0
    active = activity_provider()
    if active is None:
        return 0
    runs = [(round(a * ticks / 50), round(b * ticks / 50))
            for a, b in np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)]
    singing = []
    i = 0
    for a, b, key in melody:
        while i < len(runs) and runs[i][1] <= a:
            i += 1
        j = i
        while j < len(runs) and runs[j][0] < b:
            singing.append((max(a, runs[j][0]), min(b, runs[j][1]), key))
            j += 1
    # Within a sung phrase a short consonant/breath should not invite a new high chord.
    targets = crossed_notes(left, bridge_breaths(singing, ticks), protected_bass)
    if not targets:
        return 0
    occupied = defaultdict(list)
    for a, b, key in [*melody, *(n for n in left if n not in targets)]:
        occupied[key].append((a, b))
    edits = {}
    for (a, b, key), (_, entry, singing_at_attack) in targets.items():
        if not singing_at_attack and entry - a >= ceil(.12 * ticks):
            # Reserve the original instrumental pickup before moving any neighbouring notes.
            occupied[key].append((a, entry))
            edits[a, key] = (key, entry)
    for (a, b, key), (ceiling, entry, singing_at_attack) in targets.items():
        if (a, key) in edits:
            continue
        low = key - 12
        replacement = None
        if 45 <= low < ceiling:
            stop = b
            for pitch in (low - 1, low, low + 1):
                for start, end in occupied[pitch]:
                    if end > a - .030 * ticks and start < stop + .030 * ticks:
                        stop = min(stop, start - ceil(.030 * ticks))
            if stop - a >= ceil(.080 * ticks):
                replacement = (low, stop)
        if replacement:
            occupied[replacement[0]].append((a, replacement[1]))
        edits[a, key] = replacement

    rewrite_left(midi, left_track, edits, path)
    return len(edits)


def shade_backing_attacks(path, source, stem_provider, protected_bass, check_cancel=None):
    """Keep low-end rhythm and tone down bright, poorly supported backing attacks."""
    midi = mido.MidiFile(path)
    left_track = next(t for t in midi.tracks if t.name.startswith("Left Hand"))
    left = note_spans(left_track)
    tempo = next(msg.tempo for msg in midi.tracks[0] if msg.type == "set_tempo")
    ticks = midi.ticks_per_beat * 1e6 / tempo
    score = pretty_midi.PrettyMIDI(str(source)).instruments
    drums = sorted(n.start for part in score if part.is_drum for n in part.notes)
    bass_by_key = defaultdict(list)
    for part in score:
        if not part.is_drum and 32 <= part.program <= 39:
            for n in part.notes:
                key = n.pitch
                while key < 28:
                    key += 12
                while key > 50:
                    key -= 12
                bass_by_key[key].append(n.start)
    bass_attacks = sorted({start for lane in bass_by_key.values() for start in lane})
    for lane in bass_by_key.values():
        lane.sort()
    if not bass_attacks:
        return 0

    def near(starts, at, radius):
        return bisect_right(starts, at + radius) - bisect_left(starts, at - radius)

    starts = [a for a, _, _ in left]
    upper = [a for a, _, key in left if key >= 66]
    strengths = {}
    at_tick = 0
    for msg in left_track:
        at_tick += msg.time
        if msg.type == "note_on" and msg.velocity:
            strengths[at_tick, msg.note] = msg.velocity

    candidates = []
    for a, b, key in left:
        seconds = a / ticks
        if (a, key) in protected_bass or near(bass_by_key[key], seconds, .014):
            continue
        cluster = near(starts, a, .035 * ticks) >= 3
        bass_near = near(bass_attacks, seconds, .6)
        accent = (key >= 66 and (b - a) / ticks <= .65 and near(drums, seconds, .048)
                  and (bass_near >= 3 or (bass_near and near(upper, a, .24 * ticks) >= 2)))
        stack = key >= 48 and cluster and bass_near >= 2
        if accent or stack:
            candidates.append((a, key, accent, stack))
    if not candidates:
        return 0
    stems = stem_provider()
    if stems is None:
        return 0
    _, _, other = stems
    width, fft_size = 1920, 8192
    taper = np.hanning(width)
    taper *= 2 / taper.sum()

    @lru_cache(maxsize=48)
    def spectrum(sample):
        clip = other[sample - width // 2:sample + width // 2]
        return np.abs(np.fft.rfft(clip * taper, n=fft_size))

    cuts, velocities = {}, {}
    for a, key, accent, stack in candidates:
        if check_cancel:
            check_cancel()
        sample = round(a / ticks * RATE)
        centers = sample + np.array([-1600, -960, 720, 1360, 2000])
        if centers[0] < width // 2 or centers[-1] + width // 2 > len(other):
            continue
        bins = np.stack([spectrum(int(center)) for center in centers])
        center = 440 * 2 ** ((key - 69) / 12) * fft_size / RATE
        partial = bins[:, round(center) - 2:round(center) + 3].max(axis=1)
        body = np.median(partial[2:])
        rise = partial[2:].max() / max(.0002, partial[:2].max())
        share = body / max(.002, bins[2:, 30:700].max())
        flank = max(bins[2:, round(.93 * center) - 1:round(.93 * center) + 2].max(),
                    bins[2:, round(1.07 * center) - 1:round(1.07 * center) + 2].max())
        prominence = body / max(.0002, flank)
        # A clear, independently rising pitch can still take a turn in the arrangement.
        if rise >= 2.0 and share >= .47 and prominence >= 1.6:
            continue
        if stack and body < .0075 and share < .16 and rise < 1.24 and prominence < .65:
            cuts[a, key] = None
        elif accent and (rise < 1.7 or share < .43 or prominence < 1.25):
            velocities[a, key] = max(22, strengths[a, key] - (12 if share < .45 or prominence < 1.25 else 7))
        elif stack and rise < 1.3:
            velocities[a, key] = max(22, strengths[a, key] - 7)
    if cuts or velocities:
        rewrite_left(midi, left_track, cuts, path, velocities=velocities)
    return len(cuts) + len(velocities)


def rewrite_left(midi, left_track, edits, path, *, velocities=None):
    events = []
    pending = defaultdict(deque)
    tick = 0
    for msg in left_track:
        tick += msg.time
        new_tick = tick
        if msg.type == "note_on" and msg.velocity:
            pending[msg.channel, msg.note].append(tick)
            edit_key = (tick, msg.note)
        elif msg.type in ("note_off", "note_on"):
            edit_key = (pending[msg.channel, msg.note].popleft(), msg.note)
        else:
            events.append((tick, msg))
            continue
        if velocities and msg.type == "note_on" and msg.velocity and edit_key in velocities:
            msg = msg.copy(velocity=velocities[edit_key])
        if edit_key in edits:
            change = edits[edit_key]
            if change is None:
                continue
            if msg.type == "note_off" or not msg.velocity:
                new_tick = change[1]
            msg = msg.copy(note=change[0])
        events.append((new_tick, msg))
    last = 0
    left_track.clear()
    for event_tick, msg in sorted(events, key=lambda event: event[0]):
        left_track.append(msg.copy(time=event_tick - last))
        last = event_tick
    midi.save(path)
