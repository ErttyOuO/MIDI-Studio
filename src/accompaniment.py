"""Bass and harmonic piano estimation for the experimental two-track renderer."""
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
import logging

import numpy as np

from melody import CHROMA_HOP, CHROMA_STEP, Note, frame_rms, normalized_columns
from separation import RATE

LOGGER = logging.getLogger(__name__)
CHECKPOINT_NAME = "note_F1=0.9677_pedal_F1=0.9186.pth"
CHECKPOINT_URL = ("https://zenodo.org/records/4034264/files/"
                  "CRNN_note_F1%3D0.9677_pedal_F1%3D0.9186.pth?download=1")


def piano_checkpoint():
    import subprocess

    path = Path.home() / "piano_transcription_inference_data" / CHECKPOINT_NAME
    if path.is_file() and path.stat().st_size >= 160_000_000:
        return path
    path.parent.mkdir(exist_ok=True)
    partial = path.with_suffix(".partial")
    subprocess.run(["curl.exe", "--fail", "--location", "--retry", "2", "--max-time", "240",
                    "--output", str(partial), CHECKPOINT_URL], check=True)
    if partial.stat().st_size < 160_000_000:
        raise ValueError("Incomplete ByteDance piano checkpoint")
    partial.replace(path)
    return path


def bytedance_output(audio, device, *, onset_threshold=0.35, frame_threshold=0.17, preview=None):
    import torch
    from piano_transcription_inference import PianoTranscription

    piano = PianoTranscription(device=device, checkpoint_path=str(piano_checkpoint()))
    piano.onset_threshold = onset_threshold
    piano.frame_threshold = frame_threshold
    try:
        with torch.inference_mode():
            if preview is None:
                output = piano.transcribe(np.asarray(audio), midi_path=None)
            else:
                output = progressive_piano(piano, np.asarray(audio), preview)
            return output, piano.frames_per_second
    finally:
        piano.model.to("cpu")
        del piano
        if device == "cuda":
            torch.cuda.empty_cache()


def progressive_piano(piano, audio, preview):
    """Expose the model's existing stitched frames before its final whole-song decode."""
    from piano_transcription_inference.pytorch_utils import forward
    from piano_transcription_inference.utilities import RegressionPostProcessor

    fps = piano.frames_per_second
    size = piano.segment_samples
    padded = np.pad(audio, (0, -len(audio) % size))
    segments = piano.enframe(padded[None, :], size)
    processor = RegressionPostProcessor(
        fps, classes_num=piano.classes_num, onset_threshold=piano.onset_threshold,
        offset_threshold=piano.offset_threshod, frame_threshold=piano.frame_threshold,
        pedal_offset_threshold=piano.pedal_offset_threshold)
    blocks = []
    cursor = 0
    published = 0

    def decode(start, end):
        slices = [(dict_, slice(max(0, start - origin), end - origin))
                  for origin, stop, dict_ in blocks if origin < end and stop > start]
        frames = {key: np.concatenate([block[key][span] for block, span in slices])
                  for key in blocks[0][2]}
        notes, pedals = processor.output_dict_to_midi_events(frames)
        return {"output_dict": frames, "est_note_events": notes, "est_pedal_events": pedals}

    # These are the same overlapping windows and frame cuts as upstream deframe().
    for index, segment in enumerate(segments):
        output = forward(piano.model, segment[None, :], batch_size=1)
        frames = next(iter(output.values())).shape[1] - 1
        start = frames // 4 if index else 0
        end = 3 * frames // 4 if index < len(segments) - 1 else frames + (len(segments) == 1)
        count = end - start
        blocks.append((cursor, cursor + count, {key: values[0, start:end] for key, values in output.items()}))
        cursor += count
        # A lookahead keeps releases near the edge from being cut by the decoder.
        while cursor >= (published + 12) * fps and published + 10 < len(audio) / RATE - .5:
            origin = max(0, published - 3)
            preview(decode(origin * fps, (published + 12) * fps), origin, published, published + 10)
            published += 10
    return decode(0, min(cursor, len(audio)))


