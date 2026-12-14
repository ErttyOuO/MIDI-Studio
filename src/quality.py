"""Acoustic diagnostics, guarded pitch repair, and score timing."""
from collections import defaultdict
from dataclasses import dataclass, replace
from bisect import bisect_left

import numpy as np

from accompaniment import arrange_backing, overlaps
from melody import CHROMA_STEP, Note, describe_key, normalized_columns
from rhythm import SCORE_SNAP, SCORE_STRENGTH, calibrate_vocal, score_grid

WINDOW = 2.0
MIN_SIMILARITY = 0.45
MAX_ATTACKS = 14
MAX_VOICES = 5


@dataclass(frozen=True)
class References:
    vocal: np.ndarray
    backing: np.ndarray
    other: np.ndarray
    scales: np.ndarray
    local_keys: np.ndarray
    vocal_active: np.ndarray
    backing_active: np.ndarray
    duration: float


def bounds(duration):
    return [(float(a), min(float(a) + WINDOW, duration)) for a in np.arange(0, duration, WINDOW)]


def roll_for(notes, count):
    roll = np.zeros((128, count), dtype=bool)
    for note in notes:
        a = max(0, int(np.ceil(note.start / CHROMA_STEP - 1e-8)))
        b = int(np.ceil(note.end / CHROMA_STEP - 1e-8))
        roll[note.pitch, a:b] = True
    return roll


def to_chroma(roll):
    padded = np.pad(roll, ((0, 4), (0, 0)))
    return normalized_columns(padded.reshape(11, 12, roll.shape[1]).sum(axis=0))


def ratio(num, denominator):
    return float(num / denominator) if denominator else None


def similarity(midi, reference, active):
    if not np.any(active):
        return 0.0 if np.any(midi) else None
    target = reference * active
    denominator = np.linalg.norm(midi) * np.linalg.norm(target)
    return float(np.clip(np.sum(midi * target) / denominator, 0, 1)) if denominator else 0.0


def octave_errors(notes):
    errors = set()
    for previous, note, following in zip(notes, notes[1:], notes[2:]):
        if (note.end - note.start < 0.30 and abs(previous.pitch - following.pitch) <= 3
                and (note.pitch - previous.pitch) * (note.pitch - following.pitch) >= 100
                and min(abs(note.pitch - previous.pitch), abs(note.pitch - following.pitch)) >= 10
                and note.start - previous.end <= 0.15 and following.start - note.end <= 0.15):
            errors.add(note)
    return errors


def diagnose(melody, backing, refs):
    n = refs.vocal.shape[1]
    lead_roll, back_roll = roll_for(melody, n), roll_for(backing, n)
    bass_roll = roll_for([note for note in backing if note.kind == "bass"], n).any(axis=0)
    lead_active, back_active = lead_roll.any(axis=0), back_roll.any(axis=0)
    lead_chroma, back_chroma = to_chroma(lead_roll), to_chroma(back_roll)
    vocal_target, backing_target = normalized_columns(refs.vocal), normalized_columns(refs.backing)
    internal = (back_roll[:-1] & back_roll[1:]).any(axis=0)
    crossing = ((lead_roll[:-1] & back_roll[1:]) | (lead_roll[1:] & back_roll[:-1])).any(axis=0)
    notes = lead_roll.astype(np.int8) + back_roll
    scale_counts = (notes * refs.scales[np.arange(128) % 12]).sum(axis=0)
    total_counts = notes.sum(axis=0)
    polyphony = back_roll.sum(axis=0)
    silent = ~refs.vocal_active
    mistakes = octave_errors(melody)
    melody_starts = [note.start for note in melody]
    backing_starts = np.array([note.start for note in backing], dtype=float)
    attacks = np.searchsorted(backing_starts, backing_starts + 1, side="left") - np.arange(len(backing))

    def measure(a, b):
        frames = slice(int(np.ceil(a / CHROMA_STEP - 1e-8)), int(np.ceil(b / CHROMA_STEP - 1e-8)))
        lead = melody[bisect_left(melody_starts, a):bisect_left(melody_starts, b)]
        interval = (backing_starts >= a) & (backing_starts < b)
        return {
            "vocal_similarity": similarity(lead_chroma[:, frames], vocal_target[:, frames], refs.vocal_active[frames]),
            "backing_similarity": similarity(back_chroma[:, frames], backing_target[:, frames], refs.backing_active[frames]),
            "short": ratio(sum(note.end - note.start < 0.08 - 1e-9 for note in lead), len(lead)),
            "octaves": sum(note in mistakes for note in lead),
            "in_key": ratio(scale_counts[frames].sum(), total_counts[frames].sum()),
            "internal": ratio(internal[frames].sum(), back_active[frames].sum()),
            "cross": ratio(crossing[frames].sum(), (lead_active[frames] & back_active[frames]).sum()),
            "attacks": int(np.max(attacks[interval], initial=0)),
            "polyphony": int(np.max(polyphony[frames], initial=0)),
            "bass": ratio((bass_roll[frames] & back_active[frames]).sum(), back_active[frames].sum()),
            "silent": ratio((silent[frames] & lead_active[frames]).sum(), silent[frames].sum()),
        }

    windows = [measure(a, b) for a, b in bounds(refs.duration)]
    whole = measure(0, refs.duration)
    for field in ("vocal_similarity", "backing_similarity"):
        observed = [item[field] for item in windows if item[field] is not None]
        whole[field] = float(np.median(observed)) if observed else None
    return whole, windows


