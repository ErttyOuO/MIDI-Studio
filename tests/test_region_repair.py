import copy
import json
from pathlib import Path
from queue import Empty, PriorityQueue
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import mido
import numpy as np

import app
from basic_pitch_workflow import (
    BACKING_REPAIR, VOCAL_REPAIR, check_join, hand_tracks, protect_voice, repair_region, splice_region,
)
from separation import RATE
from transcription import edit_tracks, piano_midi, prepare_audio


class RegionRepairTests(TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.duration = 6
        self.start, self.end = 2, 4
        self.voice = [[.5, .9, 68], [1.8, 2.4, 67], [2.5, 3., 69], [4.05, 4.6, 72]]
        self.backing = [[1.7, 2.06, 36], [2.15, 2.8, 60], [4.04, 4.4, 43], [5., 5.4, 48]]
        self.tracks = hand_tracks(self.voice, self.backing)
        self.original = copy.deepcopy(self.tracks)
        self.predictions = {
            VOCAL_REPAIR: [[1.9, 2.1, 70], [2.2, 2.6, 60], [2.91, 3.3, 66],
                           [3.9, 4.5, 72], [4.0, 4.3, 62]],
            BACKING_REPAIR: [[1.9, 2.1, 45], [2.01, 2.016, 36], [2.016, 2.37, 36],
                             [2.4, 2.8, 69], [2.55, 2.9, 69],
                             *[[2.9, 3.4, pitch] for pitch in (47, 52, 55, 59, 64)],
                             [3.7, 4.5, 43], [3.96, 4.4, 48], [4.0, 4.5, 51]],
        }
        self.stems = tuple(np.full(self.duration * RATE, value, dtype=np.float32) for value in (1, 2))

    def repair(self, action, start=None, end=None):
        start = self.start if start is None else start
        end = self.end if end is None else end
        requested = []

        def predict(audio, preset, *, origin):
            lane = 1 if preset is VOCAL_REPAIR else 2
            self.assertEqual(audio[0], lane)
            self.assertEqual(origin, max(0, round((start - .5) * RATE)) / RATE)
            self.assertEqual(len(audio), min(len(self.stems[0]), round((end + .5) * RATE)) - round(origin * RATE))
            requested.append(preset)
            return self.predictions[preset]

        data = {"action": action, "start": start, "end": end, "revision": 0}
        with (patch("basic_pitch_workflow.read_stems", return_value=self.stems) as cache,
              patch("basic_pitch_workflow.separate") as separate,
              patch("basic_pitch_workflow.predict_notes", side_effect=predict)):
            updated = repair_region(self.folder, self.tracks, data, self.duration, lambda *_: None)
        cache.assert_called_once_with(self.folder, self.duration * RATE)
        separate.assert_not_called()
        self.assertEqual(self.tracks, self.original)
        return updated, requested

    def test_vocal_only_keeps_left_and_protects_both_edges(self):
        updated, requested = self.repair("boost_vocal_keep_rhythm")
        self.assertEqual(requested, [VOCAL_REPAIR])
        self.assertEqual(updated[0], self.original[0])
        self.assertEqual(updated[1]["notes"], [
            [.5, .9, 68], [1.8, 2, 67], [2.91, 3.3, 66], [3.9, 4.05, 72], [4.05, 4.6, 72],
        ])
        self.assert_same_midi_track(self.tracks, updated, 2)

    def test_backing_only_keeps_voice_and_caps_local_polyphony(self):
        updated, requested = self.repair("rebuild_rhythm_keep_vocal")
        self.assertEqual(requested, [BACKING_REPAIR])
        self.assertEqual(updated[1], self.original[1])
        left = updated[0]["notes"]
        self.assertIn([1.7, 2, 36], left)
        self.assertIn([2.01, 2.37, 36], left)
        self.assertNotIn(69, [note[2] for note in left])
        self.assertIn([3.7, 4.04 - .03, 43], left)
        self.assertIn([4.04, 4.4, 43], left)
        self.assertIn([5., 5.4, 48], left)
        self.assertEqual(sum(on <= 2.91 < off for on, off, _ in left), 4)
        self.assert_same_midi_track(self.tracks, updated, 1)
        self.assert_backing_midi(updated)

    def test_both_repairs_and_undo(self):
        updated, requested = self.repair("rebuild_both")
        self.assertEqual(requested, [VOCAL_REPAIR, BACKING_REPAIR])
        self.assertNotEqual(updated, self.tracks)
        self.assert_backing_midi(updated)
        previous = edit_tracks(self.folder, updated, self.tracks, {"action": "undo"}, self.duration, lambda *_: None)
        self.assertEqual(previous, self.original)

    def test_context_is_clamped_at_song_boundaries(self):
        self.predictions[VOCAL_REPAIR] = [[.1, .25, 62]]
        self.repair("boost_vocal_keep_rhythm", 0, .5)
        self.predictions[VOCAL_REPAIR] = [[5.8, 6, 62]]
        self.repair("boost_vocal_keep_rhythm", 5.5, 6)

    def test_rejects_new_left_attack_too_close_to_untouched_suffix(self):
        old = [[4.04, 4.4, 43]]
        self.assertIs(splice_region(old, [[3.98, 4.2, 43]], 2, 4, backing=True), old)

    def test_alignment_moves_new_vocal_without_moving_frozen_left_or_crossing_edges(self):
        (self.folder / "rhythm.json").write_text(json.dumps({
            "alignment": "sixteenth", "beats": [2, 2.5, 3, 3.5, 4],
        }))
        self.predictions[VOCAL_REPAIR] = [
            [2.13, 2.30, 62], [2.149, 2.33, 65], [2.65, 2.95, 66], [3.985, 4.20, 71],
        ]
        updated, _ = self.repair("boost_vocal_keep_rhythm", 2.14, 3.99)
        self.assert_same_midi_track(self.tracks, updated, 2)
        self.assertEqual(updated[1]["notes"], [
            [.5, .9, 68], [1.8, 2.14, 67], [2.149, 2.33, 65],
            [round(2.65 - .025 * .45, 4), round(2.95 - .025 * .45, 4), 66],
            [3.985, 4.05, 71], [4.05, 4.6, 72],
        ])

    def test_alignment_applies_to_new_backing_and_respects_off(self):
        path = self.folder / "rhythm.json"
        self.predictions[BACKING_REPAIR] = [[2.15, 2.48, 50]]
        for alignment, expected in (("sixteenth", round(2.15 - .025 * .45, 4)), ("off", 2.15)):
            with self.subTest(alignment=alignment):
                path.write_text(json.dumps({"alignment": alignment, "beats": [2, 2.5, 3, 3.5, 4]}))
                updated, _ = self.repair("rebuild_rhythm_keep_vocal")
                self.assertEqual(next(note[0] for note in updated[0]["notes"] if note[2] == 50), expected)
                self.assert_same_midi_track(self.tracks, updated, 1)

    def test_guard_is_before_vocal_attack_and_left_can_start_at_vocal_release(self):
        backing = [[2.60, 2.90, 60]]
        voice = protect_voice([[2.40, 2.75, 60], [2.925, 3.10, 60], [2.93, 3.14, 60]],
                              backing, 2, 4)
        self.assertEqual(voice, [[2.40, 2.60, 60], [2.93, 3.14, 60]])
        check_join(voice, backing, 2, 4)
        with self.assertRaises(ValueError):
            check_join([[2.925, 3.10, 60]], backing, 2, 4)

    def test_uses_exact_cached_sample_count_even_if_duration_is_rounded(self):
        sample_count = self.duration * RATE + 1
        audio = np.ones(sample_count, dtype="<f4")
        with patch("transcription.decode_audio", return_value=(audio, False)):
            decoded, duration = prepare_audio(self.folder, lambda *args, **details: self.assertEqual(
                details["sample_count"], sample_count))
        self.assertIs(decoded, audio)
        self.assertEqual(round(duration * RATE), sample_count)
        cache = self.folder / "stems"
        cache.mkdir()
        for name in ("vocals", "accompaniment"):
            audio.tofile(cache / f"{name}.f32")
        data = {"action": "boost_vocal_keep_rhythm", "start": 5.5, "end": 6}
        def predict(section, preset, *, origin):
            self.assertEqual(len(section), sample_count - 5 * RATE)
            return [[5.8, 5.95, 62]]

        with patch("basic_pitch_workflow.predict_notes", new=predict):
            updated = repair_region(self.folder, self.tracks, data, 6.0, lambda *_: None,
                                    sample_count=sample_count)
        self.assertIn([5.8, 5.95, 62], updated[1]["notes"])

    def assert_same_midi_track(self, before, after, index):
        a, b = self.folder / "before.mid", self.folder / "after.mid"
        for path, tracks in ((a, before), (b, after)):
            piano_midi(tracks, path, True, bpm=79.98, arranged=True)
        self.assertEqual(mido.MidiFile(a).tracks[index], mido.MidiFile(b).tracks[index])

    def assert_backing_midi(self, tracks):
        path = self.folder / "backup.mid"
        piano_midi(tracks, path, bpm=79.98, arranged=True)
        midi = mido.MidiFile(path)
        tempo = next(message.tempo for message in midi.tracks[0] if message.type == "set_tempo")
        self.assertFalse(any(message.type == "pitchwheel" for track in midi.tracks for message in track))
        active, attack, tick = {}, {}, 0
        for message in midi.tracks[2]:
            tick += message.time
            if message.type == "note_on":
                self.assertNotIn(message.note, active)
                if message.note in attack:
                    self.assertGreaterEqual((tick - attack[message.note]) * tempo, 65_000 * midi.ticks_per_beat)
                attack[message.note] = active[message.note] = tick
            elif message.type == "note_off":
                self.assertGreaterEqual((tick - active.pop(message.note)) * tempo, 80_000 * midi.ticks_per_beat)
        self.assertFalse(active)


class RegionApiTests(TestCase):
    def test_manual_removal_of_sub_ten_ms_note_preserves_nearby_keys(self):
        tiny = [1., 1.006, 79, 35]
        keep = [1., 1.4, 72, 86]
        tracks = [{"program": 0, "drum": False, "notes": [tiny, keep]}]
        edit = {"action": "delete", "start": 1., "end": 1.006, "program": 0}
        updated = edit_tracks(None, tracks, None, {**edit, "note": tiny}, 2., self.fail)
        self.assertEqual(updated[0]["notes"], [keep])
        self.assertEqual(edit_tracks(None, updated, tracks, {"action": "undo"}, 2., self.fail), tracks)
        with self.assertRaises(ValueError):
            edit_tracks(None, tracks, None, edit, 2., self.fail)
        with self.assertRaises(ValueError):
            edit_tracks(None, updated, None, {**edit, "note": tiny}, 2., self.fail)

    def test_attack_review_requires_original_and_a_valid_selection(self):
        job = {"state": "done", "workflow": "piano_solo", "repair_available": True,
               "duration": 200, "revision": 0}
        edit = {"action": "review_piano_attacks", "revision": 0}
        with (patch.object(app, "JOBS", {"sample": job}), patch.object(app, "TASKS", PriorityQueue()),
              app.APP.test_client() as client):
            def submit(**bounds):
                return client.post("/jobs/sample/edit", json={**edit, **bounds},
                                   headers={"X-MIDI-Studio": "1"})

            self.assertFalse(client.get("/jobs/sample").json["attack_review_available"])
            self.assertEqual(submit(start=4, end=7).status_code, 409)
            job["original"] = True
            self.assertTrue(client.get("/jobs/sample").json["attack_review_available"])
            self.assertEqual(submit().status_code, 400)
            self.assertEqual(submit(start=4, end=100).status_code, 400)
            self.assertEqual(submit(start=4, end=7).status_code, 202)
            self.assertEqual(app.TASKS.get_nowait()[-1], {**edit, "start": 4, "end": 7})

    def test_room_cleanup_supports_whole_song_and_keeps_undo_after_no_op(self):
        note = [.30, .58, 72, 88]
        noisy = [1, 1.05, 79, 35]
        before = [{"program": 0, "notes": [note, noisy], "pedals": [[.2, 1.3]]}]
        job = {"state": "done", "workflow": "piano_solo", "repair_available": True, "tracks": before,
               "duration": 200, "sample_count": 200 * RATE, "revision": 0}
        tasks = PriorityQueue()
        with (TemporaryDirectory() as folder,
              patch.object(app, "WORKSPACE", type("Workspace", (), {"name": folder})),
              patch.object(app, "JOBS", {"sample": job}), patch.object(app, "TASKS", tasks),
              patch("transcription.export_tracks") as export, app.APP.test_client() as client):
            cache = Path(folder) / "sample"
            cache.mkdir()
            np.zeros(job["sample_count"], dtype="<f4").tofile(cache / "piano.f32")

            def submit(action, **region):
                return client.post("/jobs/sample/edit", json={"action": action, "revision": job["revision"], **region},
                                   headers={"X-MIDI-Studio": "1"})

            def work():
                with patch.object(tasks, "get", side_effect=lambda: PriorityQueue.get(tasks, block=False)):
                    with self.assertRaises(Empty):
                        app.worker()

            self.assertEqual(submit("remove_piano_room", start=.2).status_code, 400)
            self.assertEqual(submit("remove_piano_room", start=2, end=180).status_code, 202)
            work()
            self.assertEqual(job["revision"], 0)
            self.assertEqual(submit("remove_piano_room").status_code, 202)
            work()
            self.assertEqual(job["revision"], 1)
            self.assertEqual(job["tracks"][0]["notes"], [note])
            self.assertEqual(job["tracks"][0]["pedals"], before[0]["pedals"])
            self.assertIs(job["undo"], before)
            self.assertEqual(submit("remove_piano_room").status_code, 202)
            work()
            self.assertEqual(job["revision"], 1)
            export.assert_called_once()
            self.assertEqual(submit("undo").status_code, 202)
            work()
            self.assertEqual(job["tracks"], before)

    def test_queues_a_revision_checked_request(self):
        job = {"state": "done", "workflow": "basic_pitch", "repair_available": True,
               "duration": 200, "revision": 4}
        body = {"action": "rebuild_both", "revision": 4, "start": 2.5, "end": 4.8}
        with (patch.object(app, "JOBS", {"sample": job}), patch.object(app, "TASKS", PriorityQueue()),
              app.APP.test_client() as client):
            def post(payload):
                return client.post("/jobs/sample/edit", json=payload, headers={"X-MIDI-Studio": "1"})

            self.assertEqual(post({**body, "revision": 3}).status_code, 409)
            self.assertEqual(post({**body, "end": 100}).status_code, 400)
            response = post(body)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.get_json(), {"accepted": True, "edit_state": "queued", "revision": 4})
            self.assertEqual(app.TASKS.get_nowait()[-1], body)
            self.assertEqual(post(body).status_code, 409)

    def test_failed_job_retry_clears_error_when_queued_running_and_successful(self):
        before = hand_tracks([[.5, .8, 60]], [])
        after = hand_tracks([[.5, .8, 62]], [])
        job = {"state": "done", "workflow": "basic_pitch", "repair_available": True, "tracks": before,
               "duration": 2, "sample_count": 2 * RATE, "revision": 0}
        data = {"action": "boost_vocal_keep_rhythm", "revision": 0, "start": .3, "end": 1.1}
        tasks = PriorityQueue()

        def work():
            # Drain the real worker until its queue is empty, without creating a background thread.
            with patch.object(tasks, "get", side_effect=lambda: PriorityQueue.get(tasks, block=False)):
                with self.assertRaises(Empty):
                    app.worker()

        def succeed(*args, **kwargs):
            self.assertEqual(job["edit_state"], "running")
            self.assertIs(job["edit_error"], False)
            self.assertEqual(kwargs["sample_count"], 2 * RATE)
            return after

        with (patch.object(app, "JOBS", {"sample": job}), patch.object(app, "TASKS", tasks),
              patch.object(app, "gpu_slot") as slot,
              patch("transcription.export_tracks") as export, app.APP.test_client() as client):
            def submit():
                return client.post("/jobs/sample/edit", json=data, headers={"X-MIDI-Studio": "1"})

            with patch("basic_pitch_workflow.repair_region", side_effect=ValueError("測試失敗")):
                self.assertEqual(submit().status_code, 202)
                work()
            self.assertIs(client.get("/jobs/sample").get_json()["edit_error"], True)
            self.assertEqual(job["revision"], 0)
            export.assert_not_called()

            self.assertEqual(submit().status_code, 202)
            self.assertIs(job["edit_error"], False)
            job["edit_error"] = True  # The worker must clear a stale flag independently.
            with patch("basic_pitch_workflow.repair_region", side_effect=succeed):
                work()
            state = client.get("/jobs/sample").get_json()
            self.assertIs(state["edit_error"], False)
            self.assertEqual((state["edit_message"], state["revision"], state["tracks"]),
                             ("段落已更新", 1, after))
            self.assertEqual(slot.call_count, 2)
            self.assertEqual(slot.return_value.__exit__.call_count, 2)
            export.assert_called_once()


if __name__ == "__main__":
    main()
