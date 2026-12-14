"""Check suspicious piano attacks against each channel of the cached source."""
from bisect import bisect_left, bisect_right
from functools import lru_cache

import numpy as np

from separation import RATE


ATTACK_WINDOW = 1536
ATTACK_HOP = 128
FFT_SIZE = 8192
ATTACK_HANN = np.hanning(ATTACK_WINDOW)
PHASE_WINDOW = 896
PHASE_HANN = np.hanning(PHASE_WINDOW)
PHASE_CENTERS = np.arange(-4, 3) * (RATE // 50)
PHASE_TIMES = (PHASE_CENTERS[:, None] + np.arange(-PHASE_WINDOW // 2, PHASE_WINDOW // 2)) / RATE
HARMONIC_INTERVALS = {12, 19, 24, 28, 31, 36}
ROOM_CONTEXT = 2.1


def _frequency(pitch):
    return 440 * 2 ** ((pitch - 69) / 12)


def _has_phase_attack(audio, sample, pitch):
    """Protect soft strikes that change the phase of an already sounding key."""
    centers = sample + PHASE_CENTERS
    if centers[0] < PHASE_WINDOW // 2 or centers[-1] + PHASE_WINDOW // 2 > len(audio):
        return False
    frames = np.stack([audio[i - PHASE_WINDOW // 2:i + PHASE_WINDOW // 2] * PHASE_HANN[:, None]
                       for i in centers])
    prior = abs(np.fft.rfft(np.concatenate(frames[1:3]), FFT_SIZE, axis=0))
    for channel in range(audio.shape[1]):
        renewed = 0
        for harmonic in range(1, 7):
            expected = _frequency(pitch) * harmonic * FFT_SIZE / RATE
            low = max(5, round(.975 * expected))
            high = min(len(prior) - 5, round(1.025 * expected) + 1)
            if high <= low:
                break
            peak = low + int(np.argmax(prior[low:high, channel]))
            background = max(prior[max(0, peak - 10), channel],
                             prior[min(len(prior) - 1, peak + 10), channel])
            if prior[peak, channel] < max(.10, 2 * background):
                continue
            phase = np.exp(-2j * np.pi * (peak * RATE / FFT_SIZE) * PHASE_TIMES)
            envelope = np.sum(frames[:, :, channel] * phase, axis=1)
            changes = envelope[1:4] / (envelope[:3] + 1e-8)
            gain = np.clip(np.median(abs(changes)), .50, 1.23)
            angle = np.angle(np.sum(changes / np.maximum(abs(changes), 1e-6)))
            step = gain * np.exp(1j * angle)
            scale = max(np.median(abs(envelope[1:4])), .08)
            baseline = np.max(abs(envelope[2:4] - envelope[1:3] * step)) / scale
            departure = min(abs(envelope[k] - envelope[3] * step ** (k - 3)) for k in (5, 6)) / scale
            if baseline < .18 and departure > .30:
                renewed += 1
                if renewed >= 2:
                    return True
    return False


def attack_evidence(audio, origin):
    @lru_cache(maxsize=128)
    def spectrum(frame):
        sample = frame * ATTACK_HOP
        window = audio[sample - ATTACK_WINDOW // 2:sample + ATTACK_WINDOW // 2]
        return abs(np.fft.rfft(window.T * ATTACK_HANN, FFT_SIZE))

    @lru_cache(maxsize=None)
    def evidence(onset, pitch):
        frame = round((onset - origin) * RATE / ATTACK_HOP)
        if ((frame - 14) * ATTACK_HOP < ATTACK_WINDOW // 2
                or (frame + 14) * ATTACK_HOP + ATTACK_WINDOW // 2 > len(audio)):
            return None
        spectra = np.stack([spectrum(i) for i in range(frame - 14, frame + 15)])
        before = np.median(spectra[3:9], axis=0)
        after = np.median(spectra[15:20], axis=0)
        rise = np.zeros((audio.shape[1], 6))
        tonal = np.zeros_like(rise, dtype=bool)
        prior_fundamental = False
        for harmonic in range(1, 7):
            center = _frequency(pitch) * harmonic * FFT_SIZE / RATE
            half = max(3, round(.023 * center))
            low = max(2, round(center) - half)
            high = min(after.shape[1] - 1, round(center) + half + 1)
            if high <= low:
                break
            for channel in range(audio.shape[1]):
                peak = low + int(np.argmax(after[channel, low:high]))
                spread = max(10, round(peak * .035))
                floor = max(after[channel, max(0, peak - spread)],
                            after[channel, min(peak + spread, after.shape[1] - 1)], .03)
                level = after[channel, peak]
                if level < max(.12, 2 * floor):
                    continue
                tonal[channel, harmonic - 1] = True
                levels = 20 * np.log10(np.maximum(spectra[:, channel, peak], .02))
                rise[channel, harmonic - 1] = np.max(levels[13:21] - levels[8:16])
                if harmonic == 1 and before[channel, peak] >= .6 * level:
                    prior_fundamental = True
        direct = (rise[:, 0] >= 6).any() or ((rise[:, 1:] >= 5.5).sum(axis=1) >= 2).any()
        return direct, tonal, prior_fundamental, rise

    return evidence


@lru_cache(maxsize=88)
def _key_filters(pitch):
    hz = _frequency(pitch)
    length = int(np.clip(28 * RATE / hz, 550, 1720))
    index = np.arange(length) - length // 2
    harmonics = np.arange(1, min(6, int(.47 * RATE / hz)) + 1)
    frequencies = hz * harmonics
    # Also listen just above each upper partial for stretched piano strings.
    frequencies = np.stack((frequencies, frequencies * (1 + .00048 * harmonics**2)))
    filters = np.hanning(length) * np.exp(-2j * np.pi * frequencies[..., None] * index / RATE)
    return index, filters


def _held_key_tail(audio, sample, pitch):
    """Look for a sustained pitch through the attack, in a narrow band on each channel."""
    index, filters = _key_filters(pitch)
    centers = sample + np.arange(-6, 5) * (RATE // 50)
    if centers[0] + index[0] < 0 or centers[-1] + index[-1] >= len(audio):
        return False
    frames = audio[centers[:, None] + index]
    energy = abs(np.einsum('tlc,fhl->tfhc', frames, filters))
    # Energy can move between stereo channels as the strings beat under the pedal.
    # Sum power (without phase cancellation) before testing for a second attack.
    level = np.linalg.norm(energy, axis=-1).max(axis=1)
    fundamental = level[:, 0]
    pre = np.median(fundamental[:5])
    if pre < .15:
        return False
    # A fresh attack must survive a local comparison, even underneath a loud pedal tail.
    db = 20 * np.log10(np.maximum(level, .015))
    rises = db[6:10] - np.minimum(db[4:8], db[5:9])
    if (rises[:, 0] >= 4).any():
        return False
    upper = (rises[:, 1:] >= 3.4) & (level[6:10, 1:] >= np.maximum(.06, .035 * pre))
    if (upper.sum(axis=1) >= 2).any():
        return False
    return np.median(fundamental[6:10]) <= .94 * pre


def fading_release(audio, sample, pitch):
    """Require a clear decay of a ringing key on both channels across pedal lift."""
    if audio.ndim != 2 or audio.shape[1] != 2 or sample < 3200 or sample + 4288 > len(audio):
        return False
    # 128 ms Hann frames at 16 kHz. Examine each partial separately to avoid
    # treating another hand's chord as a fresh strike of this key.
    frames = np.stack([audio[sample+i:sample+i+2048]
                       for i in (-3200, -2400, -960, -320, 320, 960, 1600, 2240)])
    phase = -2j * np.pi * _frequency(pitch) * np.arange(2048) / RATE
    filters = np.exp(np.arange(1, 4)[:, None] * phase) * np.hanning(2048) / 512
    levels = 20 * np.log10(np.maximum(abs(filters @ frames), 1e-10))
    prior = levels[:2].max(axis=0)
    attack = levels[2:4].max(axis=0) - prior
    after = levels[4:].max(axis=0) - prior
    return (np.all(prior > -50) and np.all(attack < 2)
            and np.all(after < np.array([[-5.], [-1.], [-4.]]))
            and not _has_phase_attack(audio, sample, pitch))


def discard_release_echoes(notes, pedals, audio, *, origin, start, end):
    """Remove only weak same-key repeats at pedal release, leaving the first key intact."""
    lifts = sorted(b for _, b in pedals)
    previous = {}
    keep = []
    for note in sorted(notes):
        t, _, key, velocity = note
        parent = previous.get(key)
        previous[key] = note
        if (parent and start <= t < end and 60 <= key <= 79
                and .30 <= t - parent[0] <= 1.2 and -.001 <= t - parent[1] <= .03
                and velocity <= .75 * parent[3] and velocity <= 55
                and bisect_left(lifts, t - .10) < bisect_right(lifts, t + .04)
                and fading_release(audio, round((t - origin) * RATE), key)):
            continue
        keep.append(note)
    return keep if len(keep) != len(notes) else notes


def refine_articulation(notes, audio, *, origin, start, end):
    """Treat microscopic false notes and weak same-key tail splits independently."""
    evidence = attack_evidence(audio, origin)
    notes = sorted(notes)
    times = [note[0] for note in notes]
    fragments = set()
    candidates = [note for note in notes if start <= note[0] < end
                  and .024 < note[1] - note[0] <= .15 and note[2] >= 55 and note[3] <= 55]
    if candidates:
        from piano_room import remove_room_notes

        local = [[a - origin, b - origin, key, velocity] for a, b, key, velocity in notes if origin <= a < end]
        retained_mono = set(map(tuple, remove_room_notes(local, audio.mean(axis=1))))
        suspects = {(a, b, key, velocity) for a, b, key, velocity in candidates
                    if (a - origin, b - origin, key, velocity) not in retained_mono}
        if suspects:
            screened = review_attacks(notes, audio, origin=origin, start=start, end=end, room_candidates=suspects)
            fragments = suspects.difference(map(tuple, screened))
    retained = []
    by_key = {}
    discarded = joined = 0
    for note in notes:
        onset, release, pitch, velocity = note
        previous = by_key.get(pitch)
        quick_neighbours = notes[bisect_left(times, onset - .090):bisect_right(times, onset + .090)]
        melodic_turn = (pitch >= 60 and release - onset >= .055
                        and any(1 <= abs(other - pitch) <= 4 and b - a >= .055
                                and .018 <= abs(a - onset) for a, b, other, _ in quick_neighbours))
        if tuple(note) in fragments and not melodic_turn:
            discarded += 1
            continue
        fragment = release - onset <= .024
        tail = (not melodic_turn and previous is not None and previous[0] >= start
                and previous[1] - previous[0] >= .18
                and -.001 <= onset - previous[1] <= .045 and velocity <= previous[3] - 17
                and velocity <= .80 * previous[3])
        # A weak split of a held key can coincide with an unrelated moving chord.
        # Check pitch-specific stereo energy and protect a phase reset on either channel.
        if (start <= onset < end and previous is not None
                and .085 <= onset - previous[0] <= 1.8 and -.001 <= onset - previous[1] <= .026
                and velocity <= .76 * previous[3] and pitch >= 48
                and _held_key_tail(audio, round((onset - origin) * RATE), pitch)
                and not _has_phase_attack(audio, round((onset - origin) * RATE), pitch)):
            previous[1] = max(previous[1], release)
            joined += 1
            continue
        info = evidence(onset, pitch) if start <= onset < end and (fragment or tail) else None
        if info is not None:
            _, tonal, prior, rise = info
            independent = (rise >= 5.5) & tonal
            partials = np.arange(1, 7)
            if fragment:
                neighbours = notes[bisect_left(times, onset - .050):bisect_right(times, onset + .045)]
                for a, b, other, _ in neighbours:
                    if other == pitch or b - a < .085:
                        continue
                    ratio = _frequency(pitch) / _frequency(other) * partials
                    harmonics = np.rint(ratio)
                    independent &= ~((harmonics >= 1) & (harmonics <= 12)
                                     & (abs(ratio - harmonics) <= .022 * harmonics))
                octave_above = any(other - pitch == 12 and b - a >= .085 for a, b, other, _ in neighbours)
                supported = ((independent[:, 0].any() and not octave_above)
                             or (independent.sum(axis=1) >= 2).any())
                if not supported and not _has_phase_attack(audio, round((onset - origin) * RATE), pitch):
                    discarded += 1
                    continue
            elif (tonal[:, 0].any() and (prior or rise[:, 0].max() < 5)
                  and rise[:, 0].max() < 8.5 and (independent[:, 1:].sum(axis=1) < 2).all()
                  and not _has_phase_attack(audio, round((onset - origin) * RATE), pitch)):
                previous[1] = max(previous[1], release)
                joined += 1
                continue
        by_key[pitch] = saved = list(note)
        retained.append(saved)
    return retained, discarded, joined


def review_attacks(notes, audio, *, origin, start, end, room_candidates=None):
    """Remove supported echo candidates within the edit bounds, preserving other events."""
    room = room_candidates is not None
    evidence = attack_evidence(audio, origin)

    def has_attack(parent):
        support = evidence(parent[0], parent[2])
        return support is not None and support[0]

    nearby = sorted(((note, index) for index, note in enumerate(notes)
                     if start - (ROOM_CONTEXT if room else .80) <= note[0] <= end + .05),
                    key=lambda entry: entry[0][0])
    times = [note[0] for note, _ in nearby]
    removed = set()
    for note, index in nearby:
        onset, release, pitch, velocity = note
        short = release - onset <= .035
        legacy_candidate = room and tuple(note) in room_candidates
        if not start <= onset < end or (pitch < (48 if room and short else 55) and not legacy_candidate):
            continue
        left = bisect_left(times, onset - (1.90 if room else .62))
        right = bisect_right(times, onset + .045)
        context = nearby[left:right]
        repeats = [parent for parent, i in context
                   if i not in removed and parent[2] == pitch and parent[3] >= max(64, velocity + 18)
                   and (.22 <= onset - parent[0] <= .62
                        or room and velocity <= 54 and .085 <= onset - parent[0] <= 1.85)]
        extended_shadow = room and velocity <= 45
        possible_parents = [parent for parent, i in context
                            if i not in removed and pitch - parent[2] in HARMONIC_INTERVALS
                            and .055 <= onset - parent[0] <= (1.50 if extended_shadow else .55)
                            and parent[1] >= onset - (.28 if extended_shadow else .025)]
        chord_neighbors = [parent for parent, i in context
                           if i != index and i not in removed and parent[2] != pitch
                           and abs(onset - parent[0]) <= (.030 if room and not short else .045)
                           and parent[3] >= max(66 if room and not short else 0,
                                                velocity + (13 if room and not short else 5))]
        block = velocity <= 70 and short and chord_neighbors
        chord_shadow = room and pitch >= 60 and velocity <= 66 and chord_neighbors
        if not (legacy_candidate or repeats or (velocity <= 56 and possible_parents) or block or chord_shadow):
            continue
        info = evidence(onset, pitch)
        if info is None:
            continue
        direct, tonal, prior_fundamental, rise = info

        shared_partial = False
        if room and (block or chord_shadow) and not tonal[:, 0].any():
            shares = np.zeros(6, dtype=bool)
            for parent in filter(has_attack, chord_neighbors):
                relative = _frequency(pitch) / _frequency(parent[2]) * np.arange(1, 7)
                harmonic = np.rint(relative)
                shares |= (harmonic >= 1) & (harmonic <= 8) & (abs(relative - harmonic) <= .022 * harmonic)
            matching = ((rise >= 5.5) & shares).any(axis=1)
            # A simultaneous chord tone should have its own fundamental or
            # some independent partial. For sustained notes require agreement
            # between channels before assigning all the activity to the chord.
            shared_partial = not ((rise >= 4.5) & ~shares).any() and (matching.any() if short else matching.all())
        if direct and not shared_partial:
            continue

        echo = tonal[:, 0].any() and any(
            (prior_fundamental or .22 <= onset - parent[0] <= .62) and has_attack(parent)
            for parent in repeats
        )
        shadow = velocity <= 56 and prior_fundamental and any(map(has_attack, possible_parents))
        fragment = block and not tonal[:, 0].any() and any(map(has_attack, chord_neighbors))
        if (legacy_candidate or echo or shadow or fragment or shared_partial) and not _has_phase_attack(
                audio, round((onset - origin) * RATE), pitch):
            removed.add(index)
    return [note for index, note in enumerate(notes) if index not in removed] if removed else notes


def edit_piano_touch(notes, audio, *, origin, start, end):
    """Check the dynamics of confirmed strikes and short octave shadows in a selected range."""
    from collections import defaultdict
    from itertools import pairwise

    by_key = defaultdict(list)
    for i, note in enumerate(notes):
        if start - 6. <= note[0] < end:
            by_key[note[2]].append(i)
    for indexes in by_key.values():
        indexes.sort(key=lambda i: notes[i][0])
    # A sounding lower key can supply a false fundamental for a higher note.
    sounding = defaultdict(list)
    for onset, release, key, _ in notes:
        if onset < end + .08 and release > start - 6.05:
            sounding[key].append((onset, release))

    @lru_cache(maxsize=None)
    def profile(i):
        onset, _, key, _ = notes[i]
        offsets, filters = _key_filters(key)
        positions = np.rint((onset - origin + np.array([-.120, -.096, -.072, .036, .052, .068])) * RATE).astype(int)
        if positions[0] + offsets[0] < 0 or positions[-1] + offsets[-1] >= len(audio):
            return None
        samples = audio[positions[:, None] + offsets]
        levels = abs(np.einsum("tlc,fhl->tfhc", samples, filters)).max(axis=1)
        before, after = np.median(levels[:3], axis=0), np.median(levels[3:], axis=0)
        if (after[0] < .15).any() or (after[0] < 2 * before[0]).any():
            return None
        level = 20 * np.log10(np.linalg.norm(after[:2]))
        shape = 20 * np.log10(np.maximum(1e-5, after / after[0]))
        return level, shape

    def unmasked(i):
        onset, _, key, _ = notes[i]
        return not any(a < onset + .075 and b > onset - .025
                       for interval in HARMONIC_INTERVALS for a, b in sounding[key - interval])

    removed = set()
    for key, indexes in by_key.items():
        if key < 72 or key - 12 not in by_key:
            continue
        lower = by_key[key - 12]
        starts = [notes[i][0] for i in lower]
        for i in indexes:
            onset, release, _, velocity = notes[i]
            if not (start <= onset < release <= end and .035 <= release - onset <= .125):
                continue
            first = bisect_left(starts, onset - .018)
            matches = lower[first:bisect_right(starts, onset + .018)]
            if len(matches) != 1:
                continue
            parent = matches[0]
            a, b, _, strength = notes[parent]
            if b - max(a, release) < .09 or velocity > strength + 6 or not unmasked(parent):
                continue
            fingerprint = profile(parent)
            if fingerprint is None or len(fingerprint[1]) < 6:
                continue
            references = []
            for j in lower[:first]:
                previous = notes[j][0]
                if not (onset - 6. <= previous <= onset - .14 and notes[j][1] - previous >= .18):
                    continue
                if any(a < previous + .09 and b > previous - .05 for a, b in sounding[key]):
                    continue
                if unmasked(j) and (reference := profile(j)) is not None:
                    references.append(reference)
            if len(references) < 2:
                continue
            level, shape = fingerprint
            similar = [prior for prior_level, prior in references if abs(level - prior_level) <= 7.]
            if len(similar) < 2:
                continue
            # Compare the two strongest octave partials against this recording's
            # nearby un-doubled strikes. Require agreement on both channels.
            same_band = np.stack([prior[[1, 3]] for prior in similar])
            candidate = shape[[1, 3]]
            if ((np.ptp(same_band, axis=0) <= 4.).all()
                    and (candidate <= same_band.max(axis=0) + 2.4).all()
                    and (candidate >= same_band.min(axis=0) - 3.).all()
                    and (shape[5] <= -49.).all()
                    and not _has_phase_attack(audio, round((onset - origin) * RATE), key)):
                removed.add(i)

    velocity_updates = {}
    for key, indexes in by_key.items():
        if key < 60:
            continue
        # A three-strike reference lets us retain the loudest recorded accent
        # while making a softer stroke quieter. Keep bass accents and fast ornaments.
        selected = [i for i in indexes if start <= notes[i][0] < end]
        boundaries = [0, *(j for j, (a, b) in enumerate(pairwise(selected), 1)
                          if not .18 <= notes[b][0] - notes[a][0] <= .78), len(selected)]
        for first, last in pairwise(boundaries):
            group = selected[first:last]
            if len(group) < 3 or any(i in removed or notes[i][1] - notes[i][0] < .22
                                     or not unmasked(i) or profile(i) is None for i in group):
                continue
            anchor = max(group, key=lambda i: profile(i)[0])
            anchor_level, _ = profile(anchor)
            for i in group:
                level, _ = profile(i)
                difference = anchor_level - level
                if .65 <= difference <= 6.:
                    velocity = notes[i][3]
                    target = max(1, notes[anchor][3] - min(8, round(3 * difference)))
                    if 2 <= velocity - target <= 8:
                        velocity_updates[i] = target

    if not removed and not velocity_updates:
        return notes, 0, 0
    revised = [[*note[:3], velocity_updates[i]] if i in velocity_updates else note
               for i, note in enumerate(notes) if i not in removed]
    return revised, len(velocity_updates), len(removed)
