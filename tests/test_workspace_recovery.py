"""Regression cases for recovery, import and editing with an isolated song library."""
from pathlib import Path
from queue import PriorityQueue, Empty
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import uuid

import app
import song_library
import midi_library
from tests.test_long_audio import audio_fixture


class WorkspaceRecoveryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.multiple(app, WORKSPACE=temp, LIBRARY=self.root,
                                         JOBS={}, TASKS=PriorityQueue(), PREP_TASKS=PriorityQueue(),
                                         LONG_SOURCES={}))
        self.client = app.APP.test_client()
        self.headers = {"X-MIDI-Studio": "1"}

    def upload(self):
        return self.client.post("/jobs", data={"audio": (audio_fixture(), "短曲.wav")},
                                headers=self.headers).json["id"]

    def test_failed_preparation_retains_reason_after_restart(self):
        key = self.upload()
        with patch("transcription.prepare_audio_cache", side_effect=ValueError("解碼失敗")):
            app.prepare_job(app.PREP_TASKS.get_nowait())
        restored = song_library.restore(self.root)[0][key]
        self.assertEqual(restored["error"], "解碼失敗")
        self.assertEqual(restored["state"], "error")
        self.assertNotIn("working", restored)
        self.assertTrue((self.root / key / "input").is_file())

    def test_incomplete_record_cannot_block_other_songs(self):
        good, bad = self.upload(), self.upload()
        song_library.save_job(self.root, bad, dict(app.JOBS[bad], state="done", tracks=[{"notes": []}]))
        jobs, _ = song_library.restore(self.root)
        self.assertIn(good, jobs)
        self.assertEqual(jobs[bad]["state"], "error")
        self.assertTrue((self.root / bad / "input").is_file())

    def test_incomplete_group_metadata_does_not_break_startup(self):
        good, bad = self.upload(), self.upload()
        song_library.save_job(self.root, bad, dict(app.JOBS[bad], submitted_at=None, arranged_from=[],
                                                   source_clip=["bad"], preview_range=2))
        jobs, _ = song_library.restore(self.root)
        self.assertIn(good, jobs)
        self.assertEqual(jobs[bad]["state"], "error")
        self.assertNotIn("source_clip", jobs[bad])

    def test_malformed_variant_does_not_break_job_list(self):
        good, bad = self.upload(), self.upload()
        song_library.save_job(self.root, bad, dict(app.JOBS[bad], workflow=[], state="done",
                                                   tracks=None, arranged_from=good, submitted_at=10**400))
        jobs, _ = song_library.restore(self.root)
        with patch.object(app, "JOBS", jobs):
            self.assertEqual(self.client.get("/jobs").status_code, 200)
            self.assertEqual(jobs[bad]["state"], "error")
            self.assertNotIn("arranged_from", jobs[bad])
            self.assertIn(good, jobs)

    def test_removed_song_cannot_queue_edits_from_stale_tab(self):
        key = self.upload()
        app.JOBS[key].update(state="done", tracks=[], revision=0)
        url = "/jobs/" + key
        self.client.delete(url, headers=self.headers)
        self.assertEqual(self.client.post(url+"/edit", headers=self.headers,
                                          json={"action": "undo", "revision": 0}).status_code, 404)
        self.assertEqual(self.client.post(url+"/bind-audio", headers=self.headers,
                                          data={"audio": (audio_fixture(), "舊分頁.wav")}).status_code, 404)
        self.assertTrue(app.TASKS.empty())
        self.assertNotIn("binding_pending", app.JOBS[key])

    def test_preview_at_exact_minimum_length(self):
        self.assertEqual(app.preview_bounds(.02, .03, .03), (.02, .03))
        self.assertEqual(app.preview_bounds(.02, .03), (.02, .03))
        with self.assertRaises(ValueError):
            app.preview_bounds(.021, .03)

    def test_retry_after_removed_clip_returns_visible_job(self):
        key = self.client.post("/long-sources", data={"audio": (audio_fixture(), "組曲.wav")},
                               headers=self.headers).json["id"]
        data = dict(title="片段", start=.1, end=.5, segment_id=uuid.uuid4().hex)
        def send():
            return self.client.post(f"/long-sources/{key}/segments", headers=self.headers, json=data).json["id"]
        first = send()
        self.assertEqual(send(), first)
        self.client.delete("/jobs/"+first, headers=self.headers)
        second = send()
        self.assertNotEqual(first, second)
        self.assertEqual(send(), second)
        self.assertEqual(song_library.restore(self.root)[1][key]["clips"][data["segment_id"]], second)

    def test_add_note_to_empty_piano_and_undo(self):
        key = self.upload()
        job = app.JOBS[key]
        job.update(state="done", revision=0, tracks=[], duration=2., bpm=120)
        def run(edit):
            self.assertEqual(self.client.post(f"/jobs/{key}/edit", headers=self.headers, json=edit).status_code, 202)
            with patch.object(app.TASKS, "get", side_effect=[app.TASKS.get_nowait(), Empty()]):
                with self.assertRaises(Empty):
                    app.worker()
            self.assertFalse(job.get("edit_error"), job.get("edit_message"))
        run(dict(action="add", start=.2, end=.7, pitch=62, program=0, revision=0))
        self.assertEqual(job["tracks"][0]["notes"], [[.2, .7, 62, 90]])
        self.assertTrue((self.root/key/"r1/piano.mp3").is_file())
        run(dict(action="undo", revision=1))
        self.assertEqual(job["tracks"], [])

    def test_missing_binding_does_not_block_midi_import(self):
        with patch.object(midi_library, "ROOT", self.root):
            folder = self.root / "key"
            folder.mkdir()
            midi_library.save_binding("key", {"file": "audio-lost", "name": "舊錄音"})
            self.assertIsNone(midi_library.get_binding("key"))
            self.assertTrue((folder / "binding.json").exists())
            (folder / "binding.json").write_text("{", encoding="utf8")
            self.assertIsNone(midi_library.get_binding("key"))