def merge_gaps(notes, limit=0.060):
    merged = []
    for note in notes:
        if merged and merged[-1].pitch == note.pitch and note.start - merged[-1].end <= limit + 1e-9:
            prior = merged[-1]
            merged[-1] = replace(prior, end=max(prior.end, note.end),
                                 confidence=max(prior.confidence, note.confidence))
        else:
            merged.append(note)
    return merged


def support(note, chroma):
    i = max(0, int(note.start / CHROMA_STEP))
    j = max(i + 1, int(np.ceil(note.end / CHROMA_STEP)))
    return float(np.mean(chroma[note.pitch % 12, i:j]))


def improve_melody(notes, refs, *, preserve_attacks=False):
    mistakes = octave_errors(notes)
    vocal_chroma = normalized_columns(refs.vocal)
    repaired = []
    for i, note in enumerate(notes):
        if note in mistakes and (not preserve_attacks or note.confidence < .82):
            neighbor = (notes[i-1].pitch + notes[i+1].pitch) / 2
            pitch = min((note.pitch + offset for offset in (-24, -12, 12, 24)
                         if 45 <= note.pitch + offset <= 89), key=lambda key: abs(key - neighbor), default=note.pitch)
            note = replace(note, pitch=pitch)
        repaired.append(note)
    if not preserve_attacks:
        repaired = merge_gaps(repaired)
    return [note for note in repaired if note.end - note.start >= 0.07 - 1e-9
            or support(note, vocal_chroma) >= 0.24
            or (preserve_attacks and note.confidence >= .85)]


def interval_notes(notes, a, b):
    return [note for note in notes if note.start < b and note.end > a]


def part(note, a, b):
    return replace(note, start=max(note.start, a), end=min(note.end, b))


def choose_parts(before, after, windows, accepted):
    """Keep original attacks when the same note survives across window boundaries."""
    fragments = defaultdict(list)
    for i, (a, b) in enumerate(windows):
        for note in interval_notes(after if i in accepted else before, a, b):
            start, end = max(a, note.start), min(b, note.end)
            pieces = fragments[note]
            if pieces and abs(pieces[-1][1] - start) < 1e-9:
                pieces[-1] = (pieces[-1][0], end)
            else:
                pieces.append((start, end))
    return sorted(replace(note, start=a, end=b) for note, pieces in fragments.items() for a, b in pieces)


def clashing(note, others):
    return any(abs(note.pitch - other.pitch) == 1 and overlaps(note, other) for other in others)


def sparse_chord(a, b, refs, bass, voice):
    i, j = int(a / CHROMA_STEP), int(np.ceil(b / CHROMA_STEP))
    vector = refs.other[:, i:j].mean(axis=1)
    if vector.max(initial=0) < 1e-6:
        return []
    key_weight = np.mean(refs.scales[:, i:j], axis=1)
    order = np.argsort(-(vector * (0.65 + 0.35 * key_weight)))
    blocked = interval_notes(bass + voice, a, b)
    picks = []
    voicing = [60 + int(pc) if pc < 7 else 48 + int(pc) for pc in order]
    for pitch in voicing:
        if vector[pitch % 12] < 0.32 * vector.max():
            continue
        note = Note(a, b, pitch, float(vector[pitch % 12] / vector.max()), "harmony")
        if any(abs(pitch - existing.pitch) <= 1 and overlaps(note, existing) for existing in blocked + picks):
            continue
        picks.append(note)
        if len(picks) == 3:
            break
    return picks if len(picks) >= 2 else []


