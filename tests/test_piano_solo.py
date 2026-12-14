from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

import mido
import numpy as np

from accompaniment import progressive_piano
from piano_attacks import edit_piano_touch, refine_articulation, review_attacks
from piano_decay import merge_decaying_repeats
from piano_fast import repair_fast_notes
from piano_room import remove_room_notes
from piano_solo import PIANO_MODEL, clean_piano, repair_piano, write_piano
from separation import RATE


def attacks(path):
    elapsed = 0
    notes = []
    for msg in mido.MidiFile(path):
        elapsed += msg.time
        if msg.type == "note_on" and msg.velocity:
            notes.append((round(elapsed, 5), msg.note, msg.velocity))
    return sorted(notes)


def piano_tone(onset, strength, pitch=72):
    time = np.arange(2 * RATE) / RATE - onset
    after = np.maximum(0, time)
    envelope = np.minimum(after / .004, 1) * np.exp(-after / .22)
    hz = 440 * 2 ** ((pitch - 69) / 12)
    partials = sum(np.sin(2 * np.pi * hz * harmonic * time) / harmonic for harmonic in range(1, 7))
    return (envelope * partials * strength).astype(np.float32)


class PianoSoloTests(TestCase):
    def test_articulation_preserves_a_quiet_upper_turn_and_removes_confirmed_fragments(self):
        notes = [[.1, .5, 77, 87], [.49, .66, 79, 50], [.52, .62, 77, 54], [1., 1.13, 82, 45]]
        with (patch("piano_room.remove_room_notes", return_value=notes[:-1]),
              patch("piano_attacks.review_attacks", return_value=notes[:-1]),
              patch("piano_attacks.attack_evidence", return_value=lambda *_: None)):
            result, discarded, joined = refine_articulation(notes, np.zeros((1, 2)), origin=0, start=0, end=2)
        self.assertEqual((result, discarded, joined), (notes[:-1], 1, 0))

    def test_articulation_joins_fading_lanes_and_checks_very_short_keys(self):
        def support(onset, _):
            attacks = {
                .52: ([True, True, False, False, False, False], [6., 0., 0., 0., 0., 0.], True),
                1.10: ([True, True, False, False, False, False], [24., 19., 0., 0., 0., 0.], False),
                1.5: ([True, True, False, False, False, False], [15., 13., 0., 0., 0., 0.], False),
                1.92: ([True, True, False, False, False, False], [19., 14., 0., 0., 0., 0.], False),
                2.5: ([False]*6, [0.]*6, False),
            }
            tone, rises, prior = attacks[onset]
            return True, np.array([tone, tone]), prior, np.array([rises, rises])

        original = [[.1, .5, 45, 85], [.52, 1., 45, 43],
                    [1.1, 1.115, 84, 80], [1.102, 1.27, 72, 88],
                    [1.5, 1.515, 70, 82], [1.6, 1.9, 71, 81], [1.92, 2.3, 71, 57],
                    [2.5, 2.514, 36, 27]]
        with (patch("piano_attacks.attack_evidence", return_value=support),
              patch("piano_attacks._has_phase_attack", return_value=False)):
            result, discarded, joined = refine_articulation(original, np.zeros((1, 2)),
                                                            origin=0, start=0, end=3)
        self.assertEqual((discarded, joined), (2, 1))
        self.assertEqual(result, [[.1, 1., 45, 85], original[3], original[4], original[5], original[6]])
        self.assertEqual(original[0][1], .5)

    def test_sparse_high_decay_keeps_final_soft_restrike(self):
        time = np.arange(2 * RATE) / RATE
        freq = 440 * 2 ** ((96 - 69) / 12)
        def tone(at, strength):
            age = np.maximum(0, time - at)
            return strength * np.minimum(age / .005, 1) * np.exp(-age / .62) * np.sin(2*np.pi*freq*age)

        fade = tone(.2, .10)
        stereo = np.column_stack((fade, .8*fade + tone(1.11, .07)))
        notes = [[.2, .68, 96, 80], [.69, .88, 96, 34], [.89, 1.10, 96, 30], [1.11, 1.4, 96, 45]]
        result, _, joined = refine_articulation(notes, stereo, origin=0, start=0, end=2)
        self.assertEqual(joined, 2)
        self.assertEqual(result, [[.2, 1.10, 96, 80], notes[-1]])

    def test_live_preview_uses_verified_notes_for_sound_and_roll(self):
        from unittest.mock import Mock
        from piano_solo import run_piano

        notes = [[1., 2., 72, 73], [2.01, 3., 72, 30]]
        checked = [[1., 3., 72, 73]]
        audio = np.zeros(14 * RATE, dtype=np.float32)
        def infer(_, *, preview):
            preview({}, 0, 0, 10)
            return notes, [], PIANO_MODEL

        with (TemporaryDirectory() as tmp,
              patch("transcription.prepare_audio", return_value=(audio, 14)),
              patch("piano_solo.infer_piano", side_effect=infer),
              patch("piano_solo.piano_events", return_value=(notes, [])),
              patch("piano_solo.merge_decaying_repeats", side_effect=lambda n, *_args, **_kw: n),
              patch("piano_solo.verify_piano_articulation", return_value=(checked, 0, 1)),
              patch("piano_solo.write_piano") as write,
              patch("transcription.render_midi"), patch("piano_solo.subprocess.run"),
              patch("piano_solo.load_rhythm", return_value={"bpm":120, "rhythmSource":"mixture"}),
              patch("transcription.export_tracks")):
            report = Mock()
            run_piano(Path(tmp), report, prepared=True)
            self.assertEqual(write.call_args.args[0][0]["notes"], checked)
            self.assertEqual(next(c.kwargs["live_notes"] for c in report.call_args_list
                                  if "live_notes" in c.kwargs), checked)

    def test_live_frames_stitch_like_official_inference(self):
        from piano_transcription_inference import PianoTranscription

        frames = np.arange(5 * 1001).reshape(5, 1001, 1)
        piano = SimpleNamespace(frames_per_second=100, segment_samples=10 * RATE, model=None,
                                classes_num=1, onset_threshold=.3, offset_threshod=.3,
                                frame_threshold=.1, pedal_offset_threshold=.2)
        piano.enframe = lambda audio, size: PianoTranscription.enframe(piano, audio, size)
        published = []
        with (patch("piano_transcription_inference.pytorch_utils.forward",
                    side_effect=[{"notes": block[None]} for block in frames]),
              patch("piano_transcription_inference.utilities.RegressionPostProcessor") as decoder):
            decoder.return_value.output_dict_to_midi_events.return_value = ([], [])
            result = progressive_piano(piano, np.zeros(29 * RATE),
                                       lambda output, *span: published.append((span, output)))
        expected = PianoTranscription.deframe(piano, frames)
        np.testing.assert_array_equal(result["output_dict"]["notes"], expected)
        self.assertEqual([span for span, _ in published], [(0, 0, 10), (7, 10, 20)])
        np.testing.assert_array_equal(published[1][1]["output_dict"]["notes"], expected[700:2200])

    def test_room_review_finds_late_retriggers_without_removing_a_real_weak_note(self):
        anchor = [.30, .53, 72, 90]
        candidate = [1.05, 1.25, 72, 38]
        bounds = {"origin": 0, "start": .8, "end": 1.5, "room_candidates": {tuple(candidate)}}
        base = piano_tone(.30, .25)
        stereo = np.column_stack([base, .75 * base])
        notes = [anchor, candidate]
        self.assertIs(review_attacks(notes, stereo, origin=0, start=.8, end=1.5), notes)
        self.assertEqual(review_attacks(notes, stereo, **{**bounds, "room_candidates": set()}), [anchor])
        stereo[:, 1] += piano_tone(1.05, .026)
        self.assertIs(review_attacks(notes, stereo, **bounds), notes)

    def test_room_review_attributes_a_short_false_note_to_the_chord_that_produced_it(self):
        upper = [.50, .90, 81, 90]
        candidate = [.506, .517, 62, 36]
        notes = [upper, candidate]
        base = piano_tone(.50, .24, 81)
        stereo = np.column_stack([base, base])
        bounds = {"origin": 0, "start": .4, "end": .8, "room_candidates": set()}
        self.assertEqual(review_attacks(notes, stereo, **bounds), [upper])
        stereo[:, 1] += piano_tone(.506, .02, 62)
        self.assertIs(review_attacks(notes, stereo, **bounds), notes)

    def test_attack_review_distinguishes_a_one_channel_restrike_from_decay(self):
        original = [.30, .62, 72, 90]
        candidate = [.634, .9, 72, 39]
        outside = [1.22, 1.40, 75, 70]
        notes = [original, candidate, outside]
        bounds = {"origin": 0, "start": .58, "end": .85}
        base = piano_tone(.30, .25)
        decay = np.column_stack([base, .75 * base])
        self.assertEqual(review_attacks(notes, decay, **bounds), [original, outside])

        for channel in (0, 1):
            renewed = decay.copy()
            renewed[:, channel] += piano_tone(.634, .035)
            self.assertIs(review_attacks(notes, renewed, **bounds), notes)
        self.assertIs(review_attacks(notes, decay, origin=0, start=.65, end=.85), notes)

    def test_touch_review_softens_verified_repeats_and_preserves_a_real_weak_octave(self):
        def strike(onset, strength):
            time = np.arange(2 * RATE) / RATE - onset
            age = np.maximum(0, time)
            envelope = np.minimum(age / .004, 1) * np.exp(-age / .22)
            partials = sum(weight * np.sin(2 * np.pi * 523.25113 * i * time)
                           for i, weight in enumerate((1, .25, .06, .047, .008, .0003), 1))
            return envelope * strength * partials

        notes = [[.22, .52, 72, 80], [.71, 1.02, 72, 82], [1.26, 1.85, 72, 82],
                 [1.263, 1.35, 84, 74], [1.8, 1.87, 81, 58]]
        piano = strike(.22, .23) + strike(.71, .20) + strike(1.26, .18)
        audio = np.column_stack((piano, .82 * piano))
        bounds = {"start": .13, "end": 1.7, "origin": 0}
        fixed, softened, removed = edit_piano_touch(notes, audio, **bounds)
        self.assertEqual((softened, removed), (2, 1))
        self.assertEqual([item[:3] for item in fixed], [item[:3] for item in notes if item[2] != 84])
        self.assertEqual(fixed[0], notes[0])
        self.assertEqual(fixed[-1], notes[-1])
        self.assertEqual(edit_piano_touch(fixed, audio, **bounds), (fixed, 0, 0))
        self.assertEqual(edit_piano_touch(notes, audio, origin=0, start=1.3, end=1.7), (notes, 0, 0))
        self.assertEqual(edit_piano_touch(notes, np.zeros_like(audio), **bounds), (notes, 0, 0))

        for channel in (0, 1):
            octave = audio.copy()
            octave[:, channel] += piano_tone(1.263, .013, 84)
            retained, _, removed = edit_piano_touch(notes, octave, **bounds)
            self.assertEqual(removed, 0)
            self.assertIn(notes[3], retained)

    def test_fast_phrase_restores_only_a_supported_attack_and_trims_the_run(self):
        time = np.arange(2 * RATE) / RATE

        def strike(onset, pitch, duration=.07):
            phase = time - onset
            elapsed = np.maximum(0, phase)
            envelope = np.minimum(1, elapsed / .005) * np.clip((duration - elapsed) / .025, 0, 1)
            frequency = 440 * 2 ** ((pitch - 69) / 12)
            harmonics = sum(np.sin(2 * np.pi * h * frequency * phase) / h for h in range(1, 7))
            return .12 * envelope * harmonics

        bass = [.26, 1.2, 47, 83]
        bass_neighbor = [.26, .7, 50, 78]
        tail = [1.05, 1.7, 64, 92]
        outside = [1.45, 1.97, 74, 81]
        phrase = [[.35, .9, 73, 82], [.51, .87, 74, 89], [.65, 1.4, 73, 75],
                  [.77, 1.4, 74, 80], [.96, 1.3, 69, 90]]
        notes = [bass_neighbor, bass, *phrase, tail, outside]
        candidates = [[.58, .64, 71, 85], [.87, 1.2, 73, 64]]
        audio = sum(strike(onset, pitch) for onset, _, pitch, _ in [*phrase, tail, outside])
        audio += strike(.87, 73, .065)
        bounds = {"origin": 0, "start": .3, "end": 1.36}
        repaired, added, trimmed = repair_fast_notes(notes, candidates, audio, **bounds)
        self.assertEqual((added, trimmed), (1, 5))
        self.assertIn([.87, .954, 73, 64], repaired)
        self.assertEqual(repaired[:2], [bass_neighbor, bass])
        for original in (bass, tail, outside):
            self.assertIn(original, repaired)
        self.assertIn([.65, .764, 73, 75], repaired)
        self.assertFalse(any(note[0] == .58 for note in repaired))
        self.assertEqual(repair_fast_notes(repaired, candidates, audio, **bounds), (repaired, 0, 0))
        self.assertIs(repair_fast_notes(notes, candidates, np.zeros_like(audio), **bounds)[0], notes)

    def test_room_cleanup_rejects_a_tail_and_preserves_a_softer_real_strike(self):
        first = [.30, .57, 72, 87]
        echo = [.60, .76, 72, 41]
        quiet_key = [.95, 1.10, 72, 38]
        speck = [1.60, 1.64, 79, 35]
        notes = [first, echo, quiet_key, speck]
        audio = piano_tone(.30, .22) + piano_tone(.95, .035)
        after = remove_room_notes(notes, audio)
        self.assertEqual(after, [first, quiet_key])
        self.assertEqual(remove_room_notes(after, audio), after)
        self.assertEqual(remove_room_notes(notes, audio, region=(.56, .85)), [first, quiet_key, speck])

    def test_polyphonic_export_keeps_short_notes_retriggers_and_velocity(self):
        notes = [[1, 1.18, note, 50 + note % 20] for note in range(43, 47)]
        notes += [[1, 1.18, note, 70 + note % 20] for note in range(60, 65)]
        notes += [[1.05, 1.11, 60, 95], [1.07, 1.25, 28, 91], [1.08, 1.12, 96, 70]]
        track = {"notes": notes, "pedals": [[.9, 1.3]]}
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            one, two = folder / "single.mid", folder / "hands.mid"
            write_piano([track], one, 120, hands=False)
            write_piano([track], two, 120, hands=True)
            self.assertEqual(len(attacks(one)), len(notes))
            self.assertEqual(attacks(one), attacks(two))
            self.assertIn((1.05, 60, 95), attacks(two))
            hands = mido.MidiFile(two).tracks[1:]
            self.assertTrue(all(e.note >= 60 for e in hands[0] if e.type == "note_on"))
            self.assertTrue(all(e.note < 60 for e in hands[1] if e.type == "note_on"))
            for part in hands:
                self.assertEqual([e.value for e in part if e.type == "control_change"], [127, 0])
        self.assertIn([1, 1.05, 60, 70], clean_piano(notes))

    def test_decay_joins_only_the_extra_attacks_and_preserves_first_velocity(self):
        original = [[.30, .59, 72, 85], [.60, .79, 72, 40], [.80, .96, 72, 28], [.82, .96, 64, 39]]
        merged = merge_decaying_repeats(original, piano_tone(.30, .20))
        self.assertEqual(merged, [[.30, .96, 72, 85], [.82, .96, 64, 39]])
        self.assertEqual(len(original), 4)
        self.assertEqual(original[0][1], .59)

    def test_a_real_quiet_reattack_and_missing_acoustic_evidence_keep_their_notes(self):
        notes = [[.30, .59, 72, 96], [.60, .84, 72, 36]]
        audio = piano_tone(.30, .24) + piano_tone(.60, .065)
        self.assertEqual(merge_decaying_repeats(notes, audio), notes)
        self.assertEqual(merge_decaying_repeats(notes, np.zeros_like(audio)), notes)

    def test_quiet_restrike_can_change_upper_partials_while_the_fundamental_fades(self):
        time = np.arange(2 * RATE) / RATE
        frequency = 440 * 2 ** ((76 - 69) / 12)

        def strike(onset, weights, damping):
            elapsed = np.maximum(time - onset, 0)
            envelope = np.minimum(elapsed / .004, 1) * np.exp(-elapsed / damping)
            return envelope * sum(
                weight * np.sin(2 * np.pi * frequency * harmonic
                                * (1 + .00048 * harmonic ** 2) * (time - onset))
                for harmonic, weight in enumerate(weights, 1)
            )

        notes = [[.30, .59, 76, 90], [.60, .84, 76, 50]]
        decay = strike(.30, [.4, .18, .018, .003, .01, 0], .21)
        soft_attack = strike(.60, [.001, .001, .015, 0, .015, 0], .045)
        self.assertEqual(merge_decaying_repeats(notes, decay), [[.30, .84, 76, 90]])
        self.assertEqual(merge_decaying_repeats(notes, decay + soft_attack), notes)
        stereo = np.column_stack((decay + soft_attack, decay))
        self.assertEqual(refine_articulation(notes, stereo, origin=0, start=0, end=2)[0], notes)

    def test_region_can_extend_the_prior_attack_without_removing_a_repeat_outside_it(self):
        notes = [[10.30, 10.59, 72, 88], [10.60, 10.79, 72, 38], [10.80, 10.96, 72, 30]]
        merged = merge_decaying_repeats(notes, piano_tone(.30, .20), origin=10, region=(10.60, 10.75))
        self.assertEqual(merged, [[10.30, 10.79, 72, 88], [10.80, 10.96, 72, 30]])

    def test_local_redraw_joins_a_decay_to_the_untouched_preceding_attack(self):
        track = {"program": 0, "notes": [[.3, .59, 72, 85], [.60, .79, 72, 40], [.8, .96, 72, 31]],
                 "pedals": [[.29, 1.2]]}

        def predict(audio, *, origin):
            return [[.60, .79, 72, 40]], [], PIANO_MODEL

        details = {}
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            piano_tone(.30, .20).tofile(folder / "piano.f32")
            with patch("piano_solo.infer_piano", new=predict):
                redrawn = repair_piano(folder, [track], {"start": .55, "end": .75}, 2,
                                       lambda *_, **info: details.update(info))[0]
        self.assertEqual(redrawn["notes"], [[.30, .79, 72, 85], [.8, .96, 72, 31]])
        self.assertEqual(redrawn["pedals"], track["pedals"])
        self.assertEqual(details["piano_decay_joins"], 1)

    def test_local_repair_uses_raw_context_and_keeps_other_chord_tones(self):
        track = {"program": 0, "name": "Piano", "drum": False,
                 "notes": [[.9, 1.5, 60, 72], [1.3, 1.8, 67, 77], [2.03, 2.4, 60, 80]],
                 "pedals": [[.6, 2.6]]}

        def predict(audio, *, origin):
            self.assertEqual((len(audio), origin), (2 * RATE, .5))
            return [[.95, 1.2, 50, 80], [1.07, 2.2, 60, 90], [1.08, 1.12, 81, 86],
                    [2.0, 2.2, 63, 75]], [], "Test"

        with TemporaryDirectory() as folder:
            folder = Path(folder)
            np.ones(3 * RATE, dtype="<f4").tofile(folder / "piano.f32")
            with patch("piano_solo.infer_piano", new=predict):
                repaired = repair_piano(folder, [track], {"start": 1., "end": 2.}, 3, lambda *a, **k: None,
                                        sample_count=3 * RATE)[0]
        self.assertEqual(repaired["notes"], [
            [.9, 1.07, 60, 72], [1.07, 2.03, 60, 90], [1.08, 1.12, 81, 86], [2.03, 2.4, 60, 80],
        ])
        self.assertEqual(repaired["pedals"], track["pedals"])

    def test_unified_region_uses_original_when_an_older_job_has_no_cache(self):
        from wave import open as open_wave
        from tests.test_piano_verify import recording

        predicted = [[.25, .75, 59, 43]]
        saved = {"notes": [[.27, .77, 59, 42], [.82, .95, 64, 60]], "pedals": [[.1, .97]]}
        with TemporaryDirectory() as folder:
            job = Path(folder)
            stereo = recording([(.25, 60, .12), (.82, 64, .12)])
            with open_wave(str(job / "input"), "wb") as wave:
                wave.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
                wave.writeframes((stereo * 32767).astype("<i2").tobytes())
            with patch("piano_solo.infer_piano", return_value=(predicted, [], PIANO_MODEL)) as infer:
                repaired = repair_piano(job, [saved], {"start": .15, "end": .78}, 1, lambda *a, **k: None)
            infer.assert_called_once()
        self.assertEqual(repaired[0]["notes"], [[.25, .75, 60, 43], saved["notes"][1]])
        self.assertEqual(repaired[0]["pedals"], saved["pedals"])


if __name__ == "__main__":
    main()
