"""Estimate the accompaniment pulse and build timing grids."""
from dataclasses import dataclass
import json
import logging

import numpy as np

from separation import RATE

LOGGER = logging.getLogger(__name__)
ALIGNMENTS = ("off", "sixteenth", "triplet")
DEFAULT_ALIGNMENT = "sixteenth"
DEFAULT_BPM = 120.0
HOP = 256
MAX_SNAP_SECONDS = 0.035
STRENGTH = 0.45


def onset_envelope(audio, aggregate=np.median):
    import librosa

    # Use contextual blocks so the spectral analysis stays bounded for long uploads.
    block_frames = 7500
    context_frames = 64
    frame_count = (len(audio) + HOP - 1) // HOP
    envelope = []
    for start in range(0, frame_count, block_frames):
        first = max(0, start - context_frames)
        last = min(frame_count, start + block_frames + context_frames)
        strength = librosa.onset.onset_strength(
            y=np.asarray(audio[first * HOP:last * HOP], dtype=np.float32),
            sr=RATE, hop_length=HOP, n_fft=1024, n_mels=64, aggregate=aggregate,
        )
        offset = start - first
        envelope.append(strength[offset:offset + min(block_frames, frame_count - start)])
    return np.concatenate(envelope) if envelope else np.empty(0)


def estimate_beats(audio, *, envelope=None):
    import librosa
    from scipy.signal import correlate

    if envelope is None:
        envelope = onset_envelope(audio)
    if len(envelope) < 150 or np.max(envelope) < 1e-4:
        return DEFAULT_BPM, []

    normalized = envelope - envelope.mean()
    if np.max(np.abs(normalized)) < 1e-5:
        return DEFAULT_BPM, []
    correlation = correlate(normalized, normalized, mode="full", method="fft")[len(envelope) - 1:]
    correlation /= max(float(correlation[0]), 1e-9)
    candidates = np.arange(70.0, 210.25, 0.25)
    lags = 60 * RATE / HOP / candidates
    axis = np.arange(len(correlation))
    direct = np.interp(lags, axis, correlation)
    # Compare related periodicities with a mild preference for a midrange tactus.
    scores = (direct + 0.27 * np.interp(lags * 2, axis, correlation)
              + 0.10 * np.interp(lags / 2, axis, correlation)
              - 0.10 * np.abs(np.log2(candidates / 125)))
    # Compare equal pulse strengths at both octaves before committing to the tracker.
    best = int(np.argmax(scores))
    if direct[best] < 0.10:
        return DEFAULT_BPM, []
    bpm = float(candidates[best])
    _, beats = librosa.beat.beat_track(onset_envelope=envelope, sr=RATE, hop_length=HOP,
                                       bpm=bpm, tightness=65, trim=True, units="frames")
    times = np.asarray(beats, dtype=float) * HOP / RATE
    times = times[times < len(audio) / RATE]
    if len(times) < 4:
        return DEFAULT_BPM, []
    intervals = np.diff(times)
    typical = float(np.median(intervals))
    if np.mean(np.abs(intervals - typical) < 0.22 * typical) < 0.65:
        return DEFAULT_BPM, []
    signal_bpm = 60 / typical
    if 70 <= signal_bpm <= 210 and abs(signal_bpm / bpm - 1) < 0.08:
        # The regression across beat indices reduces frame-quantization bias.
        indices = np.arange(len(times))
        seconds_per_beat = np.polyfit(indices, times, 1)[0]
        bpm = float(np.clip(60 / seconds_per_beat, 70, 210))
    return round(bpm, 2), times.tolist()


SCORE_SNAP = 0.45
SCORE_STRENGTH = 0.92
FRAME_SECONDS = HOP / RATE


@dataclass(frozen=True)
class ScoreRhythm:
    bpm: float
    downbeat_offset: float
    detected: bool
    vocal_peaks: np.ndarray
    rhythm_peaks: np.ndarray

    @property
    def period(self):
        # Use the exact tempo that will be written in the MIDI conductor track.
        return round(60_000_000 / self.bpm) / 1_000_000

    @property
    def origin(self):
        # MIDI time zero is a bar line. Keep the audio before the first downbeat as a pickup.
        return self.downbeat_offset - 4 * self.period if self.downbeat_offset else 0.0