def improve_backing(backing, melody, first, refs):
    windows = bounds(refs.duration)
    other = normalized_columns(refs.other)
    proposal = list(backing)
    for a, b in windows:
        idx = int(a / WINDOW)
        stats = first[idx]
        if ((stats["internal"] or 0) <= 0.03 and (stats["cross"] or 0) <= 0.02
                and stats["attacks"] <= MAX_ATTACKS and stats["polyphony"] <= MAX_VOICES):
            continue
        current = [part(note, a, b) for note in interval_notes(backing, a, b)]
        bass = [note for note in current if note.kind == "bass"]
        voice = interval_notes(melody, a, b)
        harmony = []
        ranked = sorted((note for note in current if note.kind != "bass"),
                        key=lambda note: -(note.confidence + support(note, other)))
        for note in ranked:
            if clashing(note, bass + voice + harmony):
                continue
            if stats["attacks"] > MAX_ATTACKS and any(
                sum(candidate.start <= event.start < candidate.start + 1 for event in bass + harmony + [note])
                > MAX_ATTACKS for candidate in bass + harmony + [note] if abs(candidate.start - note.start) < 1
            ):
                continue
            harmony.append(note)
        proposal = replace_window(proposal, a, b, bass + harmony)

    proposal = arrange_backing(proposal, melody)
    _, provisional = diagnose(melody, proposal, refs)
    for (a, b), stats in zip(windows, provisional):
        score = stats["backing_similarity"]
        if score is None or score >= MIN_SIMILARITY:
            continue
        bass = [part(note, a, b) for note in interval_notes(proposal, a, b) if note.kind == "bass"]
        chord = sparse_chord(a, b, refs, bass, melody)
        if chord:
            proposal = replace_window(proposal, a, b, bass + chord)
    return arrange_backing(proposal, melody)


def replace_window(notes, start, end, replacement):
    pieces = []
    for note in notes:
        if note.end <= start or note.start >= end:
            pieces.append(note)
        else:
            if note.start < start:
                pieces.append(replace(note, end=start))
            if note.end > end:
                pieces.append(replace(note, start=end))
    return sorted(pieces + replacement)


def accept_change(before, after):
    scores = []
    for field in ("vocal_similarity", "backing_similarity"):
        old, new = before[field], after[field]
        if old is not None and new is None:
            return False
        scores.append((new or 0) - (old or 0))
    if min(scores) < -0.02 - 1e-8:
        return False
    improvement = [(before[key] or 0) - (after[key] or 0) for key in ("internal", "cross", "short")]
    return max(scores + improvement) >= 0.01 - 1e-8


def refine(melody, backing, refs):
    first, baseline = diagnose(melody, backing, refs)
    new_melody = improve_melody(melody, refs)
    new_backing = improve_backing(backing, new_melody, baseline, refs)
    second, candidate = diagnose(new_melody, new_backing, refs)
    windows = bounds(refs.duration)
    accepted = {i for i, (a, b) in enumerate(zip(baseline, candidate)) if accept_change(a, b)}
    while True:
        result_melody = choose_parts(melody, new_melody, windows, accepted)
        result_backing = choose_parts(backing, new_backing, windows, accepted)
        final, committed = diagnose(result_melody, result_backing, refs)
        # Joining adjacent windows can change note-attack statistics. Only roll back here.
        rejected = {i for i in accepted if not accept_change(baseline[i], committed[i])}
        if not rejected:
            return (result_melody, result_backing, (first, second, final),
                    (baseline, candidate, committed), accepted, (new_melody, new_backing))
        accepted.difference_update(rejected)


