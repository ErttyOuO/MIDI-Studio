from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import mido
import numpy as np
import pretty_midi

from groove_articulation import StemFrames, connect_groove_tails, phrase_stem, vocal_tail
from groove_cover import anime_accents, phrase_groove_backing, stabilize_anime, write_groove_cover, write_parts


class GrooveCoverTests(TestCase):
    def test_production_tail_pass_preserves_attacks_true_repeats_pauses_and_left_hand(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "groove.mid"
            lead = [[.10, .50, 60, 90], [.50, .75, 62, 85], [.80, 1.10, 62, 94],
                    [1.42, 1.64, 65, 86], [1.67, 1.90, 67, 90]]
            write_parts(path, lead, [[.20, .65, 40, 77], [.80, 1.35, 45, 68]], 96)
            frames = StemFrames(np.full(200, 62.), np.ones(200), np.full(200, .12))
            frames.pitch[:56] = 60
            frames.pitch[140:] = 65
            frames.rms[164:167] = .002
            original = mido.MidiFile(path)

            self.assertEqual(connect_groove_tails(path, lambda: frames), 1)
            result = mido.MidiFile(path)
            self.assertEqual(result.tracks[0], original.tracks[0])
            self.assertEqual(result.tracks[2], original.tracks[2])

            def attacks(midi):
                tick = 0
                out = []
                for event in midi.tracks[1]:
                    tick += event.time
                    if event.type == "note_on" and event.velocity:
                        out.append((tick, event.note, event.velocity))
                return out

            self.assertEqual(attacks(original), attacks(result))
            notes = sorted(pretty_midi.PrettyMIDI(str(path)).instruments[0].notes, key=lambda n: n.start)
            self.assertAlmostEqual(notes[0].end, .54, delta=.003)
            for note, (_, expected, _, _) in zip(notes[1:], lead[1:]):
                self.assertAlmostEqual(note.end, expected, delta=.003)

    def test_tail_can_follow_a_fading_vowel_without_filling_the_breath(self):
        frames = StemFrames(np.full(100, 66.), np.ones(100), np.full(100, .12))
        frames.rms[47:50] = [.14, .047, .043]
        frames.rms[50:56] = [.043, .041, .038, .032, .030, .028]
        frames.rms[56:61] = .008
        end = vocal_tail(frames, .20, .50, 66, .61, 71, bass_changes=False)
        self.assertAlmostEqual(end, .56)
        self.assertEqual(vocal_tail(frames, .20, .50, 66, .61, 66, bass_changes=False), .50)
        frames.confidence[50:56] = .30
        self.assertEqual(vocal_tail(frames, .20, .50, 66, .61, 71, bass_changes=False), .50)

    def test_tail_will_not_cross_the_left_hands_same_key_attack(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "groove.mid"
            write_parts(path, [[.10, .50, 60, 90], [.50, .80, 62, 82]], [], 120)
            midi = mido.MidiFile(path)
            tick = mido.second2tick(.515, midi.ticks_per_beat, mido.bpm2tempo(120))
            midi.tracks[2].insert(2, mido.Message("note_on", channel=1, note=60, velocity=70, time=tick))
            midi.tracks[2].insert(3, mido.Message("note_off", channel=1, note=60, time=120))
            midi.save(path)
            before = path.read_bytes()
            frames = StemFrames(np.full(100, 60.), np.ones(100), np.full(100, .12))
            self.assertEqual(connect_groove_tails(path, lambda: frames), 0)
            self.assertEqual(path.read_bytes(), before)

    def test_groove_uses_secondary_bass_in_gaps_and_phrases_recorded_guitar_notes(self):
        with TemporaryDirectory() as directory:
            source, raw, result = [Path(directory) / name for name in ("source.mid", "raw.mid", "result.mid")]
            midi = pretty_midi.PrettyMIDI()
            for program, entries in (
                (24, [(.1, 1.45, 55, 85), (.95, 1.12, 58, 84)]),
                (26, [(1.2, 1.45, 70, 100)]),
                (33, [(1.55, 1.8, 36, 90), (2, 2.5, 36, 85), (3, 3.5, 36, 85)]),
                (38, [(.68, .94, 34, 110), (1.61, 1.77, 38, 110)]),
            ):
                instrument = pretty_midi.Instrument(program)
                instrument.notes.extend(pretty_midi.Note(velocity, pitch, start, end)
                                        for start, end, pitch, velocity in entries)
                midi.instruments.append(instrument)
            midi.write(str(source))
            write_parts(raw, [[1., 1.58, 67, 92]],
                        [[.1, .55, 55, 55], [1.2, 1.45, 70, 55], [1.55, 1.8, 36, 75]], 120)
            phrase_groove_backing(source, raw, result, 120)
            before, after = [pretty_midi.PrettyMIDI(str(path)).instruments for path in (raw, result)]
            self.assertEqual(list(map(str, before[0].notes)), list(map(str, after[0].notes)))
            notes = {note.pitch: note for note in after[1].notes}
            self.assertAlmostEqual(notes[55].end, .95, delta=.006)
            self.assertAlmostEqual(notes[34].start, .68, delta=.006)
            self.assertNotIn(38, notes)
            self.assertEqual(notes[70].velocity, 45)
            self.assertEqual((notes[36].velocity, notes[36].end), (75, before[1].notes[-1].end))

    def test_anime_lightens_high_attacks_without_shortening_held_notes(self):
        with TemporaryDirectory() as directory:
            groove, result = (Path(directory) / name for name in ("groove.mid", "result.mid"))
            lead = [[0., .5, 62, 94], [.6, 1.4, 74, 94], [1.5, 2.4, 75, 81]]
            backing = [[.1, .8, 41, 65], [1.1, 2., 47, 61]]
            write_parts(groove, lead, backing, 120)
            stabilize_anime(groove, lead, result, 120, accent_share=.15)
            before, after = [pretty_midi.PrettyMIDI(str(path)).instruments for path in (groove, result)]
            for old, new in zip(before[0].notes, after[0].notes):
                self.assertEqual((old.start, old.end, old.pitch), (new.start, new.end, new.pitch))
            self.assertEqual([note.velocity for note in after[0].notes], [94, 85, 76])
            self.assertEqual([str(note) for note in before[1].notes],
                             [str(note) for note in after[1].notes])

    def test_anime_accents_have_a_budget_and_protect_the_melody_and_bass(self):
        backing = [[start, start + .55, 48, 64] for start in range(10)]
        lead = [[2.1, 2.5, 64, 100]]
        cover = [
            [0.1, .65, 55, 90], [0.19, .65, 60, 73],
            [1.1, 1.4, 52, 85], [2.14, 2.4, 64, 110],
            [3.1, 3.4, 61, 120], [10.1, 10.4, 55, 120],
        ]
        accents = anime_accents(backing, lead, cover, set(), .15)
        self.assertEqual([(start, pitch) for start, _, pitch, _ in accents], [(.19, 60), (1.1, 52)])
        self.assertTrue(all(end - start <= .320001 and velocity <= 53
                            for start, end, _, velocity in accents))

    def test_steady_anime_keeps_backing_and_only_uses_pitch_matched_lead(self):
        with TemporaryDirectory() as directory:
            groove, result = (Path(directory) / name for name in ("groove.mid", "result.mid"))
            write_parts(groove, [[1.0, 1.5, 64, 89], [2.0, 2.3, 67, 85]],
                        [[.5, .7, 45, 72], [1.2, 1.32, 45, 66], [1.5, 1.8, 52, 58]], 80)
            matched = stabilize_anime(groove, [[1.025, 1.24, 64, 101], [1.02, 1.49, 40, 90]],
                                      result, 80)
            before, after = [pretty_midi.PrettyMIDI(str(path)) for path in (groove, result)]
            right, left = after.instruments
            self.assertEqual(matched, 1)
            self.assertEqual([n.pitch for n in right.notes], [64, 67])
            self.assertAlmostEqual(right.notes[0].start, 1.025, delta=.002)
            self.assertGreater(right.notes[0].end, 1.49)
            self.assertEqual(right.notes[0].velocity, 101)
            self.assertEqual([(n.pitch, n.start, n.end, n.velocity) for n in left.notes],
                             [(n.pitch, n.start, n.end, n.velocity) for n in before.instruments[1].notes])

    def test_connects_a_continuous_vowel_and_protects_a_new_syllable(self):
        frames = StemFrames(np.full(200, 60), np.ones(200), np.zeros(200))
        frames.rms[10:88] = .10
        frames.rms[103:120] = .065
        frames.rms[131:157] = .075
        melody = phrase_stem([[.10, .36, 60], [.36, .63, 60],
                              [1.03, 1.30, 60], [1.30, 1.57, 60]], frames)
        self.assertEqual([note[0] for note in melody], [.10, 1.03, 1.30])
        self.assertAlmostEqual(melody[0][1], .88, places=2)
        self.assertGreater(melody[0][3], melody[1][3])

    def test_bass_preserves_separate_attacks_with_different_release_lengths(self):
        frames = StemFrames(np.zeros(180), np.ones(180), np.zeros(180))
        frames.pitch[10:57], frames.pitch[74:93] = 36, 38
        frames.rms[10:57] = frames.rms[74:93] = .12
        bass = phrase_stem([[.10, .40, 36], [.74, 1.08, 38]], frames, bass=True)
        self.assertEqual([note[0] for note in bass], [.10, .74])
        self.assertAlmostEqual(bass[0][1], .57, places=2)
        self.assertAlmostEqual(bass[1][1], .93, places=2)
        self.assertLess(bass[0][3], bass[1][3])

    def test_keeps_vocal_and_bass_attacks_and_limits_backing(self):
        with TemporaryDirectory() as directory:
            source_path, target_path = (Path(directory) / name for name in ("source.mid", "piano.mid"))
            source = pretty_midi.PrettyMIDI(initial_tempo=82)
            for name, program, pitches, start, end, drum in (
                ("melody", 65, [67], 1.1, 1.52, False),
                ("vocal_harmony", 65, [75], 1.1, 1.4, False),
                ("electric_bass", 33, [35], 1.03, 1.48, False),
                ("distorted_guitar", 30, [71], 1.03, 1.3, False),
                ("electric_guitar_muted", 28, [52, 55, 59, 62, 64, 67], 1.03, 1.6, False),
                ("drums", 0, [38], 1.03, 1.2, True),
            ):
                instrument = pretty_midi.Instrument(program, is_drum=drum, name=name)
                instrument.notes.extend(pretty_midi.Note(90, pitch, start, end) for pitch in pitches)
                source.instruments.append(instrument)
            source.write(str(source_path))
            write_groove_cover(source_path, target_path)
            target = pretty_midi.PrettyMIDI(str(target_path))
            right, left = target.instruments
            self.assertEqual((right.program, left.program), (0, 0))
            self.assertTrue(all(not part.is_drum for part in target.instruments))
            self.assertEqual([note.pitch for note in right.notes], [67])
            self.assertAlmostEqual(right.notes[0].start, 1.1, delta=.004)
            self.assertAlmostEqual(right.notes[0].end, 1.52, delta=.004)
            self.assertEqual(len(left.notes), 4)
            self.assertIn(35, [note.pitch for note in left.notes])
            self.assertNotIn(38, [note.pitch for note in left.notes])
            self.assertNotIn(71, [note.pitch for note in left.notes])
            self.assertTrue(all(abs(note.start - 1.03) < .004 for note in left.notes))
            self.assertTrue(all(note.end < 1.49 for note in left.notes))
