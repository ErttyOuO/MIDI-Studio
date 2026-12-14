"""Conservative, opt-in cleanup of spurious piano attacks in reverberant audio."""
from functools import lru_cache

import numpy as np

from piano_decay import FFT_SIZE, HOP
from separation import RATE


WINDOW = 1024
HANN = np.hanning(WINDOW).astype(np.float32)
ECHO_LOOKBACK = 1.55


def remove_room_notes(notes, audio, *, region=None):
    """Use the original audio to check attacks. Keep all retained note events intact."""
    @lru_cache(maxsize=128)
    def spectrum(frame):
        center = frame * HOP
        return np.abs(np.fft.rfft(audio[center - WINDOW // 2:center + WINDOW // 2] * HANN, FFT_SIZE))

    def evidence(onset, pitch):
        frame = round(onset * RATE / HOP)
        if (frame - 9) * HOP < WINDOW // 2 or (frame + 12) * HOP + WINDOW // 2 > len(audio):
            return None
        spectra = np.stack([spectrum(i) for i in range(frame - 9, frame + 13)])
        before = np.median(spectra[:5], axis=0)
        after = np.mean(spectra[9:16], axis=0)
        tail = np.median(spectra[16:], axis=0)
        center = 440 * 2 ** ((pitch - 69) / 12) * FFT_SIZE / RATE
        partials = []
        for harmonic in range(1, 7):
            expected = harmonic * center
            low = max(2, int(expected * .99))
            high = min(len(after) - 3, round(expected * (1 + .005 * harmonic)) + 2)
            if low >= high:
                break
            peak = low + int(np.argmax(after[low:high]))
            spread = max(4, round(expected * .045))
            floor = max(after[max(0, peak - spread)], after[min(peak + spread, len(after) - 1)])
            partials.append((after[peak], (after[peak] + .015) / (floor + .015),
                             (after[peak] + .015) / (before[peak] + .015),
                             (tail[peak] + .015) / (before[peak] + .015)))
        return partials

    anchors = {}
    retained = []
    for note in sorted(notes):
        onset, end, pitch, velocity = note
        # Well before a selection, a note cannot be a reference for a nearby echo.
        if region and (onset < region[0] - ECHO_LOOKBACK or onset >= region[1]):
            retained.append(note)
            continue
        info = evidence(onset, pitch)
        if not info:
            retained.append(note)
            continue
        level, prominence, rise, held = info[0]
        fundamental = level >= .15 and prominence >= 1.58 and rise >= 1.78 and held >= 1.26
        upper_attacks = sum(level >= .12 and prominence >= 1.78 and rise >= 1.68
                            for level, prominence, rise, _ in info[1:])
        clear_attack = fundamental and (upper_attacks or velocity >= 64)
        anchor = anchors.get(pitch)
        # A new strike may be quiet. Require both a weaker copy of a known strike
        # and a lack of independent attack evidence before treating it as an echo.
        echo = (anchor is not None and .055 <= onset - anchor[0] <= ECHO_LOOKBACK
                and velocity <= anchor[2] - 11 and level <= .55 * anchor[1]
                and not clear_attack and upper_attacks < 2)
        short_noise = (pitch >= 55 and velocity <= 54 and end - onset <= .075
                       and not fundamental and not upper_attacks
                       and sum(level >= .12 and prominence >= 1.78
                               for level, prominence, _, _ in info) < 2)
        if (not echo and not short_noise and (fundamental or velocity >= 64) and level >= .15
                and (anchor is None or clear_attack or onset - anchor[0] > ECHO_LOOKBACK)):
            anchors[pitch] = onset, level, velocity
        if (region and onset < region[0]) or not (echo or short_noise):
            retained.append(note)
    return retained
