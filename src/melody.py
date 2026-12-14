"""Monophonic stem transcription and CQT key context for the experimental engine."""
from dataclasses import dataclass, replace

import numpy as np

from separation import RATE

PITCH_HOP = 160
CHROMA_HOP = 512
CHROMA_STEP = CHROMA_HOP / RATE
MAJOR, MINOR = (0, 2, 4, 5, 7, 9, 11), (0, 2, 3, 5, 7, 8, 10)
NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")


@dataclass(frozen=True, order=True)
class Note:
    start: float
    end: float
    pitch: int
    confidence: float = 1.0
    kind: str = "melody"


def frame_rms(audio, hop, count=None):
    count = max(1, (len(audio) + hop - 1) // hop) if count is None else count
    energy = np.concatenate(([0], np.cumsum(np.square(audio), dtype=np.float64)))
    centers = np.arange(count) * hop
    left = np.clip(centers - 320, 0, len(audio))
    right = np.clip(centers + 320, 0, len(audio))
    return np.sqrt(np.maximum(0, energy[right] - energy[left]) / np.maximum(1, right - left))


def energy_floor(rms):
    return max(0.0015, min(0.020, 0.06 * np.percentile(rms, 90)))


def cqt_chroma(audio):
    import librosa

    count = max(1, (len(audio) + CHROMA_HOP - 1) // CHROMA_HOP)
    if not np.any(audio):
        return np.zeros((12, count), dtype=np.float32)
    samples = np.pad(audio, (0, max(0, 4096 - len(audio))))
    values = librosa.feature.chroma_cqt(y=samples, sr=RATE, hop_length=CHROMA_HOP, tuning=0,
                                        n_octaves=7, norm=None)
    return values[:, :count]


def normalized_columns(chroma):
    return chroma / np.maximum(np.linalg.norm(chroma, axis=0, keepdims=True), 1e-8)


def describe_key(index):
    return NAMES[index % 12] + (" major" if index < 12 else " minor")


def key_context(chroma, audio):
    # Krumhansl–Kessler major/minor profiles, rotated through all twelve roots.
    profiles = np.array([[6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
                         [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]])
    profiles = np.array([np.roll(profile - profile.mean(), key) for profile in profiles for key in range(12)])
    profiles /= np.linalg.norm(profiles, axis=1, keepdims=True)
    chroma = normalized_columns(chroma) * (frame_rms(audio, CHROMA_HOP, chroma.shape[1]) > 0.002)
    global_scores = profiles @ (chroma.mean(axis=1) - chroma.mean())
    main = int(np.argmax(global_scores))
    keys = np.full(chroma.shape[1], main)
    step = round(4 / CHROMA_STEP)
    prefix = np.pad(np.cumsum(chroma, axis=1), ((0, 0), (1, 0)))
    for start in range(0, len(keys), step):
        a, b = max(0, start - step // 2), min(len(keys), start + step + step // 2)
        profile = prefix[:, b] - prefix[:, a]
        if profile.sum() < 1:
            continue
        profile -= profile.mean()
        scores = profiles @ (profile / max(1e-8, np.linalg.norm(profile)))
        winner = int(np.argmax(scores))
        if scores[winner] >= 0.35 and scores[winner] - scores[main] >= 0.08:
            keys[start:start + step] = winner
    lookup = np.array([[(pitch - key) % 12 in (MAJOR if key < 12 else MINOR)
                        for pitch in range(12)] for key in range(24)])
    return main, keys, lookup[keys].T


def pitch_frames(audio, *, bass=False, device="cuda", check_cancel=None):
    import torch
    import torchcrepe

    pitches, confidence = [], []
    # Weighted argmax keeps inference bounded. Phrase smoothing is done on MIDI pitches below.
    block = 30 * RATE
    padding = 8 * PITCH_HOP
    for start in range(0, len(audio), block):
        if check_cancel:
            check_cancel()
        first = max(0, start - padding)
        end = min(len(audio), start + block)
        last = min(len(audio), end + padding)
        segment = torch.tensor(np.asarray(audio[first:last]), dtype=torch.float32)[None]
        f0, periodicity = torchcrepe.predict(
            segment, RATE, hop_length=PITCH_HOP, fmin=35 if bass else 95,
            fmax=260 if bass else 1500, model="full", decoder=torchcrepe.decode.weighted_argmax,
            return_periodicity=True, batch_size=256, device=device,
        )
        i = (start - first) // PITCH_HOP
        size = (end - start + PITCH_HOP - 1) // PITCH_HOP
        pitches.append(f0[0, i:i + size].cpu().numpy())
        confidence.append(periodicity[0, i:i + size].cpu().numpy())
    return np.concatenate(pitches), np.concatenate(confidence)


def release_pitch_model():
    import torch
    import torchcrepe

    # torchcrepe stores its model on the infer function between calls.
    if hasattr(torchcrepe.infer, "model"):
        torchcrepe.infer.model.to("cpu")
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def pitch_notes(audio, f0, periodicity, *, bass=False):
    from scipy.ndimage import median_filter
    from scipy.signal import find_peaks
    rms = frame_rms(audio, PITCH_HOP, len(f0))
    conf = median_filter(periodicity, size=3, mode="nearest")
    active = np.isfinite(f0) & (f0 > 0) & (conf >= (0.44 if bass else 0.52)) & (rms >= energy_floor(rms))
    boundaries = np.flatnonzero(np.diff(np.r_[False, active, False]))
    midi = 69 + 12 * np.log2(np.maximum(f0, 1) / 440)
    notes = []
    length = len(audio) / RATE
    for a, b in boundaries.reshape(-1, 2):
        if b - a < 5:
            continue
        smooth = median_filter(midi[a:b], size=5 if bass else 7, mode="nearest")
        keys = np.rint(smooth).astype(int)
        changes = np.flatnonzero(np.diff(keys)) + 1
        energy = rms[a:b]
        valleys, _ = find_peaks(-np.log(energy + 1e-6), prominence=0.95, distance=8)
        # Require enough room on each side before splitting a repeated syllable at an energy valley.
        split = set(changes)
        for valley in valleys:
            if valley >= 6 and len(keys) - valley >= 6 and all(abs(valley - i) >= 6 for i in split):
                split.add(int(valley))
        edges = [0, *sorted(split), len(keys)]
        for i, j in zip(edges, edges[1:]):
            if j - i < (7 if bass else 5):
                continue
            pitch = int(np.rint(np.median(smooth[i:j])))
            if bass:
                while pitch < 28:
                    pitch += 12
                while pitch > 52:
                    pitch -= 12
            elif not 45 <= pitch <= 89:
                continue
            start, end = (a + i) * PITCH_HOP / RATE, min(length, (a + j) * PITCH_HOP / RATE)
            if end > start:
                notes.append(Note(start, end, pitch, float(np.mean(conf[a+i:a+j])),
                                  "bass" if bass else "melody"))
    return notes, midi, rms


def tune_melody(notes, midi, scales, vocal_chroma):
    """Move low-confidence boundary notes by at most one semitone with local support."""
    result = []
    tuned = 0
    for note in notes:
        frame = min(scales.shape[1] - 1, int((note.start + note.end) / 2 / CHROMA_STEP))
        mask = scales[:, frame]
        pitch = note.pitch
        if note.confidence < 0.72 and not mask[pitch % 12]:
            measured = float(np.median(midi[round(note.start * 100):round(note.end * 100)]))
            candidate = pitch + (1 if measured > pitch else -1)
            evidence = vocal_chroma[:, frame]
            if (45 <= candidate <= 89 and mask[candidate % 12] and abs(measured - pitch) >= 0.24
                    and evidence[candidate % 12] >= 0.75 * evidence[pitch % 12]):
                note = replace(note, pitch=candidate)
                tuned += 1
        result.append(note)
    return result, tuned