def pulse_strength(envelope):
    return np.minimum(envelope / max(1e-4, np.percentile(envelope, 95)), 3.0)


def onset_peaks(envelope):
    from scipy.signal import find_peaks

    if not len(envelope):
        return np.empty(0)
    peaks, _ = find_peaks(envelope, height=max(1e-4, np.percentile(envelope, 77)), distance=3)
    # Interpolate between analysis frames and compensate half a hop for the flux delay.
    left, center, right = envelope[peaks - 1], envelope[peaks], envelope[peaks + 1]
    delta = 0.5 * (left - right) / np.minimum(left - 2 * center + right, -1e-6)
    return np.maximum(0, (peaks + delta - 0.5) * FRAME_SECONDS)


def estimate_score_rhythm(drums, bass, vocals, other):
    from scipy.ndimage import gaussian_filter1d

    pulse = drums + bass
    flux = onset_envelope(pulse, np.mean)
    bpm, tracked = estimate_beats(pulse, envelope=flux)
    offset = 0.0
    if tracked:
        strength = pulse_strength(flux)
        bass_flux = pulse_strength(onset_envelope(bass, np.mean))
        time = np.arange(len(strength)) * FRAME_SECONDS - FRAME_SECONDS / 2
        # Refine the whole-song period near the tracker estimate by maximizing pulse coherence.
        # Tracker beat positions are never copied to the score grid.
        span = min(1.5, bpm * 0.012)
        candidates = np.linspace(max(70, bpm - span), min(210, bpm + span), 121)
        contrast = strength - strength.mean()
        coherence = [abs(np.dot(contrast, np.exp(2j * np.pi * candidate / 60 * time)))
                     for candidate in candidates]
        bpm = float(candidates[int(np.argmax(coherence))])
        period = round(60_000_000 / bpm) / 1_000_000
        phases = np.arange(0, 4 * period, 0.004)
        downbeats = phases[:, None] + np.arange(int(time[-1] / (4 * period)) + 1) * 4 * period
        points = downbeats[:, :, None] + np.arange(4) * period
        per_beat = gaussian_filter1d(strength, 1.8)
        accents = gaussian_filter1d(0.55 * strength + 0.45 * bass_flux, 2.0)
        beat_evidence = np.interp(points, time, per_beat, left=0, right=0).sum(axis=(1, 2))
        accent_evidence = np.interp(downbeats, time, accents, left=0, right=0).sum(axis=1)
        offset = float(phases[int(np.argmax(beat_evidence + 1.35 * accent_evidence))])
        if 4 * period - offset < 0.004:
            offset = 0.0
    backing_flux = onset_envelope(other, np.mean)
    rhythm_peaks = onset_peaks(0.75 * pulse_strength(flux) + 0.25 * pulse_strength(backing_flux))
    return ScoreRhythm(bpm, offset, bool(tracked), onset_peaks(onset_envelope(vocals, np.mean)),
                       rhythm_peaks)


def nearest_indices(sorted_times, times):
    right = np.clip(np.searchsorted(sorted_times, times), 0, len(sorted_times) - 1)
    left = np.maximum(0, right - 1)
    return np.where(np.abs(times - sorted_times[left]) <= np.abs(times - sorted_times[right]), left, right)


@dataclass(frozen=True)
class ScoreGrid:
    times: np.ndarray
    steps: np.ndarray
    divisions: tuple

    def locate(self, times):
        return nearest_indices(self.times, times)


def score_grid(rhythm, onsets, duration):
    period = rhythm.period
    block_size = 8 * period
    origin = rhythm.origin
    count = int(np.floor((duration - origin) / block_size)) + 1
    blocks = [[] for _ in range(count)]
    for start in onsets:
        blocks[min(count - 1, max(0, int((start - origin) / block_size)))].append(start)

    times, steps, divisions = [], [], []
    for i, block in enumerate(blocks):
        start = origin + i * block_size
        offsets = np.asarray(block) - start

        def error(division):
            step = period / division
            return np.abs(offsets - step * np.rint(offsets / step)).sum()

        division = 3 if error(3) + 1e-8 < error(4) else 4
        step = period / division
        times.extend(start + np.arange(8 * division) * step)
        steps.extend([step] * (8 * division))
        divisions.append(division)
    times.extend(origin + count * block_size + np.arange(3) * step)
    steps.extend([step] * 3)
    return ScoreGrid(np.asarray(times), np.asarray(steps), tuple(divisions))


