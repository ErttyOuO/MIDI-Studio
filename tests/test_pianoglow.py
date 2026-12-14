from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

import mido
import numpy as np
import soundfile as sf

import app
from pianoglow import (DEFAULTS, PREVIEW_RATE, build_package, mix_settings, mix_tone,
                       prepare_preview, preview_chunk, ready_mix, ready_preview)
from song_library import write_record



class PianoGlowTests(TestCase):
    def test_live_mix_stream_keeps_layers_sample_aligned_and_guards_the_revision(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            job_id = "f" * 32
            folder = root / job_id
            cache = folder / "pianoglow"
            stems = cache / "stems"
            stems.mkdir(parents=True)
            rate = PREVIEW_RATE
            levels = {"piano": (1000, 1000), "drums": (2000, 4000),
                      "bass": (3000, 3000), "other": (5000, 5000)}
            for name in ("drums", "bass", "other"):
                audio = np.zeros((64, 2), dtype=np.int16)
                audio[19] = levels[name]
                sf.write(stems / (name + ".flac"), audio, rate, subtype="PCM_16")

            def piano(_exports, destination, _tone):
                audio = np.zeros((80, 2), dtype=np.int16)
                audio[19] = levels["piano"]
                sf.write(destination, audio, rate)
                return -3.

            with patch("pianoglow.render_piano_layer", side_effect=piano):
                result = prepare_preview(folder, 2, "yamaha", None, lambda *_: None, lambda: None)
            self.assertEqual(ready_preview(cache, 2, "yamaha")["adjustment"], -3.)
            self.assertIsNone(ready_preview(cache, 1, "yamaha"))
            data = preview_chunk(cache, 2, "yamaha", 0)
            sources = np.frombuffer(data, dtype="<i2").reshape(4, 80, 2)
            self.assertEqual(result["frames"], 80)
            self.assertEqual(set(result["peaks"]), {"drums", "bass", "other"})
            self.assertEqual(np.flatnonzero(np.any(sources, axis=(0, 2))).tolist(), [19])
            np.testing.assert_array_equal(sources[:, 19], [[1000, 1000], [2220, 3780], [3000, 3000], [5000, 5000]])

            job = {"state": "done", "workflow": "groove_beta", "revision": 2, "original": True}
            base = f"/jobs/{job_id}/pianoglow/preview"
            with (patch.multiple(app, JOBS={job_id: job}, WORKSPACE=SimpleNamespace(name=directory)),
                  app.APP.test_client() as client):
                self.assertEqual(client.get(base + "?tone=yamaha").json["peaks"], result["peaks"])
                self.assertEqual(client.get(base + "/yamaha/2/0").data, data)
                self.assertEqual(client.get(base + "/yamaha/1/0").status_code, 404)
                self.assertEqual(client.get(base + "/yamaha/2/1").status_code, 404)
                self.assertEqual(client.post(base, json={"tone": "yamaha", "revision": 2}).status_code, 403)

    def test_gain_validation(self):
        self.assertEqual(mix_settings(DEFAULTS), DEFAULTS)
        for settings in ({"piano": 10}, DEFAULTS | {"drums": True}, DEFAULTS | {"drums": 19},
                         dict.fromkeys(DEFAULTS)):
            with self.assertRaises(ValueError):
                mix_settings(settings)

    def test_tone_validation_checks_soundfont_availability(self):
        with patch("pianoglow.yamaha_available", return_value=False):
            self.assertEqual(mix_tone("classic"), "classic")
            for tone in ("yamaha", "other", None, {}):
                with self.subTest(tone=tone), self.assertRaises(ValueError):
                    mix_tone(tone)

    def test_piano_solo_default_uses_yamaha_and_keeps_legacy_classic_cache_usable(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            job_id, token = "e" * 32, "d" * 32
            folder = root / job_id
            cache, revision = folder / "pianoglow", folder / "r0"
            cache.mkdir(parents=True)
            revision.mkdir()
            (folder / "input").touch()
            for artifact in (revision / "piano.mid", revision / "piano.mp3",
                             cache / f"{token}.wav", cache / f"{token}.zip"):
                artifact.touch()
            write_record(cache / "latest.json",
                         {"state": "ready", "token": token, "revision": 0, "settings": DEFAULTS})
            job = {"state": "done", "workflow": "piano_solo", "revision": 0, "original": True}
            data = {"revision": 0, "settings": DEFAULTS}
            url = f"/jobs/{job_id}/pianoglow"
            headers = {"X-MIDI-Studio": "1"}
            with (patch.multiple(app, WORKSPACE=SimpleNamespace(name=directory),
                                 JOBS={job_id: job}, GLOW_TASKS={}),
                  patch("app.yamaha_available", return_value=True),
                  patch("pianoglow.yamaha_available", return_value=True),
                  patch("app.threading.Thread") as worker, app.APP.test_client() as client):
                self.assertEqual(client.get(url).json["default_tone"], "yamaha")
                classic = client.post(url, headers=headers, json=data | {"tone": "classic"})
                self.assertEqual((classic.status_code, classic.json["token"]), (200, token))
                worker.assert_not_called()
                yamaha = client.post(url, headers=headers, json=data)
                self.assertEqual(yamaha.status_code, 202)
                self.assertEqual(yamaha.json["tone"], "yamaha")
                self.assertNotEqual(yamaha.json["token"], token)
                worker.assert_called_once()

    @skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_package_reuses_score_and_enabled_aligned_audio(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            base = folder / "r2"
            base.mkdir()
            midi = mido.MidiFile()
            midi.add_track("Piano").append(mido.Message("note_on", note=60))
            midi.save(base / "piano.mid")
            rate = 44100
            samples = np.arange(rate) / rate
            piano = (.10 * np.sin(2 * np.pi * 300 * samples) * (samples >= .25)).astype("float32")
            sf.write(base / "score.wav", np.column_stack([piano, piano]), rate)
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(base / "score.wav"), str(base / "piano.mp3")],
                           capture_output=True, check=True)
            stems = folder / "pianoglow/stems"
            stems.mkdir(parents=True)
            for name, frequency in (("drums", 180), ("bass", 120), ("other", 555), ("vocals", 700)):
                signal = .1 * np.sin(2 * np.pi * frequency * samples) * (samples >= .25)
                # Put a high drum partial in only one channel to exercise the stereo mix.
                right = signal + .06 * np.sin(2 * np.pi * 10000 * samples) * (samples >= .25) if name == "drums" else signal
                sf.write(stems / f"{name}.flac", np.column_stack([signal, right]), rate, subtype="PCM_24")
            settings = {"piano": 0, "drums": 0, "other": None, "bass": None}
            token = "c" * 32
            def render(score, output, duration):
                self.assertEqual(score, base / "piano.mid")
                self.assertAlmostEqual(duration, .85)
                shutil.copyfile(base / "score.wav", output)
            with patch("transcription.render_midi", side_effect=render):
                result = build_package(folder, 2, token, settings, None, "測試歌曲", lambda *_: None, lambda: None)
            self.assertEqual(ready_mix(folder / "pianoglow", 2), result)
            self.assertIsNone(ready_mix(folder / "pianoglow", 3))
            with ZipFile(folder / f"pianoglow/{token}.zip") as package:
                self.assertEqual(package.read("測試歌曲.mid"), (base / "piano.mid").read_bytes())
                preview = folder / f"pianoglow/{token}.wav"
                self.assertEqual(package.read("測試歌曲 - Audio Override.wav"), preview.read_bytes())
                self.assertEqual(set(package.namelist()), {
                    "測試歌曲.mid", "測試歌曲 - Audio Override.wav", "測試歌曲 - 使用說明.txt"})
                guide = package.read("測試歌曲 - 使用說明.txt").decode("utf-8-sig")
                self.assertIn("輸出總音量  -6 dB", guide)
                self.assertIn("「播放器中的歌曲」只帶入譜面", guide)
            audio, rate = sf.read(preview, dtype="float32")
            self.assertEqual((rate, len(audio)), (44100, 44100))
            self.assertLess(np.max(np.abs(audio[:round(.22 * rate)])), .001)
            band = abs(np.fft.rfft(audio[:, 0] * np.hanning(len(audio))))
            self.assertGreater(min(band[180], band[300]), 400)
            self.assertLess(max(band[180], band[300]), 620)
            self.assertLess(max(band[120], band[555], band[700]), 10)
            right_band = abs(np.fft.rfft(audio[:, 1] * np.hanning(len(audio))))
            self.assertGreater(right_band[10000], band[10000] * 5)
            self.assertGreater(right_band[10000], 110)
            self.assertLess(right_band[10000], 220)

            with (patch("pianoglow.yamaha_available", return_value=True),
                  patch("pianoglow.yamaha_font", return_value=folder / "yamaha.sf2"),
                  patch("transcription.render_midi") as render,
                  patch("pianoglow.yamaha_gain", return_value=-4.) as gain):
                render.side_effect = lambda score, output, duration, **_: shutil.copyfile(base / "score.wav", output)
                result = build_package(folder, 2, token, settings, None, "測試歌曲", lambda *_: None,
                                       lambda: None, tone="yamaha")
                self.assertEqual(render.call_args.kwargs["soundfont"], folder / "yamaha.sf2")
                gain.assert_called_once()
                self.assertEqual(result["tone"], "yamaha")
            with ZipFile(folder / f"pianoglow/{token}.zip") as package:
                self.assertEqual(package.read("測試歌曲.mid"), (base / "piano.mid").read_bytes())
                self.assertEqual(package.read("測試歌曲 - Audio Override.wav"), preview.read_bytes())
                self.assertIn("CC BY 3.0", package.read("測試歌曲 - 使用說明.txt").decode("utf-8-sig"))
