from unittest import TestCase
import numpy as np
from piano_attacks import discard_release_echoes, RATE


class ReleaseEchoTests(TestCase):
    def setUp(self):
        self.notes = [[.1, .795, 69, 72], [.8, 1.2, 69, 42]]
        t = np.arange(2 * RATE) / RATE
        wave = sum(.08 * np.sin(2*np.pi*440*h*t) for h in (1, 2, 3))
        envelope = np.exp(-16*np.maximum(0, t-.755))
        self.audio = np.column_stack([wave * envelope] * 2)

    def check_audio(self, start=0, end=2, lift=.8):
        return discard_release_echoes(self.notes, [[.2, lift]], self.audio,
                                      origin=0, start=start, end=end)

    def test_damped_key(self):
        self.assertEqual(self.check_audio(), self.notes[:1])
        self.assertEqual(self.check_audio(start=.8), self.notes[:1])

    def test_region_and_pedal(self):
        self.assertEqual(self.check_audio(end=.8), self.notes)
        self.assertEqual(self.check_audio(start=.81), self.notes)
        self.assertEqual(self.check_audio(lift=.54), self.notes)

    def test_restrike_on_one_channel(self):
        i = int(.8 * RATE)
        self.audio[i:, 1] += .08*np.sin(2*np.pi*440*np.arange(len(self.audio)-i)/RATE)
        self.assertEqual(self.check_audio(), self.notes)

    def test_keep_strong_and_uncertain_notes(self):
        self.notes[1][3] = 70
        self.assertEqual(self.check_audio(), self.notes)
        self.notes[1][3] = 42
        self.audio[:] = 0
        self.assertEqual(self.check_audio(), self.notes)
