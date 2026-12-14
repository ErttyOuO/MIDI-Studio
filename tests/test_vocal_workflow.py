import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import numpy as np

from basic_pitch_workflow import hand_tracks, repair_region
from melody import CHROMA_STEP, Note
from quality import References, improve_melody
from separation import RATE
from vocal_workflow import fill_harmony_gaps, vocal_line


class VocalWorkflowTests(TestCase):
    def test_vocal_gate_keeps_the_supported_weak_voice(self):
        seconds = np.arange(2 * RATE) / RATE
        oscillator = np.sin(seconds * 2 * np.pi * 220)
        voice = oscillator * np.select([seconds < .6, seconds < 1.2], [.0015, .026], default=.15)
        backing = oscillator * .1
        f0 = np.full(200, 220.)
        confidence = np.full(200, .92)

        notes = vocal_line(voice, backing, f0, confidence)
        self.assertTrue(notes)
        self.assertGreaterEqual(notes[0].start, .57)
        self.assertLess(notes[0].start, .72)
        self.assertTrue(all(note.pitch == 57 for note in notes))
        self.assertEqual(vocal_line(voice * 0, backing, f0, confidence), [])

    def test_gap_fill_needs_audible_harmony_and_a_real_bass_attack(self):
        length = round(2 / CHROMA_STEP)
        chroma = np.zeros((12, length))
        chroma[[0, 4, 7], :] = 1
        active = np.ones(length, dtype=bool)
        refs = References(chroma, chroma, chroma, np.ones_like(chroma), np.zeros(length), active, active, 2)
        bass = [Note(0.2, 0.6, 36, .9, "bass")]

        filled = fill_harmony_gaps([], bass, [], refs, active)
        self.assertIn(len(filled), (2, 3))
        self.assertTrue(all(n.start == .2 and n.end == .6 and n.pitch % 12 in (0, 4, 7) for n in filled))
        self.assertEqual(fill_harmony_gaps([], bass, [], refs, ~active), [])
        self.assertEqual(fill_harmony_gaps([], [], [], refs, active), [])
        self.assertEqual(fill_harmony_gaps([Note(0, 1.9, 64)], bass, [], refs, active), [])

    def test_supported_vocal_leaps_and_repeated_syllables_survive(self):
        n = 64
        chroma = np.ones((12, n))
        refs = References(chroma, chroma, chroma, np.ones_like(chroma), np.zeros(n),
                          np.ones(n, dtype=bool), np.ones(n, dtype=bool), 2)
        melody = [Note(.1, .3, 65, .95), Note(.3, .45, 77, .96), Note(.45, .7, 65, .94),
                  Note(.7, .9, 65, .96)]
        self.assertEqual(improve_melody(melody, refs, preserve_attacks=True), melody)

    def test_new_region_repair_reuses_isolated_stems_and_freezes_backing(self):
        frozen = [[1., 1.5, 48], [3., 3.5, 50]]
        old = hand_tracks([[1.9, 2.6, 65], [3.4, 3.8, 67]], frozen)
        stems = tuple(np.ones(4 * RATE) * i for i in (1, 2, 3, 4))
        data = {"action": "boost_vocal_keep_rhythm", "start": 2, "end": 3}

        def infer(parts, report, *, voice, backing):
            self.assertTrue(voice)
            self.assertFalse(backing)
            self.assertEqual([len(part) for part in parts], [2 * RATE] * 4)
            return [[.4, .7, 69], [.65, 1.1, 70]], [], "", 0

        with TemporaryDirectory() as folder:
            (Path(folder) / "rhythm.json").write_text(json.dumps({
                "alignment": "sixteenth", "beats": [2, 2.5, 3],
            }), encoding="utf8")
            with (patch("basic_pitch_workflow.read_stems", return_value=stems) as cache,
                  patch("vocal_workflow.transcribe_parts", new=infer)):
                new = repair_region(Path(folder), old, data, 4, lambda *_, **__: None,
                                    sample_count=4 * RATE, separated_f0=True)
            cache.assert_called_once_with(Path(folder), 4 * RATE, isolated=True, rhythm_drums=True)

        self.assertEqual(new[0]["notes"], frozen)
        self.assertEqual(new[1]["notes"], [
            [1.9, 2, 65], [round(2.15 - .025 * .45, 4), round(2.6 - .025 * .45, 4), 70],
            [3.4, 3.8, 67],
        ])


if __name__ == "__main__":
    main()
