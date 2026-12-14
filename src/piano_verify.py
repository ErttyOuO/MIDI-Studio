"""Conservative checks of solo-piano events against the recording, in seconds."""
from bisect import bisect_left
from itertools import pairwise

import numpy as np

from separation import RATE


def _run_attacks(audio, origin, phrase):
    """Separate neighbouring fundamentals and time their first sustained rises."""
    early = phrase[2]
    centers = round((early[0] - origin - .062) * RATE) + np.arange(112) * (RATE // 1000)
    times = origin + centers / RATE
    estimates = []
    keys = np.array([n[2] for n in phrase])
    frequencies = 440 * 2 ** ((keys - 69) / 12)
    for length in (384, 512):
        samples = np.arange(length) - length // 2
        if centers[0] + samples[0] < 0 or centers[-1] + samples[-1] >= len(audio):
            return None
        weight = np.sqrt(np.hanning(length))
        phase = samples[:, None] * frequencies * (2 * np.pi / RATE)
        basis = np.column_stack([np.sin(phase), np.cos(phase)])
        # Joint fitting prevents a loud neighbouring string filling the key's band.
        filters = np.linalg.pinv(basis * weight[:, None]) * weight
        frames = audio[centers[:, None] + samples]
        coeff = np.einsum("kw,twc->tkc", filters, frames)
        levels = np.hypot(*np.split(coeff, 2, axis=1))
        attacks = []
        for lane in (2, 3):
            env = levels[:, lane, :]
            floor = np.quantile(env[times < early[0] - .030], .70, axis=0)
            peak = np.quantile(env[times >= early[0]], .90, axis=0)
            if np.any(peak < np.maximum(.003, 3 * floor)):
                return None
            high = env > floor + .18 * (peak - floor)
            sustained = np.lib.stride_tricks.sliding_window_view(high, 14, axis=0).all(axis=-1)
            if not sustained.any(axis=0).all():
                return None
            indexes = sustained.argmax(axis=0)
            if min(indexes) < 12:
                return None
            attacks.append(times[indexes])
        estimates.append(attacks)
    estimates = np.array(estimates)
    # Both window lengths and both channels must independently reverse the order.
    if (np.max(np.abs(estimates[0] - estimates[1])) > .006
            or np.min(estimates[:, 0] - estimates[:, 1]) < .007):
        return None
    return estimates


def _isolated_key(audio, sample, key):
    """A semitone substitution needs one newly sounding harmonic series on both channels."""
    n = 1536
    offsets = np.arange(n) - n // 2
    centers = sample + np.array([-1040, 1024, 2560])
    if centers[0] + offsets[0] < 0 or centers[-1] + offsets[-1] >= len(audio):
        return key
    size = 8192
    frames = audio[centers[:, None] + offsets] * np.hanning(n)[None, :, None]
    level = np.abs(np.fft.rfft(frames, n=size, axis=1))
    freq = np.fft.rfftfreq(size, 1 / RATE)
    # A strong second partial or a simultaneous bass must not stand in for the key.
    band = (freq >= 60) & (freq <= 4500)
    peaks = freq[band][level[1:, band].argmax(axis=1)]
    midi = 69 + 12 * np.log2(peaks / 440)
    candidate = int(round(float(midi[0, 0])))
    if abs(key - candidate) != 1 or np.max(np.abs(midi - candidate)) > .20:
        return key
    hz = 440 * 2 ** ((candidate - 69) / 12)
    harmonics = np.maximum(1, np.rint(freq / hz))
    outside = band & (abs(freq - harmonics * hz) > np.maximum(25., .017 * harmonics * hz))
    fundamental = level[1:, band].max(axis=1)
    if np.any(fundamental < 1.) or np.any(level[1:, outside].max(axis=1) > .16 * fundamental):
        return key
    supported = 0
    for harmonic in (1, 2, 3, 4):
        around = abs(freq - harmonic * hz) < max(18., .028 * harmonic * hz)
        partial = level[:, around]
        after = partial[1:].max(axis=1)
        detuning = 1200 * np.log2(freq[around][partial[1:].argmax(axis=1)] / (harmonic * hz))
        if (np.all(abs(detuning) <= 22) and np.all(after >= .045 * fundamental)
                and np.all(after >= 4 * partial[0].max(axis=0))):
            supported += 1
        elif harmonic == 1:
            return key
    if supported < 2:
        return key
    # Adjacent soft keys can fall inside the same FFT lobe. Fit both pitches
    # jointly before declaring the model's key absent from this recording.
    old_hz = 440 * 2 ** ((key - 69) / 12)
    new_hz = float(np.median(peaks))
    phase = offsets[:, None] * np.array([old_hz, new_hz]) * (2 * np.pi / RATE)
    window = np.hanning(n)
    design = window[:, None] * np.column_stack([np.sin(phase), np.cos(phase)])
    coeff = np.einsum("kw,twc->tkc", np.linalg.pinv(design), frames[1:])
    amplitude = np.hypot(*np.split(coeff, 2, axis=1))
    if np.any(amplitude[:, 0] > .08 * amplitude[:, 1]):
        return key
    return candidate


def _sustain_key(audio, sample, key, duration):
    """Revisit an exposed long note using three stereo windows after the attack."""
    if duration < .30 or sample < 2048 or sample + 4480 > len(audio):
        return key
    offsets = np.arange(2048) - 1024
    centers = sample + np.array([-1024, 1280, 2416, 3456])
    window = np.hanning(2048)
    frames = audio[centers[:, None] + offsets] * window[None, :, None]
    spectrum = np.abs(np.fft.rfft(frames, n=8192, axis=1))
    freq = np.fft.rfftfreq(8192, 1 / RATE)
    band = (freq >= 40) & (freq <= 5000)
    peak = spectrum[1:, band].max(axis=1)
    if peak.min() < .6:
        return key
    candidates = []
    for candidate in (key - 1, key + 1):
        if not 60 <= candidate <= 88:
            continue
        hz = 440 * 2 ** ((candidate - 69) / 12)
        bins = abs(freq - hz) < .026 * hz
        fundamental = freq[bins][spectrum[1:, bins].argmax(axis=1)]
        if np.max(abs(1200 * np.log2(fundamental / hz))) > 18:
            continue
        # Piano strings can produce slightly sharp upper partials. Estimate the
        # stretch from stable peaks in this note before testing spectral purity.
        tuned = float(np.median(fundamental))
        stretch = []
        for harmonic in range(2, 7):
            center = tuned * harmonic
            bins = abs(freq - center) < .026 * center
            partial = spectrum[1:, bins]
            if np.any(partial.max(axis=1) < .04 * peak):
                continue
            measured = freq[bins][partial.argmax(axis=1)]
            if np.ptp(1200 * np.log2(measured / center)) < 12:
                stretch.append(((np.median(measured) / center) ** 2 - 1) / (harmonic ** 2 - 1))
        stiffness = np.clip(np.median(stretch), 0, .0006) if len(stretch) >= 2 else 0.
        multiples = np.maximum(1, np.rint(freq / tuned))
        series = tuned * multiples * np.sqrt(1 + np.minimum(.04, stiffness * (multiples ** 2 - 1)))
        outside = band & (abs(freq - series) > np.maximum(20, .014 * series))
        if np.any(spectrum[1:, outside].max(axis=1) > .13 * peak):
            continue

        supported = 0
        for harmonic in range(1, 6):
            center = harmonic * hz
            bins = abs(freq - center) < max(12, .022 * center)
            part = spectrum[:, bins]
            measured = freq[bins][part[1:].argmax(axis=1)]
            if (np.all(abs(1200 * np.log2(measured / center)) <= 18)
                    and np.all(part[1:].max(axis=1) > np.maximum(.016 * peak, 5 * part[0].max(axis=0)))):
                supported += 1
                if harmonic == 1:
                    measured_hz = np.median(measured)
            elif harmonic == 1:
                break
        if supported < 2:
            continue
        old_hz = 440 * 2 ** ((key - 69) / 12)
        phase = 2 * np.pi * offsets[:, None] * [old_hz, measured_hz] / RATE
        basis = window[:, None] * np.column_stack([np.cos(phase), np.sin(phase)])
        coeff = np.einsum("kw,twc->tkc", np.linalg.pinv(basis), frames[1:])
        amplitude = np.hypot(*np.split(coeff, 2, axis=1))
        if np.all(amplitude[:, 0] <= .065 * amplitude[:, 1]):
            candidates.append(candidate)
    return candidates[0] if len(candidates) == 1 else key


def _original_attack_present(audio, sample, key, candidate):
    """A short real strike can end before the louder neighbour's sustain is measured."""
    offsets = np.arange(640) - 320
    centers = sample + np.array([400, 560, 720])
    if centers[0] + offsets[0] < 0 or centers[-1] + offsets[-1] >= len(audio):
        return True
    pitches = 440 * 2 ** ((np.array([key, candidate]) - 69) / 12)
    freq = (np.arange(1, 4)[:, None] * pitches).ravel()
    window = np.hanning(640)
    phase = 2 * np.pi * offsets[:, None] * freq / RATE
    basis = np.column_stack([np.cos(phase), np.sin(phase)])
    weights = np.linalg.pinv(window[:, None] * basis) * window
    coeff = np.einsum("kw,twc->tkc", weights, audio[centers[:, None] + offsets])
    real, imag = np.split(coeff, 2, axis=1)
    amp = np.hypot(real, imag)
    floor = np.maximum(.00012, .009 * amp[:, 1:2])
    distinctive = amp[:, ::2] > np.maximum(.12 * amp[:, 1::2], floor)
    # Require two partials to advance at the original string's own frequency.
    # A single broadband hammer transient can also raise the neighbouring bins.
    original = (real - 1j * imag)[:, ::2]
    dt = (centers[1] - centers[0]) / RATE
    advance = np.exp(-2j * np.pi * freq[::2] * dt)[None, :, None]
    deviation = abs(np.angle(original[1:] * original[:-1].conj() * advance)) / (2 * np.pi * dt)
    tolerance = np.minimum(9., .25 * abs(freq[::2] - freq[1::2]))[None, :, None]
    stable = distinctive[1:] & distinctive[:-1] & (deviation <= tolerance)
    return bool(np.any(stable.sum(axis=1) >= 2))


def verify_recorded_keys(notes, audio, *, origin, start, end):
    """Retain uncertain notes. Preserve releases, velocity and every unselected onset."""
    if not notes or audio.ndim != 2 or audio.shape[1] != 2:
        return notes
    ordered = sorted(notes)
    times = [n[0] for n in ordered]
    changes = {}
    # Only consider an adjacent inversion inside an otherwise stepwise six-note run.
    for i in range(max(2, bisect_left(times, start)), min(len(notes) - 3, bisect_left(times, end))):
        phrase = ordered[i-2:i+4]
        a, b = phrase[2:4]
        if not (.002 <= b[0] - a[0] <= .016 and b[0] < end):
            continue
        pitches = [n[2] for n in phrase]
        if min(pitches) < 62 or len(set(pitches)) < 6:
            continue
        pitches[2], pitches[3] = pitches[3], pitches[2]
        steps = np.diff(pitches) * np.sign(pitches[-1] - pitches[0])
        if (min(steps) < 1 or max(steps) > 4
                or any(not .002 <= y[0] - x[0] <= .085 for x, y in pairwise(phrase))):
            continue
        evidence = _run_attacks(audio, origin, phrase)
        if evidence is None:
            continue
        # Use the later supported estimate for the late key. Move it only when
        # the early key's current onset already agrees closely with its recording.
        attack = float(evidence[:, 1].max())
        if (np.max(abs(evidence[:, 0] - a[0])) <= .012
                and .006 <= b[0] - attack <= .035
                and max(start, phrase[1][0] + .003) <= attack <= a[0] - .004
                and not any(n[2] == b[2] and n[1] > attack for n in ordered[:i])):
            changes[i+1] = [attack, *b[1:]]

    last_release = -1.
    for i, note in enumerate(ordered):
        onset, release, key, velocity = note
        if onset >= end:
            break
        next_on = times[i+1] if i+1 < len(times) else float("inf")
        # Require an exposed note for the complete interval; same-key overlap
        # with a sustained neighbour would make a substitution ambiguous.
        if (start <= onset and onset - last_release >= .115 and next_on >= release
                and release - onset >= .215 and 59 <= key <= 89):
            sample = round((onset - origin) * RATE)
            corrected = _isolated_key(audio, sample, key) if 60 <= key <= 88 else key
            if corrected == key and onset - last_release >= .13:
                corrected = _sustain_key(audio, sample, key, release - onset)
            if corrected != key and not _original_attack_present(audio, sample, key, corrected):
                changes[i] = [onset, release, corrected, velocity]
        last_release = max(last_release, release)
    return sorted(changes.get(i, n) for i, n in enumerate(ordered)) if changes else notes

