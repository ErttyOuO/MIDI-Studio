import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import app
from piano_preview import YAMAHA_PREVIEW
from session_cache import clean_cache


class PianoPreviewTests(TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.job_id = "d" * 32
        self.job = {"workflow": "piano_solo", "state": "done", "revision": 1, "duration": 4,
                    "filename": "Example.wav", "undo": [{"program": 0, "notes": []}]}
        mocked_app = patch.multiple(app, WORKSPACE=SimpleNamespace(name=str(self.root)),
                                    JOBS={self.job_id: self.job})
        mocked_app.start()
        self.addCleanup(mocked_app.stop)
        self.client = app.APP.test_client()
        self.url = f"/jobs/{self.job_id}"
        self.folder = self.root / self.job_id
        for revision in (0, 1):
            output = self.folder / f"r{revision}"
            output.mkdir(parents=True)
            (output / "piano.mid").write_bytes(f"midi-{revision}".encode())
            (output / "piano.mp3").write_bytes(f"classic-{revision}".encode())

    def test_yamaha_is_cached_per_revision_and_exports_keep_original_bytes(self):
        def render(folder, duration):
            self.assertEqual(duration, 4)
            (folder / YAMAHA_PREVIEW).write_bytes(b"alternate-" + (folder / "piano.mid").read_bytes())

        with (patch("app.yamaha_available", return_value=True),
              patch("app.render_yamaha_preview", side_effect=render) as preview):
            self.assertTrue(self.client.get(self.url).json["yamaha_preview"])
            with self.client.get(self.url + "/piano-yamaha.mp3?v=0") as old:
                self.assertEqual(old.data, b"alternate-midi-0")
            with self.client.get(self.url + "/piano-yamaha.mp3") as current:
                self.assertEqual(current.data, b"alternate-midi-1")
            with self.client.get(self.url + "/piano-yamaha.mp3", headers={"Range": "bytes=0-3"}) as part:
                self.assertEqual((part.status_code, part.data), (206, b"alte"))
            self.assertEqual(preview.call_count, 2)
            with self.client.get(self.url + "/piano.mid") as midi:
                self.assertEqual(midi.data, b"midi-1")
            with self.client.get(self.url + "/piano.mp3") as classic:
                self.assertEqual(classic.data, b"classic-1")
        state = {self.job_id: {"group": self.job_id, "removed": False, "busy": False}}
        self.assertEqual(clean_cache(self.root, state), (2, 0))
        self.assertEqual((self.folder / "r1/piano.mid").read_bytes(), b"midi-1")
        self.assertEqual((self.folder / "r1/piano.mp3").read_bytes(), b"classic-1")

    def test_indexed_preview_keeps_mp3_packets_and_serves_byte_ranges(self):
        source = self.folder / "r1" / "piano.mp3"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=1.4", "-q:a", "4", str(source)], check=True)
        with self.client.get(self.url + "/piano.m4a?v=1") as response:
            self.assertEqual((response.status_code, response.mimetype), (200, "audio/mp4"))
            self.assertLess(response.data.index(b"moov"), response.data.index(b"mdat"))
        indexed = source.with_suffix(".seek.m4a")
        def packets(path):
            return subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a:0",
                                            "-show_packets", "-show_data_hash", "sha256", "-show_entries",
                                            "packet=data_hash", "-of", "csv=p=0", str(path)])
        import re
        hashes = re.compile(rb"SHA256:[0-9a-f]{64}")
        expected = hashes.findall(packets(source))
        self.assertGreater(len(expected), 10)
        self.assertEqual(expected, hashes.findall(packets(indexed)))
        with (patch("app.subprocess.run", side_effect=AssertionError("unexpected remux")),
              self.client.get(self.url + "/piano.m4a?v=1", headers={"Range": "bytes=0-7"}) as part):
            self.assertEqual((part.status_code, part.data), (206, indexed.read_bytes()[:8]))
        self.assertFalse((self.folder / "r0" / indexed.name).exists())
        state = {self.job_id: {"group": self.job_id, "removed": False, "busy": False}}
        self.assertEqual(clean_cache(self.root, state), (1, 0))
        self.assertFalse(indexed.exists())
        self.assertTrue(source.is_file())

    def test_unavailable_tone_does_not_block_the_classic_preview(self):
        with patch("app.yamaha_available", return_value=False):
            self.assertFalse(self.client.get(self.url).json["yamaha_preview"])
            self.assertEqual(self.client.get(self.url + "/piano-yamaha.mp3").status_code, 503)
            with self.client.get(self.url + "/piano.mp3") as classic:
                self.assertEqual(classic.data, b"classic-1")
        self.job["workflow"] = "groove_beta"
        self.assertEqual(self.client.get(self.url + "/piano-yamaha.mp3").status_code, 404)
