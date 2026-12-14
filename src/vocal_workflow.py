"""A sung melody and drumless piano arrangement, driven by distinct stems."""
import numpy as np

from accompaniment import arrange_backing, transcribe_harmony
from basic_pitch_workflow import arrange_v1, hand_tracks
from melody import CHROMA_HOP, CHROMA_STEP, PITCH_HOP, cqt_chroma, energy_floor, frame_rms, key_context
from melody import pitch_frames, pitch_notes, release_pitch_model
from quality import References, bounds, improve_melody, interval_notes, roll_for, sparse_chord
from rhythm import analyze_rhythm, soft_quantize
from separation import RATE, read_stems, separate

STEM_F0 = "stem_f0"


def vocal_line(vocals, accompaniment, f0, confidence):
    voice_rms = frame_rms(vocals, PITCH_HOP, len(f0))
    music_rms = frame_rms(accompaniment, PITCH_HOP, len(f0))
    # Weak singing is allowed through when the pitch evidence is strong.
    leak_floor = music_rms * np.where(confidence >= .82, .045, .11)
    audible = voice_rms >= np.maximum(energy_floor(voice_rms), leak_floor)
    notes, _, _ = pitch_notes(vocals, f0, np.where(audible, confidence, 0))
    return notes


def fill_harmony_gaps(harmony, bass, voice, refs, other_active):
    """Add chords only in active gaps and anchor them to an observed bass note."""
    playing = roll_for(harmony, len(other_active)).any(axis=0)
    extra = []
    for start, end in bounds(refs.duration):
        first, last = round(start / CHROMA_STEP), round(end / CHROMA_STEP)
        audible = other_active[first:last]
        if len(audible) < 10 or audible.mean() < .65 or playing[first:last].mean() >= .15:
            continue
        roots = [note for note in interval_notes(bass, start, end)
                 if note.start >= start and note.end - note.start >= .13 and note.confidence >= .52]
        if not roots:
            continue
        anchor = max(roots, key=lambda note: min(.65, note.end - note.start) * note.confidence)
        stop = min(anchor.end, end, anchor.start + .55)
        if stop - anchor.start >= .13:
            extra.extend(sparse_chord(anchor.start, stop, refs, bass, voice))
    return extra


def transcribe_parts(stems, report, *, voice=True, backing=True):
    import torch

    vocal, bass, other, _ = stems
    device = "cuda" if torch.cuda.is_available() else "cpu"
    accompaniment = np.asarray(bass) + other
    duration = len(vocal) / RATE
    melody = []
    low = []
    try:
        if voice:
            report("追蹤主唱音高", 42, device=device.upper())
            melody = vocal_line(vocal, accompaniment, *pitch_frames(vocal, device=device))
        if backing:
            report("辨識低音線", 62)
            low, _, _ = pitch_notes(bass, *pitch_frames(bass, bass=True, device=device), bass=True)
    finally:
        release_pitch_model()

    harmony = []
    model = ""
    fallback = []
    if voice or backing:
        backing_chroma = cqt_chroma(accompaniment)
        other_chroma = cqt_chroma(other) if backing else backing_chroma
        vocal_chroma = cqt_chroma(vocal) if voice else np.zeros_like(backing_chroma)
        _, local, scales = key_context(backing_chroma, accompaniment)
        count = backing_chroma.shape[1]
        vocal_rms = frame_rms(vocal, CHROMA_HOP, count)
        backing_rms = frame_rms(accompaniment, CHROMA_HOP, count)
        refs = References(vocal_chroma, backing_chroma, other_chroma, scales, local,
                          vocal_rms >= energy_floor(vocal_rms),
                          backing_rms >= energy_floor(backing_rms), duration)
        if voice:
            melody = improve_melody(melody, refs, preserve_attacks=True)
        if backing:
            report("辨識和聲，再檢查伴奏空窗", 76)
            harmony, model = transcribe_harmony(other, other_chroma, scales, device)
            other_rms = frame_rms(other, CHROMA_HOP, count)
            fallback = fill_harmony_gaps(harmony, low, melody, refs, other_rms >= energy_floor(other_rms))
    left = arrange_backing(low + harmony + fallback, melody, cap=5)
    as_notes = lambda notes: [[note.start, note.end, note.pitch] for note in notes]
    return as_notes(melody), as_notes(left), model, len(fallback)


def run_vocals(job_dir, report, alignment):
    from transcription import export_tracks, prepare_audio

    audio, duration = prepare_audio(job_dir, report)
    stems = read_stems(job_dir, len(audio), isolated=True, rhythm_drums=True)
    if stems is None:
        report("分離人聲、低音、和聲與節奏參照", 5)
        stems = separate(job_dir, len(audio), report, isolated=True, rhythm_drums=True)
    if stems is None:
        raise ValueError("無法取得人聲、低音與伴奏分軌。")
    _, bass, other, drums = stems
    rhythm = analyze_rhythm(job_dir, drums + bass, alignment, "percussion_bass")
    report("已快取分軌，開始辨識音符", 38, separation="demucs", bpm=rhythm["bpm"],
           rhythmSource=rhythm["rhythmSource"])
    voice, backing, model, fallback = transcribe_parts(stems, report)
    tracks = arrange_v1(soft_quantize(hand_tracks(voice, backing), rhythm, duration))
    report("產生雙手 MIDI 與試聽", 90, repair_available=True, accompaniment_model=model,
           fallback_notes=fallback)
    export_tracks(tracks, job_dir / "r0", duration, rhythm["bpm"], arranged=True)
    return tracks
