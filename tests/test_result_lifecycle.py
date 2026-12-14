"""Regression tests for choosing existing results, editing and restoring a library."""
from pathlib import Path
from queue import Empty, PriorityQueue
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import app
import song_library
from tests.test_long_audio import audio_fixture


class ResultLifecycleTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.multiple(app, WORKSPACE=temp, LIBRARY=self.root, JOBS={},
                                         LONG_SOURCES={}, PREP_TASKS=PriorityQueue(), TASKS=PriorityQueue()))
        self.client = app.APP.test_client()
        self.headers = {"X-MIDI-Studio": "1"}

    def ready(self, preview=False):
        data = {"audio": (audio_fixture(), "原曲.wav")}
        if preview:
            data.update(preview_start=".25", preview_end="1.25")
        key = self.client.post("/jobs", headers=self.headers, data=data).json["id"]
        app.commit_job(key, app.JOBS[key], state="done", revision=0, tracks=[], duration=2., original=True)
        return key

    def post(self, key, action, **kwargs):
        return self.client.post(f"/jobs/{key}/{action}", headers=self.headers, **kwargs)

    def make_new(self, key):
        return self.post(key, "regenerate").json["id"]

    def mark_done(self, key):
        app.commit_job(key, app.JOBS[key], state="done", revision=0, tracks=[])

    def test_cancelled_regeneration_keeps_completed_version(self):
        key = self.ready()
        newer = self.make_new(key)
        self.assertEqual(self.make_new(key), newer)
        self.post(newer, "cancel")
        self.assertEqual(self.post(key, "arrange?workflow=piano_solo").json["id"], key)
        self.assertEqual(len(app.JOBS), 2)

    def test_failed_regeneration_after_restart_finds_latest_success(self):
        key = self.ready()
        good = self.make_new(key)
        self.mark_done(good)
        bad = self.make_new(good)
        app.commit_job(bad, app.JOBS[bad], state="error")
        app.JOBS, _ = song_library.restore(self.root)
        variants = self.client.get(f"/jobs/{key}").json["analysis_variants"]
        self.assertEqual(variants["piano_solo"]["id"], good)
        self.assertEqual(app.JOBS[bad]["state"], "error")

    def test_removed_preview_reuses_original_span_only(self):
        key = self.ready(preview=True)
        newer = self.make_new(key)
        self.client.delete(f"/jobs/{newer}", headers=self.headers)
        app.JOBS, _ = song_library.restore(self.root)
        query = "arrange?workflow=piano_solo&preview_start=.25&preview_end="
        self.assertEqual(self.post(key, query+"1.25").json["id"], key)
        self.assertNotEqual(self.post(key, query+"1.5").json["id"], key)

    def test_remove_does_not_expose_removed_job_or_download(self):
        key = self.ready()
        (self.root/key/"original.mp3").write_bytes(b"audio")
        self.client.delete(f"/jobs/{key}", headers=self.headers)
        for suffix in ("", "/original.mp3"):
            with self.subTest(path=suffix), self.client.get(f"/jobs/{key}{suffix}") as r:
                self.assertEqual(r.status_code, 404)
        self.assertTrue((self.root/key/"input").exists())

    def test_missing_undo_track_fields_do_not_break_current_result(self):
        key = self.ready()
        app.commit_job(key, app.JOBS[key], undo=[{}])
        app.JOBS, _ = song_library.restore(self.root)
        r = self.client.get(f"/jobs/{key}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json["state"], "done")
        self.assertFalse(r.json["can_undo"])

    def test_corrupt_binding_does_not_break_job_status(self):
        key = self.ready()
        app.commit_job(key, app.JOBS[key], workflow="midi_import", binding="broken")
        app.JOBS, _ = song_library.restore(self.root)
        r = self.client.get(f"/jobs/{key}")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json["bound_audio_name"])

    def test_binding_write_waits_for_durable_job(self):
        with patch.object(app.midi_library, "ROOT", self.root/"midi"):
            folder = app.midi_library.ROOT/"score"
            folder.mkdir(parents=True)
            old = {"file": "old", "name": "舊錄音.wav"}
            (folder/"old").touch()
            app.midi_library.save_binding("score", old)
            base = self.ready()
            app.JOBS[base].update(workflow="midi_import", midi_key="score", binding=old)
            new = self.post(base, "bind-audio", data={"audio": (audio_fixture(), "新錄音.wav")}).json["id"]
            save = song_library.save_job

            def fail_commit(root, key, record):
                if record.get("state") == "done":
                    raise OSError("mocked storage failure")
                save(root, key, record)

            with (patch.object(app.TASKS, "get", side_effect=[app.TASKS.get_nowait(), Empty()]),
                  patch.object(app.midi_library, "render_import", return_value=[]),
                  patch.object(song_library, "save_job", side_effect=fail_commit),
                  patch.object(app.traceback, "print_exc"), self.assertRaises(Empty)):
                app.worker()
            self.assertEqual(app.JOBS[new]["state"], "error")
            self.assertEqual(app.midi_library.get_binding("score"), old)
            self.assertTrue((folder/"old").exists())

    def test_invalid_note_container_isolated_on_restart(self):
        key, good = self.ready(), self.ready()
        app.commit_job(key, app.JOBS[key], tracks=[{"program": 0, "notes": None}])
        folder = self.root/key/"r0"
        folder.mkdir()
        (folder/"piano.mp3").touch()
        restored, _ = song_library.restore(self.root)
        self.assertEqual(restored[key]["state"], "error")
        self.assertEqual(restored[good]["state"], "done")
        self.assertTrue((folder/"piano.mp3").exists())

    def test_missing_variant_never_falls_back_to_different_song(self):
        key, other = self.ready(), self.ready()
        failed = self.make_new(key)
        self.post(failed, "cancel")
        self.assertEqual(self.client.get("/jobs").json[0]["analysis_variants"]["piano_solo"]["id"], key)
        self.client.delete(f"/jobs/{key}", headers=self.headers)
        self.assertNotEqual(self.client.get(f"/jobs/{failed}").json["analysis_variants"]["piano_solo"]["id"], other)

    def test_abandoned_revision_does_not_block_edit_retry(self):
        key = self.ready()
        abandoned = self.root/key/"r1"
        abandoned.mkdir()
        (abandoned/"piano.mid").write_bytes(b"old uncommitted")
        edit = dict(action="add", revision=0, program=0, pitch=64, start=.4, end=.8)
        self.assertEqual(self.post(key, "edit", json=edit).status_code, 202)
        with patch.object(app.TASKS, "get", side_effect=[app.TASKS.get_nowait(), Empty()]):
            with self.assertRaises(Empty):
                app.worker()
        self.assertEqual(app.JOBS[key]["revision"], 1)
        self.assertTrue((abandoned/"piano.mid").read_bytes().startswith(b"MThd"))
        self.assertTrue(any(p.read_bytes() == b"old uncommitted" for p in (self.root/key).glob("*/piano.mid")))
        self.assertEqual(song_library.restore(self.root)[0][key]["revision"], 1)

