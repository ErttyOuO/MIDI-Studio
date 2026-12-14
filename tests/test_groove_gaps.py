import shutil
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import mido
import numpy as np
import pretty_midi

from groove_cover import write_parts
from groove_gaps import fill_gaps, gap_candidates, pitch_supported
from separation import RATE
from tsumugi_workflow import GROOVE_VOCAL_FRAMES, arrange_cover


def tone(audio, start, end, pitch, gain=.12):
    section = audio[round(start * RATE):round(end * RATE)]
    hz = 440 * 2 ** ((pitch - 69) / 12)
    section += gain * np.sin(2 * np.pi * hz * np.arange(len(section)) / RATE)


class GrooveGapTests(TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)
        self.source = self.folder / "source.mid"
        self.base = self.folder / "groove.mid"
        self.stems = tuple(np.zeros(7 * RATE, dtype=np.float32) for _ in range(3))
        raw = pretty_midi.PrettyMIDI()
        for name, program, pitches in [
            ("strings", 48, [(.1, .8, 50), (1.4, 2.7, 48), (1.5, 2.7, 67), (2.8, 3.4, 62),
                             (3.6, 3.9, 63), (4.18, 4.6, 46), (5.2, 5.65, 51)]),
            ("vocal_harmony", 0, [(1.4, 2.2, 49)]),
            ("drums", 0, [(1.4, 2.2, 40)]),
        ]:
            part = pretty_midi.Instrument(program, name=name, is_drum=name == "drums")
            part.notes = [pretty_midi.Note(80, key, a, b) for a, b, key in pitches]
            raw.instruments.append(part)
        raw.write(str(self.source))
        write_parts(self.base, [[2., 2.5, 55, 91]], [[0., 1., 45, 68], [4., 5., 50, 66], [5.7, 6.6, 51, 64]], 100)

    def test_only_evidenced_gap_is_changed_and_existing_hands_keep_their_events(self):
        before = mido.MidiFile(self.base)
        original_left = pretty_midi.PrettyMIDI(str(self.base)).instruments[1].notes
        candidates = gap_candidates(self.source, self.base, 7., 100)
        self.assertEqual([c[1] for c in candidates], [48, 67, 62, 63])
        vocals, _, other = self.stems
        tone(other, 1.4, 2.7, 48)
        tone(other, 1.5, 2.7, 67)
        tone(vocals, 2.8, 3.4, 62, .5)
        tone(other, 2.8, 3.4, 62, .008)
        tone(other, 3.6, 3.9, 70)
        self.assertEqual(fill_gaps(self.base, candidates, self.stems, 7.), 2)
        after = mido.MidiFile(self.base)
        self.assertEqual(after.tracks[:2], before.tracks[:2])
        left = pretty_midi.PrettyMIDI(str(self.base)).instruments[1].notes
        self.assertEqual([str(n) for n in left if n.pitch in (45, 50, 51)], list(map(str, original_left)))
        upper = next(n for n in left if n.pitch == 55)
        self.assertAlmostEqual(upper.end, 1.97, delta=.002)

    def test_false_evidence_leaves_entire_file_intact(self):
        before = self.base.read_bytes()
        candidates = gap_candidates(self.source, self.base, 7., 100)
        self.assertEqual(fill_gaps(self.base, candidates, self.stems, 7.), 0)
        self.assertEqual(before, self.base.read_bytes())
        vocals, bass, _ = self.stems
        tone(bass, 1.1, 2.1, 37)
        self.assertTrue(pitch_supported(bass, vocals, 1.25, 2., 37))
        self.assertFalse(pitch_supported(bass, vocals, 1.25, 2., 49))

    def test_existing_short_rests_skip_separation_for_cached_arrangement(self):
        write_parts(self.base, [[0, 1., 68, 90]], [[i, i + .45, 46, 60] for i in range(7)], 100)
        with patch("groove_cover.isolated_song", side_effect=AssertionError("unnecessary separation")):
            result = arrange_cover(self.folder, None, 7., lambda *a, **k: None, False, 0, None)
        self.assertEqual(result.read_bytes(), self.base.read_bytes())

    def test_tail_review_reuses_cached_vocal_features(self):
        right = [[.20, .50, 68, 90], [.50, .85, 70, 88]]
        write_parts(self.base, right, [[i, i + .45, 46, 60] for i in range(7)], 100)
        frames = np.array([[68.] * 700, [1.] * 700, [.12] * 700], dtype=np.float32)
        np.save(self.folder / GROOVE_VOCAL_FRAMES, frames)
        details = {}
        with patch("groove_cover.isolated_song", side_effect=AssertionError("unnecessary separation")):
            result = arrange_cover(self.folder, None, 7., lambda *_, **info: details.update(info), False, 0, None)
        self.assertEqual(details["groove_vocal_tails"], 1)
        self.assertEqual(mido.MidiFile(result).tracks[2], mido.MidiFile(self.base).tracks[2])

    def test_shared_analysis_names_the_selected_arrangement(self):
        def separate(_audio, progress, **_options):
            progress("Groove · 分離人聲與貝斯", 60, device="GPU")
            raise InterruptedError

        self.base.unlink()
        with patch("groove_cover.isolated_song", side_effect=separate):
            for steady, label in ((True, "穩定伴奏"), (False, "Groove")):
                with self.subTest(steady=steady):
                    events = []
                    def report(stage, percent, **detail):
                        events.append((stage, percent, detail))
                    with self.assertRaises(InterruptedError):
                        arrange_cover(self.folder, None, 7., report, steady, 0, None)
                    self.assertEqual(events[0], (label + " · 準備人聲與貝斯分析", 66 if steady else 55, {}))
                    self.assertEqual(events[1][0], label + " · 分離人聲與貝斯")
                    self.assertEqual(events[1][2], {"device": "GPU"})

    def test_cached_base_matches_fresh_path_without_running_pitch_models_again(self):
        saved = self.base.read_bytes()
        tone(self.stems[2], 1.4, 2.7, 48)
        def report(*args, **kwargs):
            pass
        with (patch("groove_cover.isolated_song", side_effect=lambda *_, **__: nullcontext(self.stems)) as separate,
              patch("groove_cover.analyze_stems") as analyze):
            cached = arrange_cover(self.folder, None, 7., report, False, 0, None).read_bytes()
            analyze.assert_not_called()
            self.assertEqual(self.base.read_bytes(), saved)
            backup = self.folder / "fixture.mid"
            self.base.rename(backup)
            def rebuild(_source, target, **kwargs):
                shutil.copyfile(backup, target)
                return 100
            with patch("groove_cover.write_groove_cover", side_effect=rebuild):
                fresh = arrange_cover(self.folder, None, 7., report, False, 0, None)
            self.assertEqual(fresh.read_bytes(), cached)
            self.assertEqual(separate.call_count, 2)
            analyze.assert_called_once()
            self.assertNotEqual(cached, saved)

    def test_cached_arrangement_is_playable_when_optional_stems_are_unavailable(self):
        messages = {}
        with patch("groove_cover.isolated_song", side_effect=OSError("stem unavailable")), self.assertLogs("tsumugi_workflow"):
            result = arrange_cover(self.folder, None, 7., lambda *_, **kw: messages.update(kw),
                                   False, 0, None)
        self.assertIn("separationNotice", messages)
        self.assertEqual(result.read_bytes(), self.base.read_bytes())

    def test_dense_source_chord_adds_at_most_two_pitches(self):
        pitches = (45, 49, 52, 55)
        for key in pitches:
            tone(self.stems[2], 1.5, 2.5, key, .06)
        notes = [(1.5, key, 2.5, 80, False) for key in pitches]
        self.assertEqual(fill_gaps(self.base, notes, self.stems, 7.), 2)
