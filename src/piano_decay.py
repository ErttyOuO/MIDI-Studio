"""Join repeated transcriptions supported only by a fading piano note."""
from functools import lru_cache

import numpy as np

from separation import RATE


HOP = RATE // 100
WINDOW = 2048
FFT_SIZE = 4096
HANN = np.hanning(WINDOW).astype(np.float32)


def merge_decaying_repeats(notes, audio, *, origin=0.0, region=None):
    """Confirm suspect same-key attacks in source audio before joining note fragments."""
    half_window = WINDOW // 2

    @lru_cache(maxsize=160)
    def spectrum(frame):
        center = frame * HOP
        samples = audio[center - half_window:center + half_window]
        return np.abs(np.fft.rfft(samples * HANN, FFT_SIZE))

    def is_decay(onset, pitch):
        frame = round((onset - origin) * RATE / HOP)
        first, last = (frame - 14) * HOP - half_window, (frame + 14) * HOP + half_window
        if first < 0 or last > len(audio):
            return False

        frequency = 440 * 2 ** ((pitch - 69) / 12)
        bins = np.rint(frequency * np.arange(1, 7) * FFT_SIZE / RATE).astype(int)
        bins = bins[(bins >= 8) & (bins < FFT_SIZE // 2 - 8)]
        if len(bins) < 3:
            return False
        spectra = np.stack([spectrum(i) for i in range(frame - 14, frame + 15)])
        partials = np.maximum.reduce((spectra[:, bins - 1], spectra[:, bins], spectra[:, bins + 1]))
        before = np.median(partials[5:11], axis=0)
        background = np.median(np.maximum(spectra[5:11, bins - 6], spectra[5:11, bins + 6]), axis=0)
        strongest = np.argsort(before)[-3:]
        if np.count_nonzero(before[strongest] > np.maximum(2 * background[strongest], .025)) < 2:
            return False

        levels = 20 * np.log10(np.maximum(partials, 1e-5))
        # A new strike can be quieter than the previous one and still show a local rise.
        rise = levels[12:24] - levels[9:21]
        if np.max(np.median(rise[:, strongest], axis=1)) >= 1.4 or np.max(rise[:, 0]) >= 2.5:
            return False
        envelope = 20 * np.log10(np.maximum(np.linalg.norm(partials[:, strongest], axis=1), 1e-5))
        if np.median(envelope[17:24]) > np.median(envelope[5:11]) - 2.5:
            return False

        # A light restrike under the pedal can renew upper partials while the
        # fundamental keeps fading. Allow for piano-string inharmonicity.
        tail = np.median(spectra[16:21], axis=0)
        upper = []
        for harmonic in range(3, 7):
            center = frequency * harmonic * FFT_SIZE / RATE
            low = max(6, int(np.ceil(.975 * center)))
            high = min(len(tail) - 6, int(1.025 * center) + 1)
            if low >= high:
                continue
            peak = low + int(np.argmax(tail[low:high]))
            if tail[peak] >= max(.08, 2.5 * tail[peak - 6], 2.5 * tail[peak + 6]):
                upper.append(peak)
        if len(upper) >= 2:
            upper_levels = 20 * np.log10(np.maximum(spectra[:, upper], .025))
            upper_rise = upper_levels[13:21] - upper_levels[9:17]
            if np.any(np.count_nonzero(upper_rise >= 3.2, axis=1) >= 2):
                return False
        return True

    result, retained, recent = [], {}, {}
    for note in sorted(notes):
        onset, end, pitch = note[:3]
        prior = retained.get(pitch)
        if (prior is not None and .065 <= onset - prior[0] and onset - recent[pitch] <= 1.12
                and onset - prior[1] <= .025 and (region is None or region[0] <= onset < region[1])
                and is_decay(onset, pitch)):
            prior[1] = max(prior[1], end)
        else:
            retained[pitch] = new_note = list(note)
            result.append(new_note)
        recent[pitch] = onset
    return result
