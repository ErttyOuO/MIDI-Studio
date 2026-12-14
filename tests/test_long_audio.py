import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, PriorityQueue
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import unquote
import uuid
import wave

import mido
import numpy as np
from werkzeug.datastructures import MultiDict

import app
from long_audio import clip_name, source_duration, write_audio
from transcription import prepare_audio, prepare_audio_cache, read_section


def audio_fixture():
    rate = 16000
    time = np.arange(rate) / rate
    signal = np.concatenate([np.sin(2 * np.pi * pitch * time) for pitch in (440, 660)])
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setparams((1, 2, rate, 0, "NONE", ""))
        target.writeframes((16000 * signal).astype("<i2").tobytes())
    buffer.seek(0)
    return buffer


class LongAudioTests(TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        globals_patch = patch.multiple(app, WORKSPACE=scratch, JOBS={}, LONG_SOURCES={}, TASKS=PriorityQueue(),
                                       PREP_TASKS=PriorityQueue())
        globals_patch.start()
        self.addCleanup(globals_patch.stop)
        self.client = app.APP.test_client()
        self.header = {"X-MIDI-Studio": "1"}

    def upload(self):
        response = self.client.post("/long-sources", data={"audio": (audio_fixture(), "串燒.wav")},
                                    headers=self.header)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(response.json["duration"], 2)
        return response.json["id"]

    def segment(self, source, **options):
        data = {"segment_id": uuid.uuid4().hex, "title": "歌名", "start": .1, "end": .9, **options}
        return self.client.post(f"/long-sources/{source}/segments", json=data, headers=self.header)

    def test_multiple_clips_reuse_source_in_order_and_retry_is_idempotent(self):
        source = self.upload()
        key = uuid.uuid4().hex
        first = self.segment(source, title="第一首", credit="頻道", segment_id=key)
        second = self.segment(source, title="第二首", credit="頻道", start=1, end=1.8, workflow="tsumugi_v2")
        self.assertEqual(first.status_code, 202)
        self.assertEqual(second.status_code, 202)
        self.assertEqual(self.segment(source, segment_id=key).json, first.json)
        first_id, second_id = first.json["id"], second.json["id"]
        self.assertEqual([app.PREP_TASKS.get_nowait()[2] for _ in range(2)], [first_id, second_id])
        self.assertTrue(app.PREP_TASKS.empty())
        self.assertEqual(list(self.root.glob("long-*/source")), [app.source_folder(source) / "source"])
        status1 = self.client.get(f"/jobs/{first_id}").json
        status2 = self.client.get(f"/jobs/{second_id}").json
        self.assertEqual((status1["workflow"], status2["workflow"]), ("piano_solo", "tsumugi_v2"))
        self.assertEqual([job["filename"] for job in self.client.get("/jobs").json],
                         ["第一首 - 頻道", "第二首 - 頻道"])

    def test_bounds_and_download_basename(self):
        source = self.upload()
        for options in ({"start": -1}, {"end": 2.5}, {"start": True}, {"title": " . "},
                        {"start": 1, "end": 1}, {"workflow": "auto"}, {"workflow": "basic_pitch"}):
            with self.subTest(options=options):
                self.assertEqual(self.segment(source, **options).status_code, 400)
        response = self.segment(source, title="A:B. 版本", credit="作者", start=1, end=2.1)
        self.assertEqual(response.status_code, 202)
        job = response.json["id"]
        self.assertEqual(app.JOBS[job]["source_clip"], (source, 1, 2))
        self.assertEqual(response.json["filename"], "A：B. 版本 - 作者")
        app.JOBS[job].update(state="done", revision=0)
        revision = self.root / job / "r0"
        revision.mkdir()
        (revision / "piano.mid").write_bytes(b"MThd")
        exported = self.client.get(f"/jobs/{job}/piano.mid")
        self.addCleanup(exported.close)
        self.assertEqual(exported.status_code, 200)
        self.assertIn("A：B. 版本 - 作者.mid", unquote(exported.headers["Content-Disposition"]))
        self.assertEqual(clip_name("CON.錄音"), "_CON.錄音")

    def test_note_text_uses_exported_midi_tempo_and_the_requested_revision(self):
        response = self.client.post("/jobs", data={"audio": (audio_fixture(), "輕音.wav")},
                                    headers=self.header)
        job_id = response.json["id"]
        app.JOBS[job_id].update(state="done", revision=1)
        for revision, velocity in ((0, 77), (1, 49)):
            midi = mido.MidiFile(type=1, ticks_per_beat=480)
            conductor = midi.add_track("Conductor")
            conductor.append(mido.MetaMessage("set_tempo", tempo=500000))
            conductor.append(mido.MetaMessage("set_tempo", tempo=1000000, time=480))
            hand = midi.add_track("Right Hand")
            hand.append(mido.Message("program_change", channel=1, program=42))
            hand.append(mido.Message("control_change", channel=1, control=64, value=127, time=240))
            hand.append(mido.Message("note_on", channel=1, note=69, velocity=velocity))
            hand.append(mido.Message("note_on", channel=1, note=69, velocity=0, time=480))
            folder = self.root / job_id / f"r{revision}"
            folder.mkdir()
            midi.save(folder / "piano.mid")
        for query, velocity in (("", 49), ("?v=0", 77)):
            with self.client.get(f"/jobs/{job_id}/piano.txt{query}") as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "text/plain")
                self.assertIn("輕音-piano.txt", unquote(response.headers["Content-Disposition"]))
                text = response.get_data(as_text=True)
                self.assertIn("1\tRight Hand\n", text)
                self.assertIn("0.500000\t480\t0\t\ttempo_bpm\t60.000000\n", text)
                self.assertIn("0.250000\t240\t1\t1\tsustain_cc64\t127\n", text)
                self.assertIn(f"0.250000\t1.000000\t0.750000\t69\t{velocity}\t1\t1\t42\t240\t720\n", text)
        self.assertEqual(self.client.get(f"/jobs/{job_id}/piano.txt?v=2").status_code, 404)

    def test_standard_import_defaults_to_piano_regardless_of_filename(self):
        response = self.client.post("/jobs", data={"audio": (audio_fixture(), "remember.wav")},
                                    headers=self.header)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.client.get(f"/jobs/{response.json['id']}").json["workflow"], "piano_solo")
        for legacy in ("auto", "basic_pitch", "yourmt3"):
            with self.subTest(workflow=legacy):
                response = self.client.post("/jobs", headers=self.header, data={
                    "audio": (audio_fixture(), "remember.wav"), "workflow": legacy,
                })
                self.assertEqual(response.status_code, 400)

    def test_arrangement_queues_once_and_preserves_the_piano_result(self):
        upload = self.client.post("/jobs", data={"audio": (audio_fixture(), "輕音.wav")},
                                  headers=self.header)
        piano_id = upload.json["id"]
        source = self.root / piano_id / "input"
        original = source.read_bytes()
        route = f"/jobs/{piano_id}/arrange"
        self.assertEqual(self.client.post(route, headers=self.header).status_code, 409)
        app.JOBS[piano_id].update(state="done", revision=2)
        self.assertEqual(self.client.post(route).status_code, 403)
        result = self.client.post(route, headers=self.header)
        self.assertEqual(result.status_code, 202)
        arranged_id = result.json["id"]
        self.assertEqual(self.client.post(route, headers=self.header).json["id"], arranged_id)
        self.assertEqual(self.client.get(f"/jobs/{piano_id}").json["arrangement_state"], "queued")
        self.assertEqual(app.JOBS[arranged_id]["workflow"], "tsumugi_v2")
        self.assertEqual(app.JOBS[arranged_id]["arranged_from"], piano_id)
        self.assertEqual(app.JOBS[piano_id]["revision"], 2)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual([app.PREP_TASKS.get_nowait()[2] for _ in range(2)], [piano_id, arranged_id])
        self.assertTrue(app.PREP_TASKS.empty())
        app.JOBS[arranged_id].update(state="error")
        self.assertNotEqual(self.client.post(route, headers=self.header).json["id"], arranged_id)

    def test_arrangement_reuses_the_original_long_audio_range(self):
        segment = self.segment(self.upload(), title="片段", credit="頻道")
        piano_id = segment.json["id"]
        app.JOBS[piano_id].update(state="done", revision=0)
        result = self.client.post(f"/jobs/{piano_id}/arrange", headers=self.header)
        self.assertEqual(result.status_code, 202)
        arranged_id = result.json["id"]
        job = app.JOBS[arranged_id]
        self.assertEqual(job["source_clip"], app.JOBS[piano_id]["source_clip"])
        self.assertEqual(job["filename"], "片段 - 頻道")
        job.update(state="done", revision=0)
        folder = self.root / arranged_id / "r0"
        folder.mkdir()
        (folder / "piano.mid").write_bytes(b"MThd")
        with self.client.get(f"/jobs/{arranged_id}/piano.mid") as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn("片段 - 頻道 - 動畫歌鋼琴改編.mid", unquote(response.headers["Content-Disposition"]))

    def test_groove_supports_direct_import_segments_and_comparing_from_each_style(self):
        self.assertIn("groove_beta", self.client.get("/analysis-styles").json)
        first = self.client.post("/jobs", data={"audio": (audio_fixture(), "主唱.wav"),
                                               "workflow": "groove_beta"}, headers=self.header)
        self.assertEqual(first.status_code, 202)
        root = first.json["id"]
        app.JOBS[root].update(state="done", revision=0)
        branch = f"/jobs/{root}/arrange?workflow="
        self.assertEqual(self.client.post(branch + "auto", headers=self.header).status_code, 400)
        anime = self.client.post(branch + "tsumugi_v2", headers=self.header).json["id"]
        app.JOBS[anime].update(state="done", revision=0)
        switch = f"/jobs/{anime}/arrange?workflow="
        self.assertEqual(self.client.post(switch + "groove_beta", headers=self.header).json["id"], root)
        solo = self.client.post(switch + "piano_solo", headers=self.header).json["id"]
        details = self.client.get(f"/jobs/{solo}").json
        self.assertEqual(details["analysis_group"], root)
        self.assertEqual({style: entry["id"] for style, entry in details["analysis_variants"].items()},
                         {"groove_beta": root, "tsumugi_v2": anime, "piano_solo": solo})
        self.assertEqual(self.client.post(f"/jobs/{root}/edit", json={"action": "undo"},
                                          headers=self.header).status_code, 409)
        source = self.upload()
        segment = self.segment(source, workflow="groove_beta")
        self.assertEqual(segment.status_code, 202)
        clip_id = segment.json["id"]
        app.JOBS[clip_id].update(state="done", revision=0)
        derived = self.client.post(f"/jobs/{clip_id}/arrange", headers=self.header).json["id"]
        self.assertEqual(app.JOBS[derived]["source_clip"], app.JOBS[clip_id]["source_clip"])
        self.assertEqual(app.JOBS[derived]["workflow"], "tsumugi_v2")

    def test_crop_keeps_tempo_pedal_and_existing_notes_without_model_inference(self):
        response = self.client.post("/jobs", data={"audio": (audio_fixture(), "錄音.wav")},
                                    headers=self.header)
        job_id = response.json["id"]
        app.JOBS[job_id].update(state="done", original=True, revision=0, sample_count=32000,
                               tracks=[{"program": 0, "name": "Piano", "drum": False,
                                        "notes": [[.25, 1.25, 70, 55]], "pedals": [[.1, 1.9]]}])
        revision = self.root / job_id / "r0"
        revision.mkdir()
        path = revision / "piano.mid"
        midi = mido.MidiFile(type=1, ticks_per_beat=480)
        meta = midi.add_track("Conductor")
        meta.append(mido.MetaMessage("set_tempo", tempo=500000))
        meta.append(mido.MetaMessage("set_tempo", tempo=1000000, time=480))
        hand = midi.add_track("Right Hand")
        hand.append(mido.Message("program_change", program=0))
        hand.append(mido.Message("control_change", control=64, value=127, time=96))
        hand.append(mido.Message("note_on", note=70, velocity=55, time=144))
        hand.append(mido.Message("note_off", note=70, time=600))
        hand.append(mido.Message("control_change", control=64, value=0, time=312))
        midi.save(path)
        before = path.read_bytes()
        route = f"/jobs/{job_id}/crop"
        options = {"start": .4, "end": 1.2, "revision": 0}
        self.assertEqual(self.client.post(route, json=options).status_code, 403)
        self.assertEqual(self.client.post(route, json={**options, "revision": 1}, headers=self.header).status_code, 409)
        self.assertEqual(self.client.post(route, json={**options, "end": 3}, headers=self.header).status_code, 400)
        result = self.client.post(route, json=options, headers=self.header)
        self.assertEqual(result.status_code, 202, result.json)
        crop_id = result.json["id"]
        job = app.JOBS[crop_id]
        app.prepare_crop(crop_id, job, job["crop_plan"])
        self.assertEqual(job["state"], "done", job.get("error"))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(job["duration"], .8)
        self.assertAlmostEqual(job["tracks"][0]["notes"][0][1], .8)
        self.assertEqual(job["tracks"][0]["notes"][0][2:], [70, 55])
        clipped = mido.MidiFile(self.root / crop_id / "r0/piano.mid")
        self.assertEqual(clipped.tracks[1].name, "Right Hand")
        self.assertAlmostEqual(clipped.length, .8)
        now = 0
        events = []
        for msg in clipped:
            now += msg.time
            if msg.type in ("set_tempo", "control_change", "note_on", "note_off"):
                events.append((round(now, 3), msg.type, getattr(msg, "tempo", getattr(msg, "value", msg.velocity if hasattr(msg, "velocity") else None))))
        self.assertEqual(events, [(0, "set_tempo", 500000), (0, "control_change", 127), (0, "note_on", 55),
                                  (.1, "set_tempo", 1000000), (.8, "note_off", 64), (.8, "control_change", 0)])
        self.assertTrue((self.root / crop_id / "r0/piano.mp3").is_file())
        self.assertTrue((self.root / crop_id / "original.mp3").is_file())
        self.assertFalse((self.root / crop_id / "crop-source").exists())
        self.assertEqual(app.JOBS[job_id]["revision"], 0)

    def test_regeneration_creates_new_job_in_same_groove_segment_once(self):
        job_id = self.segment(self.upload(), workflow="groove_beta").json["id"]
        old = app.JOBS[job_id]
        old.update(state="done", revision=2)
        route = f"/jobs/{job_id}/regenerate"
        self.assertEqual(self.client.post(route).status_code, 403)
        result = self.client.post(route, headers=self.header)
        self.assertEqual(result.status_code, 202, result.json)
        new_id = result.json["id"]
        self.assertNotEqual(job_id, new_id)
        self.assertEqual(self.client.post(route, headers=self.header).json["id"], new_id)
        new = app.JOBS[new_id]
        self.assertEqual(new["workflow"], "groove_beta")
        self.assertEqual(new["source_clip"], old["source_clip"])
        self.assertEqual(new["regenerated_from"], job_id)
        self.assertEqual((old["state"], old["revision"]), ("done", 2))
        app.prepare_job((0, 0, new_id, None))
        self.assertEqual(new["duration"], .8)
        for name in ("source.mid", "groove.mid"):
            (self.root / job_id / name).write_bytes(b"old score")

        def transcribe(folder, _report, *, groove, **kwargs):
            self.assertTrue(groove)
            self.assertEqual(folder.name, new_id)
            self.assertFalse((folder / "source.mid").exists())
            self.assertFalse((folder / "groove.mid").exists())
            return [{"program": 100, "notes": [[.1, .3, 60, 88]]}]

        with (patch.object(app, "run_tsumugi", side_effect=transcribe),
              patch.object(app, "gpu_slot"),
              patch.object(app.TASKS, "get", side_effect=lambda: PriorityQueue.get(app.TASKS, block=False)),
              self.assertRaises(Empty)):
            app.worker()
        self.assertEqual(new["state"], "done")
        self.assertEqual(new["completed_version"], app.song_library.VERSION)
        self.assertEqual((self.root / job_id / "source.mid").read_bytes(), b"old score")

    def test_upload_preview_preserves_original_and_only_queues_full_on_request(self):
        request = self.client.post("/jobs", headers=self.header, data={
            "audio": (audio_fixture(), "主唱.wav"), "workflow": "groove_beta", "preview_start": ".4",
        })
        self.assertEqual(request.status_code, 202, request.get_json())
        beta = request.json["id"]
        self.assertEqual(self.client.get("/analysis-styles?details=1").json["preview_seconds"], 30)
        self.assertTrue((self.root / beta / "source").is_file())
        self.assertFalse((self.root / beta / "input").exists())
        app.JOBS[beta].update(state="done", revision=0)
        info = self.client.get(f"/jobs/{beta}").json
        self.assertEqual(info["preview_range"], [.4, 2.])
        self.assertEqual(info["analysis_variants"], {})
        self.assertFalse(info["note_text_available"])
        self.assertEqual(self.client.get(f"/jobs/{beta}/piano.mid").status_code, 409)
        self.assertEqual(self.client.get(f"/jobs/{beta}/piano.txt").status_code, 409)
        route = f"/jobs/{beta}/arrange?workflow=groove_beta"
        for _ in range(2):
            self.assertEqual(self.client.post(route + "&preview_start=.4", headers=self.header).json["id"], beta)
        self.assertEqual(app.PREP_TASKS.get_nowait()[2], beta)
        self.assertTrue(app.PREP_TASKS.empty())

        full = self.client.post(route, headers=self.header).json["id"]
        self.assertNotEqual(full, beta)
        self.assertEqual(app.PREP_TASKS.get_nowait()[2], full)
        self.assertIsNone(app.JOBS[full]["preview_range"])
        self.assertEqual(app.audio_source(beta, app.JOBS[beta])[0], self.root / beta / "source")
        self.assertEqual(self.client.get(f"/jobs/{beta}").json["analysis_variants"]["groove_beta"]["id"], full)

    def test_selected_preview_bounds_are_used_for_import_and_style_comparison(self):
        upload = self.client.post("/jobs", headers=self.header, data={
            "audio": (audio_fixture(), "song.wav"), "preview_start": ".4", "preview_end": "1.25",
        })
        self.assertEqual(upload.status_code, 202, upload.json)
        original = upload.json["id"]
        job = app.JOBS[original]
        self.assertEqual(job["preview_range"], (.4, 1.25))
        source, origin, end = app.audio_source(original, job)
        self.assertEqual((source_duration(source), origin, end), (2, 0., None))
        job.update(state="done", revision=0)
        route = f"/jobs/{original}/arrange?workflow=tsumugi_v2"
        for query in ("&preview_end=1", "&preview_start=.4&preview_end=.405",
                      "&preview_start=.4&preview_end=2.1", "&preview_start=.4&preview_end=nan"):
            self.assertEqual(self.client.post(route + query, headers=self.header).status_code, 400)
        query = "&preview_start=.8&preview_end=1.25"
        preview = self.client.post(route + query, headers=self.header)
        self.assertEqual(preview.status_code, 202, preview.json)
        self.assertEqual(app.JOBS[preview.json["id"]]["preview_range"], (.8, 1.25))
        self.assertEqual(self.client.post(route + query, headers=self.header).json, preview.json)
        full = self.client.post(route, headers=self.header)
        self.assertEqual(full.status_code, 202, full.json)
        self.assertIsNone(app.JOBS[full.json["id"]]["preview_range"])
        self.assertEqual(app.preview_bounds(4.123, 100, 34.123), (4.123, 34.123))
        with self.assertRaises(ValueError):
            app.preview_bounds(4.123, 100, 34.124)

    def test_preview_batch_shares_original_and_downloads_the_short_midi(self):
        workflows = ["piano_solo", "tsumugi_v2", "groove_beta"]
        response = self.client.post("/jobs", headers=self.header, data=MultiDict([
            ("audio", (audio_fixture(), "song.wav")),
            ("preview_start", ".2"), ("preview_end", "1.2"),
            *(("workflow", style) for style in workflows),
        ]))
        self.assertEqual(response.status_code, 202, response.json)
        first, *siblings = response.json["ids"]
        self.assertEqual(response.json["id"], first)
        for job_id, workflow in zip([first, *siblings], workflows):
            self.assertEqual(app.PREP_TASKS.get_nowait()[2], job_id)
            job = self.client.get(f"/jobs/{job_id}").json
            self.assertEqual((job["analysis_group"], job["workflow"], job["preview_range"]),
                             (first, workflow, [.2, 1.2]))
        self.assertEqual(list(self.root.glob("*/source")), [self.root / first / "source"])
        app.JOBS[first].update(state="done", revision=0)
        route = f"/jobs/{first}/arrange?preview_start=.2&preview_end=1.2"
        same = self.client.post(route + "".join(f"&workflow={style}" for style in workflows), headers=self.header)
        self.assertEqual(same.json["ids"], [first, *siblings])
        self.assertTrue(app.PREP_TASKS.empty())
        self.assertEqual(self.client.post(route + "&workflow=anime_steady", headers=self.header).status_code, 400)
        folder = self.root / first / "r0"
        folder.mkdir()
        (folder / "piano.mid").write_bytes(b"MThd")
        with self.client.get(f"/jobs/{first}/piano.mid?sample=1") as download:
            self.assertEqual(download.status_code, 200)
            self.assertIn("song - 試聽 0.200-1.200s.mid", unquote(download.headers["Content-Disposition"]))

    def test_failed_preview_can_retry_the_same_range_in_another_style(self):
        response = self.client.post("/jobs", headers=self.header, data={
            "audio": (audio_fixture(), "主唱.wav"), "workflow": "groove_beta", "preview_start": ".5",
        })
        first = response.json["id"]
        app.JOBS[first].update(state="error", error="沒有找到主唱")
        retried = self.client.post(f"/jobs/{first}/arrange?workflow=piano_solo&preview_start=.5",
                                   headers=self.header)
        self.assertEqual(retried.status_code, 202)
        job = app.JOBS[retried.json["id"]]
        self.assertEqual(job["workflow"], "piano_solo")
        self.assertEqual(job["preview_range"], (.5, 2.))
        self.assertEqual(job["arranged_from"], first)

    def test_failed_full_cover_can_switch_style_using_original_upload(self):
        data = audio_fixture().getvalue()
        root = self.client.post("/jobs", headers=self.header, data={
            "audio": (io.BytesIO(data), "instrumental.wav"), "workflow": "groove_beta",
        }).json["id"]
        app.prepare_job(app.PREP_TASKS.get_nowait())
        with (patch.object(app, "run_tsumugi", side_effect=ValueError("沒有辨識到主旋律")),
              patch.object(app, "gpu_slot"),
              patch.object(app.TASKS, "get", side_effect=lambda: PriorityQueue.get(app.TASKS, block=False)),
              self.assertRaises(Empty)):
            app.worker()
        self.assertEqual(app.JOBS[root]["state"], "error")
        self.assertEqual((self.root / root / "input").read_bytes(), data)
        response = self.client.post(f"/jobs/{root}/arrange?workflow=piano_solo", headers=self.header)
        self.assertEqual(response.status_code, 202)
        app.prepare_job(app.PREP_TASKS.get_nowait())
        self.assertEqual((self.root / response.json["id"] / "input").read_bytes(), data)

    def test_binding_short_original_keeps_last_midi_note_seekable(self):
        midi = mido.MidiFile(ticks_per_beat=480)
        midi.add_track().extend([mido.Message("note_on", note=72, velocity=90, time=2400),
                                 mido.Message("note_off", note=72, time=480)])
        encoded = io.BytesIO()
        midi.save(file=encoded)
        with patch.object(app.midi_library, "ROOT", self.root / "library"):
            key = app.midi_library.store_score(encoded.getvalue())
            folder = self.root / "bound"
            folder.mkdir()
            source = app.midi_library.ROOT / key / "audio"
            source.write_bytes(audio_fixture().getvalue())
            details = {}
            tracks = app.midi_library.render_import(folder, key, {"file": "audio"},
                                                    lambda *_, **data: details.update(data))
            self.assertEqual(tracks[0]["notes"], [[2.5, 3., 72, 90]])
            self.assertEqual(details["duration"], 3.)
            # MP3 containers include encoder delay and padding; compare decoded samples.
            self.assertEqual(len(read_section(folder / "original.mp3", 0, 4)), 3 * 16000)
            self.assertEqual(details["waveform"][-1], 0.)
            self.assertEqual(source.read_bytes(), audio_fixture().getvalue())
            self.assertEqual((source.parent / "original.mid").read_bytes(), encoded.getvalue())

            unbound = self.root / "standalone"
            unbound.mkdir()
            with patch("transcription.MAX_SECONDS", 3):
                solo = app.midi_library.render_import(unbound, key, None, lambda *_, **data: details.update(data))
            self.assertEqual(solo, tracks)
            self.assertEqual(details["duration"], 3.)

    def test_removing_a_job_keeps_the_saved_midi_binding_and_original(self):
        with patch.object(app.midi_library, "ROOT", self.root / "library"):
            midi = mido.MidiFile()
            midi.add_track().extend([mido.Message("note_on", note=60, velocity=80),
                                     mido.Message("note_off", note=60, time=480)])
            file = io.BytesIO()
            midi.save(file=file)
            data = file.getvalue()

            def upload():
                return self.client.post("/midi-jobs", headers=self.header,
                                        data={"midi": (io.BytesIO(data), "原檔.mid")}).json["id"]

            first = upload()
            app.JOBS[first].update(state="done", revision=0)
            key = app.JOBS[first]["midi_key"]
            response = self.client.post(f"/jobs/{first}/bind-audio", headers=self.header,
                                        data={"audio": (audio_fixture(), "原音.wav")})
            self.assertEqual(response.status_code, 202)
            bound = response.json["id"]
            binding = app.JOBS[bound]["binding"]
            app.midi_library.save_binding(key, binding)
            self.assertEqual(self.client.delete(f"/jobs/{bound}", headers=self.header).status_code, 200)
            self.assertNotIn(bound, {job["id"] for job in self.client.get("/jobs").json})
            restored = upload()
            self.assertNotEqual(restored, bound)
            self.assertEqual(self.client.get(f"/jobs/{restored}").json["bound_audio_name"], "原音.wav")
            app.JOBS[restored].update(state="done", revision=0)
            with self.client.get(f"/jobs/{restored}/piano.mid") as response:
                self.assertEqual(response.get_data(), data)
            self.assertTrue(app.audio_source(restored, app.JOBS[restored])[0].is_file())

    def test_preview_priority_and_job_cancellation(self):
        full = self.client.post("/jobs", headers=self.header,
                                data={"audio": (audio_fixture(), "完整.wav")}).json["id"]
        preview = self.client.post("/jobs", headers=self.header, data={
            "audio": (audio_fixture(), "短版.wav"), "preview_start": "0",
        }).json["id"]
        self.assertEqual(app.PREP_TASKS.get_nowait()[2], preview)
        self.assertEqual(self.client.post(f"/jobs/{full}/cancel", headers=self.header).status_code, 200)
        self.assertEqual(app.JOBS[full]["state"], "cancelled")
        app.JOBS[preview]["state"] = "running"
        self.assertEqual(self.client.post(f"/jobs/{preview}/cancel", headers=self.header).status_code, 200)
        self.assertTrue(app.JOBS[preview]["cancel_requested"])
        summary = next(job for job in self.client.get("/jobs").json if job["id"] == preview)
        self.assertTrue(summary["cancel_requested"])
        self.assertEqual(self.client.delete(f"/jobs/{preview}").status_code, 403)
        self.assertEqual(self.client.delete(f"/jobs/{preview}", headers=self.header).status_code, 200)
        self.assertEqual([job["id"] for job in self.client.get("/jobs").json], [full])

    def test_parallel_audio_preparation_publishes_only_ready_jobs_to_inference(self):
        ids = [self.client.post("/jobs", headers=self.header, data={
            "audio": (audio_fixture(), f"Song {index}.wav"),
            "preview_start": ".25", "preview_end": "1.25",
        }).json["id"] for index in range(3)]
        tasks = [app.PREP_TASKS.get_nowait() for _ in ids]
        reached, release = Barrier(4), Event()

        def staged_decode(folder):
            reached.wait(timeout=10)
            self.assertTrue(release.wait(timeout=10))
            return prepare_audio_cache(folder)

        with (patch("transcription.prepare_audio_cache", side_effect=staged_decode),
              ThreadPoolExecutor(max_workers=3) as pool):
            futures = [pool.submit(app.prepare_job, task) for task in tasks]
            try:
                reached.wait(timeout=10)
                self.assertTrue(app.TASKS.empty())
                self.assertEqual(self.client.post(f"/jobs/{ids[1]}/cancel", headers=self.header).status_code, 200)
            finally:
                release.set()
            for future in futures:
                future.result(timeout=15)

        self.assertEqual([app.TASKS.get_nowait()[2] for _ in range(2)], [ids[0], ids[2]])
        cancelled = app.JOBS[ids[1]]
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertFalse((self.root / ids[1] / "prepared.f32").exists())
        with self.client.get(f"/jobs/{ids[0]}/original.mp3") as original:
            self.assertEqual(original.status_code, 200)
        ready = app.JOBS[ids[0]]
        self.assertEqual((ready["state"], ready["sample_count"]), ("queued", 16000))
        self.assertTrue((self.root / ids[0] / "rhythm.json").is_file())
        with patch("transcription.decode_audio", side_effect=AssertionError("decoded twice")):
            audio, duration = prepare_audio(self.root / ids[0], lambda *_a, **_k: None, prepared=ready["prepared"])
            self.assertEqual((len(audio), duration), (16000, 1.))
            del audio

    def test_cache_cleanup_keeps_previews_edits_and_shared_original(self):
        response = self.client.post("/jobs", headers=self.header, data={
            "audio": (audio_fixture(), "song.wav"), "preview_start": ".2", "preview_end": "1.2",
        })
        root = response.json["id"]
        app.JOBS[root].update(state="done", revision=0)
        sibling = self.client.post(f"/jobs/{root}/arrange?workflow=tsumugi_v2", headers=self.header).json["id"]
        for job_id in (root, sibling):
            directory = self.root / job_id
            (directory / "r0").mkdir()
            (directory / "r0/piano.mid").write_bytes(b"MThd")
            (directory / "original.mp3").write_bytes(b"original preview")
            (directory / "prepared.f32").write_bytes(b"edit samples")
            (directory / "cover").mkdir()
            (directory / "cover/source.frames.npy").write_bytes(b"generated frames")

        route = "/session-cache"
        self.assertEqual(self.client.post(route).status_code, 403)
        self.assertEqual(self.client.post(route + "?job=..", headers=self.header).status_code, 404)
        self.assertEqual(self.client.get(route).json["jobs"][root]["cleanable_bytes"], 0)
        self.assertEqual(self.client.post(route, headers=self.header).json["files_removed"], 0)
        app.JOBS[sibling].update(state="done", revision=0)
        before = self.client.get(route).json
        self.assertEqual(before["jobs"][sibling]["cleanable_bytes"], len(b"generated frames"))
        cleaned = self.client.post(route + "?job=" + sibling, headers=self.header).json
        self.assertEqual(cleaned["files_removed"], 1)
        self.assertEqual(before["total_bytes"] - cleaned["total_bytes"], len(b"generated frames"))
        for path in ("r0/piano.mid", "original.mp3", "prepared.f32"):
            self.assertTrue((self.root / sibling / path).is_file())
        self.assertTrue((self.root / root / "cover/source.frames.npy").is_file())

        self.client.delete(f"/jobs/{root}", headers=self.header)
        self.client.post(route, headers=self.header)
        self.assertTrue((self.root / root / "source").is_file())
        self.client.delete(f"/jobs/{sibling}", headers=self.header)
        self.assertEqual(self.client.post(route, headers=self.header).json["total_bytes"], 0)
        self.assertFalse((self.root / root / "source").exists())

    def test_long_sample_keeps_relative_range_and_has_independent_full_export(self):
        source = self.upload()
        first = self.segment(source, title="段落", start=.35, end=1.9, preview_start=.2)
        clip_id = first.json["id"]
        app.JOBS[clip_id].update(state="done", revision=0)
        route = f"/jobs/{clip_id}/arrange?workflow=tsumugi_v2"
        response = self.client.post(route + "&preview_start=.2", headers=self.header)
        self.assertEqual(response.status_code, 202)
        sample = response.json["id"]
        self.assertEqual(self.client.post(route + "&preview_start=.2", headers=self.header).json["id"], sample)
        start, end = app.JOBS[sample]["preview_range"]
        self.assertEqual(start, .2)
        self.assertAlmostEqual(end, 1.55)
        self.assertEqual(app.JOBS[sample]["source_clip"], (source, .35, 1.9))
        self.assertEqual(self.client.post(route + "&preview_start=99", headers=self.header).status_code, 400)
        self.assertEqual(self.client.post(route + "&preview_start=NaN", headers=self.header).status_code, 400)
        full = self.client.post(route, headers=self.header).json["id"]
        self.assertNotEqual(full, sample)
        self.assertIsNone(app.JOBS[full]["preview_range"])
        self.assertEqual(app.JOBS[full]["source_clip"], (source, .35, 1.9))

    def test_cut_preserves_requested_audio_and_new_time_origin(self):
        source = app.source_folder(self.upload()) / "source"
        target = self.root / "cut"
        write_audio(source, target, 1.2, 1.775)
        self.assertAlmostEqual(source_duration(target), .575, places=4)
        audio = read_section(target, 0, .5)
        spectrum = np.abs(np.fft.rfft(audio))
        self.assertAlmostEqual(np.argmax(spectrum) * 16000 / len(audio), 660, delta=2)

    def test_native_preview_fallback_is_seekable(self):
        source = self.upload()
        response = self.client.get(f"/long-sources/{source}/preview", headers={"Range": "bytes=0-127"})
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.mimetype, "audio/mpeg")
        self.assertEqual(len(response.data), 128)