def calibrate_vocal(onsets, rhythm):
    onsets = np.asarray(onsets, dtype=float)
    if not len(onsets) or not len(rhythm.vocal_peaks) or not len(rhythm.rhythm_peaks):
        return onsets, 0.0, 0.0, 0
    local = rhythm.vocal_peaks[nearest_indices(rhythm.vocal_peaks, onsets)]
    pulse = rhythm.rhythm_peaks[nearest_indices(rhythm.rhythm_peaks, local)]
    lag = onsets - pulse
    local_lag = onsets - local
    paired = (np.abs(local - pulse) <= 0.028) & (np.abs(lag) <= 0.060) & (np.abs(local_lag) <= 0.055)
    count = int(np.count_nonzero(paired))
    median = float(np.median(lag[paired])) if count else 0.0
    if count < 5 or not 0.015 <= median <= 0.035:
        return onsets, median, 0.0, count
    shift = np.where((local_lag > 0) & (local_lag <= 0.055), (median + local_lag) / 2, median)
    return np.maximum(0, onsets - np.clip(shift, 0.015, 0.035)), median, median, count


def analyze_rhythm(job_dir, audio, alignment, source):
    try:
        bpm, beats = estimate_beats(audio)
    except Exception:
        LOGGER.warning("Beat tracking failed for %s; using 120 BPM.", job_dir.name, exc_info=True)
        bpm, beats = DEFAULT_BPM, []
    data = {"bpm": bpm, "beats": beats, "alignment": alignment, "rhythmSource": source if beats else "default"}
    (job_dir / "rhythm.json").write_text(json.dumps(data), encoding="utf-8")
    return data


def load_rhythm(job_dir):
    path = job_dir / "rhythm.json"
    if not path.is_file():
        return {"beats": [], "alignment": "off"}
    return json.loads(path.read_text(encoding="utf-8"))


def soft_quantize(tracks, data, duration, *, region=None):
    beats = np.asarray(data["beats"], dtype=float)
    if data["alignment"] == "off" or len(beats) < 2:
        return tracks
    divisions = 3 if data["alignment"] == "triplet" else 4
    grid = (beats[:-1, None] + np.diff(beats)[:, None] * np.arange(divisions) / divisions).ravel()
    grid = np.append(grid, beats[-1])

    result = []
    for track in tracks:
        shifted = []
        for onset, end, key in track["notes"]:
            if grid[0] <= onset <= grid[-1]:
                right = min(len(grid) - 1, int(np.searchsorted(grid, onset)))
                nearest = min(grid[max(0, right - 1):right + 1], key=lambda target: abs(target - onset))
                distance = float(nearest - onset)
                if abs(distance) <= MAX_SNAP_SECONDS + 1e-9:
                    move = STRENGTH * distance
                    moved_onset = round(onset + move, 4)
                    if region is None or (region[0] <= onset < region[1]
                                          and region[0] <= moved_onset < region[1]):
                        onset = moved_onset
                        end = min(duration, round(end + move, 4))
            if end > onset:
                shifted.append([onset, end, key])

        shifted.sort(key=lambda note: (note[0], note[2], note[1]))
        monophonic = track["program"] == 100
        cleaned = []
        previous_by_key = {}
        for note in shifted:
            onset, end, key = note
            previous = cleaned[-1] if monophonic and cleaned else previous_by_key.get(key)
            if previous is not None:
                if onset == previous[0]:
                    if end > previous[1]:
                        previous[:] = note
                    continue
                if onset < previous[1]:
                    previous[1] = onset
            cleaned.append(note)
            previous_by_key[key] = note
        result.append({**track, "notes": cleaned})
    return [track for track in result if track["notes"]]