def score_lane(notes, starts, slots, selected, shared, grid, *, legato=False):
    """Fit one pitch lane, or the whole monophonic vocal, without overlapping its notes."""
    whole_steps = {i for i, slot in enumerate(slots) if selected[i] and slot in shared}
    for i, (a, b) in enumerate(zip(slots, slots[1:])):
        if selected[i] and selected[i + 1] and (b == a or b == a + 1):
            whole_steps.update((i, i + 1))

    finished = []
    for i, (note, start, slot, snap) in enumerate(zip(notes, starts, slots, selected)):
        target, step = grid.times[slot], grid.steps[slot]
        end = grid.times[grid.locate(note.end)]
        if snap:
            start += SCORE_STRENGTH * (target - start)
            if i in whole_steps or end <= target + step + 1e-8:
                start = target
        if finished:
            prior, prior_step = finished[-1]
            if abs(start - prior.start) < 1e-8 and note.pitch == prior.pitch:
                end = max(end, prior.end)
                finished[-1] = (replace(prior, end=end, confidence=max(prior.confidence, note.confidence)),
                                prior_step)
                continue
            earliest = prior.start + prior_step
            if start < earliest - 1e-8:
                slot = min(len(grid.times) - 1, np.searchsorted(grid.times, earliest - 1e-8))
                start, step = grid.times[slot], grid.steps[slot]
                # An unusually dense final run can extend beyond the last analysis block.
                if start < earliest - 1e-8:
                    start += np.ceil((earliest - start - 1e-8) / step) * step
            if prior.end > start or (legato and start - prior.end <= 0.75 * prior_step + 1e-8):
                finished[-1] = (replace(prior, end=start), prior_step)

        minimum = start + step
        if end < minimum - 1e-8:
            j = np.searchsorted(grid.times, minimum - 1e-8)
            end = grid.times[j] if j < len(grid.times) else minimum
        finished.append((replace(note, start=start, end=end), step))
    return finished


def score_pass(melody, backing, rhythm, duration):
    vocal_starts, lag, applied, matches = calibrate_vocal([note.start for note in melody], rhythm)
    backing_starts = np.array([note.start for note in backing])
    grid = score_grid(rhythm, np.unique(np.r_[vocal_starts, backing_starts]), duration)

    def label(starts):
        slots = grid.locate(starts)
        eligible = np.abs(grid.times[slots] - starts) <= SCORE_SNAP * grid.steps[slots] + 1e-8
        return slots, eligible

    lead_slots, lead_eligible = label(vocal_starts)
    back_slots, back_eligible = label(backing_starts)
    shared = set(lead_slots[lead_eligible]) & set(back_slots[back_eligible])
    lanes = defaultdict(list)
    for i, note in enumerate(backing):
        lanes[note.pitch].append(i)

    def fit(pinned):
        lead = [note for note, _ in score_lane(melody, vocal_starts, lead_slots, lead_eligible,
                                               pinned, grid, legato=True)]
        accompaniment = []
        for indices in lanes.values():
            accompaniment.extend(score_lane([backing[i] for i in indices], backing_starts[indices],
                                            back_slots[indices], back_eligible[indices], pinned, grid))
        return lead, accompaniment

    lead, timed = fit(shared)
    # A repeated attack may be advanced to the following subdivision and join the other hand.
    def occupied(notes):
        slots, eligible = label(np.array([note.start for note in notes]))
        return set(slots[eligible])

    new_shared = occupied(lead) & occupied(note for note, _ in timed)
    if new_shared - shared:
        lead, timed = fit(shared | new_shared)
    minimums = {(note.start, note.pitch): step for note, step in timed}
    accompaniment = arrange_backing([note for note, _ in timed], lead)
    # A polyphony-limit cut must not leave a sub-step grace fragment.
    accompaniment = [note for note in accompaniment
                     if note.end - note.start >= minimums[note.start, note.pitch] - 1e-8]
    return sorted(lead), accompaniment, grid, (lag, applied, matches)


def timing_metrics(melody, backing, grid, rhythm):
    def starts_by_slot(notes):
        starts = np.array([note.start for note in notes])
        slots = grid.locate(starts)
        nearby = np.abs(starts - grid.times[slots]) <= SCORE_SNAP * grid.steps[slots] + 1e-8
        hits = defaultdict(list)
        for slot, start in zip(slots[nearby], starts[nearby]):
            hits[slot].append(start)
        return starts, slots, hits

    lead, lead_slots, right = starts_by_slot(melody)
    back, back_slots, left = starts_by_slot(backing)
    residuals = np.abs(np.r_[lead, back] - grid.times[np.r_[lead_slots, back_slots]])
    # Measure the onset closest to each claimed shared point and read it on the MIDI tick clock.
    differences = []
    for slot in right.keys() & left.keys():
        target = grid.times[slot]
        pair = [min(hand[slot], key=lambda onset: abs(onset - target)) for hand in (right, left)]
        ticks = np.rint((np.asarray(pair) - rhythm.origin) / rhythm.period * 480)
        differences.append(abs(ticks[0] - ticks[1]) * rhythm.period / 480)
    return {
        "grid_ms": float(np.median(residuals)) * 1000 if residuals.size else None,
        "sync_ms": float(np.median(differences)) * 1000 if differences else None,
        "max_sync_ms": max(differences) * 1000 if differences else None,
        "shared_ticks": len(differences),
        "exact_ticks": sum(difference == 0 for difference in differences),
    }
