"""Regression coverage for the experimental renderer and acoustic veto."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

import mido
import numpy as np

from accompaniment import arrange_backing
from melody import Note, pitch_notes
from quality import (References, accept_change, choose_parts, diagnose, improve_melody,
                     merge_gaps, refine, score_pass, sparse_chord, timing_metrics)
from rhythm import ScoreRhythm, calibrate_vocal, estimate_score_rhythm, score_grid
from separation import RATE
from two_track import write_midi


def check_voice():
    audio = (0.12 * np.sin(2 * np.pi * 220 * np.arange(16000) / 16000)).astype(np.float32)
    f0 = np.r_[np.full(50, 220.0), np.full(50, 246.94)]
    f0[18] = 440
    confidence = np.ones(100)
    notes, _, _ = pitch_notes(audio, f0, confidence)
    assert [note.pitch for note in notes] == [57, 59], notes
    assert notes[0].end == notes[1].start
    assert len(merge_gaps([Note(0, 0.3, 60), Note(0.36, 0.6, 60)])) == 1


def check_gate():
    reference = {"vocal_similarity": 0.670, "backing_similarity": 0.70,
                 "short": 0.20, "internal": 0.08, "cross": 0.08}
    assert accept_change(reference, {**reference, "vocal_similarity": 0.65, "cross": 0.03})
    assert not accept_change(reference, {**reference, "vocal_similarity": 0.649, "cross": 0.00})
    assert not accept_change(reference, {**reference, "cross": 0.079})
    assert choose_parts([Note(0.5, 3.5, 60)], [Note(0.5, 3.5, 61)], [(0, 2), (2, 4)], {0}) == [
        Note(0.5, 2, 61), Note(2, 3.5, 60)]
    baseline = [Note(0.5, 3.5, 60)]
    assert choose_parts(baseline, baseline, [(0, 2), (2, 4)], {0}) == baseline


def check_arrangement_and_quality(root):
    n = 125
    audio_profile = np.zeros((12, n))
    audio_profile[[0, 4, 7]] = 1
    voice_profile = np.zeros_like(audio_profile)
    voice_profile[0] = 1
    scale = np.ones_like(audio_profile, dtype=bool)
    active = np.ones(n, dtype=bool)
    refs = References(voice_profile, audio_profile, audio_profile, scale, np.zeros(n, dtype=int), active, active, 4)
    notes = [Note(0, 0.9, 60), Note(0.9, 1.1, 72), Note(1.1, 4, 60)]
    fixed = improve_melody(notes, refs)
    assert fixed == [Note(0, 4, 60)]
    backing = [Note(0, 4, 36, kind="bass"), *(Note(0, 4, pitch, 0.4, "harmony")
                                              for pitch in (60, 61, 64, 65, 67, 72, 80))]
    arranged = arrange_backing(backing, [Note(0, 4, 60)])
    whole, windows = diagnose(fixed, arranged, refs)
    assert whole["polyphony"] <= 5 and whole["bass"] == 1
    assert whole["vocal_similarity"] > 0.99 and len(windows) == 2
    assert not any(note.pitch == 60 for note in arranged)
    chord = sparse_chord(0, 2, refs, arranged[:1], fixed)
    assert 2 <= len(chord) <= 3 and all(note.pitch % 12 in (0, 4, 7) for note in chord)
    lead, accompaniment, phases, charts, accepted, _ = refine(notes, arranged, refs)
    assert all(accept_change(charts[0][i], charts[2][i]) for i in accepted)
    assert phases[2]["polyphony"] <= 5
    for cello, program, velocity in [(False, 0, 105), (True, 42, 100)]:
        path = root / f"check-{program}.mid"
        write_midi(path, lead, accompaniment + [Note(0.11001, 0.11002, 50)], 90, cello)
        midi = mido.MidiFile(path)
        assert midi.type == 1 and len(midi.tracks) == 3
        assert any(event.type == "set_tempo" and event.tempo == mido.bpm2tempo(90) for event in midi.tracks[0])
        assert [(event.channel, event.program) for event in midi.tracks[1] if event.type == "program_change"] == [(0, program)]
        assert {(event.channel, event.velocity) for event in midi.tracks[1] if event.type == "note_on"} == {(0, velocity)}
        assert {(event.channel, event.velocity) for event in midi.tracks[2] if event.type == "note_on"} == {(1, 65 if cello else 68)}
        assert all(event.note != 50 for event in midi.tracks[2] if event.type == "note_on")


def check_score_rhythm(root):
    drums = np.zeros(24 * RATE, dtype=np.float32)
    pulse = np.exp(-np.arange(800) / 150) * np.sin(2 * np.pi * 190 * np.arange(800) / RATE)
    for beat in range(48):
        start = round((0.2 + beat * 0.5) * RATE)
        drums[start:start + len(pulse)] = pulse * (1 if beat % 4 == 0 else 0.3)
    quiet = np.zeros_like(drums)
    detected = estimate_score_rhythm(drums, quiet, quiet, quiet)
    assert detected.detected and abs(detected.bpm - 120) < 0.15, detected
    assert abs(detected.downbeat_offset - 0.2) < 0.04, detected.downbeat_offset

    peaks = np.arange(0.2, 3, 0.5)
    rhythm = ScoreRhythm(120.0, 0.2, True, peaks + 0.002, peaks)
    adjusted, lag, applied, matches = calibrate_vocal(peaks + 0.024, rhythm)
    np.testing.assert_allclose(adjusted, peaks + 0.001)
    assert matches == len(peaks) and abs(lag - 0.024) < 1e-9 and applied == lag

    straight = np.arange(0.2, 2, 0.125)
    triplets = 2.2 + np.arange(17) / 6
    grid = score_grid(rhythm, np.r_[straight, triplets], 5)
    assert grid.divisions == (4, 3), grid.divisions
    assert np.isclose(grid.times[grid.locate(2.2 + 1 / 6)], 2.2 + 1 / 6)

    no_calibration = ScoreRhythm(120.0, 0.2, True, np.empty(0), np.empty(0))
    voice = [Note(0.218, 0.269, 60), Note(0.229, 0.30, 60),
             Note(0.453, 0.565, 62), Note(0.709, 0.90, 64)]
    bass = [Note(0.182, 0.383, 36, kind="bass"), Note(0.443, 0.629, 38, kind="bass"),
            Note(0.690, 0.89, 40, kind="bass")]
    melody, backing, grid, _ = score_pass(voice, bass, no_calibration, 1)
    assert len(melody) == 3 and np.isclose(melody[0].start, 0.2)
    assert np.isclose(melody[0].end, 0.325)
    assert all(note.end - note.start >= 0.125 - 1e-8 for note in melody + backing)
    assert all(a.end <= b.start for a, b in zip(melody, melody[1:]))
    stats = timing_metrics(melody, backing, grid, rhythm)
    assert stats["grid_ms"] < 5 and stats["exact_ticks"] == stats["shared_ticks"] == 3, stats
    linked, _, _, _ = score_pass([Note(0.2, 0.33, 60), Note(0.385, 0.62, 62)], [],
                                 no_calibration, 1)
    assert np.isclose(linked[0].end, linked[1].start)
    isolated, _, _, _ = score_pass([Note(0.239, 0.70, 60)], [], no_calibration, 1)
    assert np.isclose(isolated[0].start, 0.2 + (0.239 - 0.2) * 0.08)
    distant, _, _, _ = score_pass([Note(0.26, 0.70, 60)], [], no_calibration, 1)
    assert distant[0].start == 0.26

    path = root / "score.mid"
    write_midi(path, melody, backing, rhythm.bpm, False, origin=rhythm.origin)
    midi = mido.MidiFile(path)
    for track in midi.tracks[1:]:
        tick = 0
        for event in track:
            tick += event.time
            if event.type == "note_on":
                assert tick == 4 * midi.ticks_per_beat
                break


class TwoTrackRegressionTests(TestCase):
    def test_voice_and_acoustic_gate(self):
        check_voice()
        check_gate()

    def test_arrangement_and_score(self):
        for check in (check_arrangement_and_quality, check_score_rhythm):
            with self.subTest(check=check.__name__), TemporaryDirectory() as temporary:
                check(Path(temporary))


if __name__ == "__main__":
    main()
