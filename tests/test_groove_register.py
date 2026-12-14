from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import mido
import numpy as np
import pretty_midi

from groove_cover import write_parts
from groove_register import note_spans, restore_chord_tails, shade_backing_attacks, vocal_activity, voice_first
from separation import RATE


class GrooveRegisterTests(TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "groove.mid"

    def render(self, voice, backing):
        write_parts(self.path, [list(n) + [89] for n in voice],
                    [list(n) + [61] for n in backing], 120)
        return mido.MidiFile(self.path)

    def test_voicing_preserves_vocals_meta_bass_and_instrumental_break(self):
        old = self.render([(1, 2, 64), (4, 5, 55)], [
            (0, .5, 75), (.6, 1.3, 71), (1.35, 1.85, 70), (1.35, 1.92, 42),
            (1.5, 1.95, 73), (1.5, 1.95, 61), (2.4, 3.6, 74), (4, 5, 75)])
        audio = np.zeros(6 * RATE, np.float32)
        audio[RATE:2*RATE] = .1
        mask = vocal_activity(audio)
        self.assertEqual(voice_first(self.path, lambda: mask, set()), 3)
        new = mido.MidiFile(self.path)
        self.assertEqual(new.tracks[:2], old.tracks[:2])
        before, after = [note_spans(m.tracks[2]) for m in (old, new)]
        self.assertTrue(set(n for n in before if n[2] in (42, 61, 74, 75)) <= set(after))
        self.assertIn((576, 960, 71), after)  # pickup releases on the sung entry
        a, b, _ = next(n for n in before if n[2] == 70)
        self.assertIn((a, b, 58), after)
        self.assertFalse(any(n[2] == 73 for n in after))  # lower octave already occupied
        saved = self.path.read_bytes()
        self.assertEqual(voice_first(self.path, lambda: mask, set()), 0)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_breath_and_bass_from_gap_recovery(self):
        self.render([(0, .45, 51), (.6, 1, 52)], [(.48, .58, 72), (.65, .95, 54)])
        before = note_spans(mido.MidiFile(self.path).tracks[2])
        bass = next(n for n in before if n[2] == 54)
        voice_first(self.path, lambda: np.ones(50, dtype=bool), {(bass[0], bass[2])})
        after = note_spans(mido.MidiFile(self.path).tracks[2])
        self.assertEqual(after, [bass])

    def test_sustained_chord_requires_recorded_pitch_through_the_rest(self):
        self.render([(1.6, 2, 69)], [(0, 1.2, 57)])
        source = Path(self.path.parent) / "source.mid"
        score = pretty_midi.PrettyMIDI()
        organ = pretty_midi.Instrument(16)
        organ.notes.append(pretty_midi.Note(80, 57, 0, 1.8))
        score.instruments.append(organ)
        score.write(str(source))
        before = self.path.read_bytes()
        silence = np.zeros(2 * RATE, dtype=np.float32)
        tone = .1 * np.sin(2 * np.pi * 220 * np.arange(2 * RATE) / RATE)
        interrupted = tone.copy()
        interrupted[int(1.4 * RATE):int(1.6 * RATE)] = 0
        for inactive in (silence, interrupted):
            restore_chord_tails(self.path, source, lambda: (silence, silence, inactive), set())
            self.assertEqual(self.path.read_bytes(), before)
        restore_chord_tails(self.path, source, lambda: (silence, silence, tone), set())
        self.assertEqual(note_spans(mido.MidiFile(self.path).tracks[2]), [(0, 1536, 57)])

    def test_sustained_keyboard_carries_through_melody_and_bass(self):
        midi = self.render([(2.0, 2.7, 68)], [(0, 1.85, 57), (1.7, 2.6, 42),
                                               (2.2, 2.31, 66), (2.8, 3.2, 59)])
        source = self.path.with_name("source.mid")
        score = pretty_midi.PrettyMIDI()
        organ = pretty_midi.Instrument(16)
        organ.notes.extend((pretty_midi.Note(80, 57, 0, 2.55),
                           pretty_midi.Note(80, 59, 2.8, 3.6)))
        score.instruments.append(organ)
        score.write(str(source))
        silence = np.zeros(4 * RATE, np.float32)
        held = .1 * np.sin(2 * np.pi * 220 * np.arange(4 * RATE) / RATE)
        restore_chord_tails(self.path, source, lambda: (silence, silence, silence), set())
        self.assertEqual(mido.MidiFile(self.path).tracks, midi.tracks)
        restore_chord_tails(self.path, source, lambda: (silence, silence, held), set())
        edited = mido.MidiFile(self.path)
        self.assertEqual(edited.tracks[:2], midi.tracks[:2])
        original = note_spans(midi.tracks[2])
        expected = [(a, b if key != 57 else 2448, key) for a, b, key in original]
        self.assertEqual(note_spans(edited.tracks[2]), expected)

    def test_noncompeting_vocal_preserves_the_high_pickup_until_pitch_drops(self):
        old = self.render([(0, .6, 76), (.6, 1, 64)], [(.2, .9, 72)])
        left = note_spans(old.tracks[2])
        self.assertEqual(voice_first(self.path, lambda: np.ones(50, dtype=bool), set()), 1)
        result = mido.MidiFile(self.path)
        self.assertEqual(result.tracks[:2], old.tracks[:2])
        self.assertEqual(note_spans(result.tracks[2]), [(left[0][0], 576, 72)])


    def test_bass_driven_accent_keeps_clear_attack_and_protects_bass(self):
        before = self.render([(1.2, 1.6, 69)], [(.65, .9, 40), (1, 1.35, 40),
                                                (1, 1.35, 55), (1, 1.15, 75),
                                                (1.22, 1.38, 72), (1.4, 1.7, 40),
                                                (2, 2.3, 75)])
        source = self.path.with_name("source.mid")
        score = pretty_midi.PrettyMIDI()
        bass = pretty_midi.Instrument(33)
        drums = pretty_midi.Instrument(0, is_drum=True)
        bass.notes = [pretty_midi.Note(80, 40, t, t + .2) for t in (.65, 1., 1.4)]
        drums.notes = [pretty_midi.Note(100, 36, t, t + .05) for t in (1., 1.22)]
        score.instruments.extend((bass, drums))
        score.write(str(source))
        t = np.arange(3 * RATE) / RATE
        other = .06 * np.sin(2 * np.pi * pretty_midi.note_number_to_hz(55) * t) * (t >= 1.)
        for key, start in ((72, 1.22), (75, 2.)):
            other += .12 * np.sin(2 * np.pi * pretty_midi.note_number_to_hz(key) * t) * (t >= start)
        silence = np.zeros_like(other)
        self.assertEqual(shade_backing_attacks(self.path, source, lambda: (silence, silence, other), set()), 1)
        after = mido.MidiFile(self.path)
        self.assertEqual(before.tracks[:2], after.tracks[:2])
        self.assertEqual(note_spans(after.tracks[2]),
                         [n for n in note_spans(before.tracks[2]) if (n[0], n[2]) != (960, 75)])
        velocities = [msg.velocity for msg in after.tracks[2] if msg.type == "note_on" and msg.velocity]
        velocities_before = [msg.velocity for msg in before.tracks[2] if msg.type == "note_on" and msg.velocity]
        self.assertEqual(velocities, velocities_before[:3] + velocities_before[4:])
