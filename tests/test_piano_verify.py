from unittest import TestCase

import numpy as np

from piano_verify import verify_recorded_keys
from separation import RATE


def recording(strikes):
    time = np.arange(RATE) / RATE
    signal = np.zeros(RATE)
    for onset, key, strength in strikes:
        age = np.maximum(0, time - onset)
        phase = 2 * np.pi * 440 * 2 ** ((key - 69) / 12) * age
        signal += (strength * np.minimum(1, age / .004) * np.exp(-age / .28)
                   * (np.sin(phase) + .25 * np.sin(2 * phase) + .12 * np.sin(3 * phase)))
    return np.column_stack((signal, signal * .81)).astype('float32')


class RecordedKeyTests(TestCase):
    def setUp(self):
        self.run = [[t, .72, k, 75] for t, k in zip((.26, .28, .333, .340, .36, .38),
                                                     (84, 83, 79, 81, 77, 76))]
        self.source = [(a if k != 81 else .312, k, .12) for a, _, k, _ in self.run]

    def test_reversed_pair_uses_audio_and_keeps_release_and_dynamics(self):
        for invert in (False, True):
            reflect = lambda k: 160 - k if invert else k
            notes = [[a, b, reflect(k), v] for a, b, k, v in self.run]
            audio = recording([(a, reflect(k), v) for a, k, v in self.source])
            revised = verify_recorded_keys(notes, audio, origin=0., start=0., end=1.)
            self.assertEqual([n[2] for n in revised], [reflect(k) for k in (84,83,81,79,77,76)])
            self.assertAlmostEqual(revised[2][0], .312, delta=.009)
            self.assertEqual(revised[2][1:], notes[3][1:])
            self.assertEqual([n for n in revised if n[2] != reflect(81)],
                             [n for n in notes if n[2] != reflect(81)])
            self.assertEqual(verify_recorded_keys(revised, audio, origin=0., start=0., end=1.), revised)

    def test_true_turn_chord_silence_stereo_disagreement_and_bounds_are_preserved(self):
        exact = [(a, k, .12) for a, _, k, _ in self.run]
        chord = [(.333 if k == 81 else a, k, v) for a, k, v in exact]
        disagree = np.column_stack((recording(self.source)[:,0], recording(exact)[:,1]))
        for audio, start in [(recording(exact), 0), (recording(chord), 0),
                             (np.zeros((RATE,2)), 0), (disagree, 0), (recording(self.source), .325)]:
            self.assertEqual(verify_recorded_keys(self.run, audio, origin=0., start=start, end=1.), self.run)

    def test_exposed_semitone_errors_correct_in_both_directions(self):
        audio = recording([(.23, 72, .12)])
        for key in (71,73):
            got = verify_recorded_keys([[.23,.53,key,46]], audio, origin=0., start=0., end=1.)
            self.assertEqual(got, [[.23,.53,72,46]])

    def test_sustain_confirms_c4_from_below_with_local_time_origin(self):
        audio = recording([(.25, 60, .12)])
        note = [[90.25, 90.75, 59, 43]]
        self.assertEqual(verify_recorded_keys(note, audio, origin=90, start=90.25, end=90.5),
                         [[90.25, 90.75, 60, 43]])
        self.assertEqual(verify_recorded_keys(note, audio, origin=90, start=90, end=90.25), note)

    def test_original_short_attack_survives_a_louder_sustained_neighbour(self):
        time = np.arange(RATE) / RATE
        for key in (60, 64, 70, 74, 81):
            for length in (.045, .070):
                for step in (-1, 1):
                    short = recording([(.25, key, .025)])
                    short *= np.clip((.25 + length + .008 - time) / .008, 0, 1)[:, None]
                    stereo = short + recording([(.25, key + step, .14)])
                    # Include a detector that wrongly assigns the neighbour's
                    # long release to the quiet key, making it eligible for review.
                    for release in (.25 + length, .70):
                        notes = [[.25, release, key, 48]]
                        with self.subTest(key=key, length=length, neighbour=step, release=release):
                            self.assertEqual(verify_recorded_keys(notes, stereo, origin=0,
                                                                  start=0, end=1), notes)

    def test_keep_intentional_chromatic_notes_and_masked_or_ambiguous_pitches(self):
        note = [[.23,.53,73,46]]
        pure = recording([(.23,72,.12)])
        for audio in (recording([(.23,73,.12)]), recording([(.23,72,.12),(.23,73,.035)]),
                      recording([(.23,72.5,.12)]), np.zeros_like(pure),
                      np.column_stack((pure[:,0], recording([(.23,73,.12)])[:,1]))):
            self.assertEqual(verify_recorded_keys(note, audio, origin=0., start=0., end=1.), note)
        chord = [[.1,.7,48,75], *note]
        self.assertEqual(verify_recorded_keys(chord, pure, origin=0., start=0., end=1.), chord)
        self.assertEqual(verify_recorded_keys(note, pure, origin=0., start=.24, end=1.), note)