def bytedance_notes(audio, device):
    output, frames_per_second = bytedance_output(audio, device)
    onsets = output["output_dict"]["reg_onset_output"]
    notes = []
    for event in output["est_note_events"]:
        start, end, pitch = event["onset_time"], event["offset_time"], event["midi_note"]
        i = round(start * frames_per_second)
        probability = float(np.max(onsets[max(0, i-2):i+3, pitch-21], initial=0.0))
        notes.append(Note(float(start), float(end), int(pitch), probability, "harmony"))
    return notes


def basic_pitch_notes(audio):
    from basic_pitch_workflow import Preset, predict_notes

    events = predict_notes(audio, Preset(.55, .36, 110, 110, 1100), include_velocity=True)
    return [Note(on, off, pitch, velocity / 127, "harmony")
            for on, off, pitch, velocity in events]


def transcribe_harmony(audio, chroma, scales, device):
    try:
        candidates = bytedance_notes(audio, device)
        model = "ByteDance piano_transcription_inference"
    except Exception as error:
        LOGGER.warning("ByteDance piano unavailable (%s); trying Basic Pitch ONNX.", error, exc_info=True)
        candidates = basic_pitch_notes(audio)
        model = "Spotify Basic Pitch ONNX"

    rms = frame_rms(audio, CHROMA_HOP, chroma.shape[1])
    floor = max(0.003, min(0.035, 0.12 * np.percentile(rms, 90)))
    evidence = normalized_columns(chroma)
    duration = len(audio) / RATE
    notes = []
    for note in candidates:
        end = min(note.end, duration)
        if end - note.start < 0.09 or not 45 <= note.pitch <= 83:
            continue
        a = max(0, int(note.start / CHROMA_STEP))
        b = min(len(rms), max(a + 1, int(np.ceil(end / CHROMA_STEP))))
        if a >= b or np.percentile(rms[a:b], 75) < floor:
            continue
        weight = float(np.mean(evidence[note.pitch % 12, a:b]))
        in_key = float(np.mean(scales[note.pitch % 12, a:b]))
        if weight < (0.09 if in_key >= 0.5 else 0.16):
            continue
        notes.append(replace(note, end=end, confidence=0.57 * note.confidence + 0.43 * weight + 0.10 * in_key))
    return notes, model


def overlaps(a, b):
    return min(a.end, b.end) > max(a.start, b.start)


def arrange_backing(notes, melody, cap=5):
    """Keep bass first, remove shared piano keys and bound simultaneous notes by event time."""
    by_key = defaultdict(list)
    for note in melody:
        by_key[note.pitch].append(note)
    starts = defaultdict(list)
    for note in notes:
        if note.end > note.start and not any(overlaps(note, voice) for voice in by_key[note.pitch]):
            starts[note.start].append(note)

    active = {}
    finished = []
    for start, group in sorted(starts.items()):
        for pitch, old in list(active.items()):
            if old.end <= start:
                finished.append(active.pop(pitch))
        fresh = {}
        for note in sorted(group, key=lambda n: (n.kind != "bass", -n.confidence, -n.end)):
            fresh.setdefault(note.pitch, note)

        candidates = active.copy()
        for pitch, note in fresh.items():
            if pitch not in active or active[pitch].kind != "bass" or note.kind == "bass":
                candidates[pitch] = note
        kept = sorted(candidates.values(), key=lambda n: (n.kind != "bass", -n.confidence, n.pitch))[:cap]
        kept_by_pitch = {note.pitch: note for note in kept}
        for pitch, old in active.items():
            if kept_by_pitch.get(pitch) != old and old.start < start:
                finished.append(replace(old, end=start))
        active = kept_by_pitch
    return sorted(finished + list(active.values()))
