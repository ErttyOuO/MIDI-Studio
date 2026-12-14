from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import song_library
from session_cache import clean_cache, measure_cache


class SongLibraryTests(TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.original = "a" * 32
        self.preview = "b" * 32
        self.source = "c" * 32
        self.segment = "d" * 32

    def save(self, job_id, **values):
        folder = self.root / job_id
        folder.mkdir(exist_ok=True)
        song_library.save_job(self.root, job_id,
                              {"filename": "測試", "state": "done", "percent": 100,
                               "workflow": "piano_solo", "revision": 0} | values)
        return folder

    def test_restores_preview_group_edit_snapshot_and_long_source(self):
        notes = [{"program": 0, "notes": [[0, .5, 60]]}]
        folder = self.save(self.original, completed_at=100, completed_version="v0.2.15",
                           revision=1, tracks=notes, undo=notes, working=True, edit_state="queued")
        (folder / "r1").mkdir()
        (folder / "r1" / "piano.mp3").write_bytes(b"preview")
        self.save(self.preview, workflow="groove_beta", submitted_at=2,
                  arranged_from=self.original, preview_range=(1, 3))
        long_folder = self.root / ("long-" + self.source)
        long_folder.mkdir()
        (long_folder / "source").touch()
        song_library.write_record(long_folder / "source.json", {"duration": 100})
        self.save(self.segment, source_clip=(self.source, 5, 10), segment_id="clip")
        jobs, sources = song_library.restore(self.root)
        root = jobs[self.original]
        self.assertEqual(root["previews"]["groove_beta", 1, 3], self.preview)
        self.assertEqual((root["completed_at"], root["completed_version"]), (100, "v0.2.15"))
        self.assertEqual((root["revision"], root["undo"], root["edit_state"]), (1, notes, ""))
        self.assertNotIn("working", root)
        self.assertEqual(jobs[self.segment]["source_clip"], (self.source, 5, 10))
        self.assertEqual(sources[self.source]["clips"], {"clip": self.segment})

    def test_removal_survives_reopening_and_cleanup_keeps_live_records(self):
        folder = self.save(self.original)
        (folder / "groove.mid").write_bytes(b"scratch")
        (folder / "r0").mkdir()
        (folder / "r0" / "piano.mid").write_bytes(b"saved")
        self.save(self.preview, removed=True)
        state = {self.original: {"group": self.original, "removed": False, "busy": False},
                 self.preview: {"group": self.preview, "removed": True, "busy": False}}
        used = measure_cache(self.root, state, ())
        self.assertEqual(used["jobs"][self.original]["temporary_bytes"], 7)
        self.assertEqual(clean_cache(self.root, state), (1, 0))
        self.assertTrue((folder / "r0" / "piano.mid").is_file())
        self.assertTrue(song_library.restore(self.root)[0][self.preview]["removed"])

    def test_orphaned_processing_is_shown_as_interrupted(self):
        self.save(self.original, state="queued")
        jobs, _ = song_library.restore(self.root)
        self.assertEqual(jobs[self.original]["stage"], "上次轉錄中斷")
