import io
import os
from pathlib import Path
from queue import PriorityQueue
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

import mido
import numpy as np

import app
from long_audio import source_duration
from melody_sustain import absolute_tracks, extend_cover_melody
from separation import RATE
from tests.test_long_audio import audio_fixture
from tsumugi_workflow import (TSUMUGI_V2, VELOCITY_FALLBACK, TsumugiProgress, VelocityTimeout,
                              publish_cover, read_cover_notes, report_cover_progress, run_command, run_tsumugi,
                              transcribe_source)


class TsumugiWorkflowTests(TestCase):
    def test_velocity_timeout_is_limited_to_the_optional_velocity_stage(self):
        parser = TsumugiProgress(lambda *_, **__: None, velocity_seconds=60)
        with patch("tsumugi_workflow.time.monotonic", return_value=100) as now:
            parser("Refining stem instrument labels...")
            now.return_value = 200
            parser.check_timeout()
            parser("Predicting note velocities from separated stems...")
            now.return_value = 259
            parser("Predicting note velocities from separated stems...")
            parser.check_timeout()
            now.return_value = 260
            with self.assertRaises(VelocityTimeout):
                parser.check_timeout()
            parser("Updated merged MIDI with predicted velocities: source_velocity.mid")
            now.return_value = 400
            parser.check_timeout()
            parser("Predicting beat, chord, key from MIDI...")
            parser.check_timeout()

    def test_timed_out_worker_exits_and_preserves_pre_velocity_midi(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            score = folder / "source.mid"
            checkpoint = folder / "stem-work/source/merged/source.mid"
            checkpoint.parent.mkdir(parents=True)
            midi = mido.MidiFile()
            midi.add_track("melody").extend([mido.Message("note_on", note=67, velocity=82),
                                             mido.Message("note_off", note=67, time=240)])
            midi.save(checkpoint)
            app.song_library.write_record(checkpoint.with_name("source_sheetsage2.beats.json"),
                                          {"beats": [.2, .9, 1.6, 2.3, 3.]})
            worker = folder / "test_worker.py"
            worker.write_text("import time\n"
                              "print('Predicting note velocities from separated stems...', flush=True)\n"
                              "time.sleep(30)\n", encoding="utf-8")
            processes = []
            start_process = subprocess.Popen

            def capture(*args, **kwargs):
                process = start_process(*args, **kwargs)
                processes.append(process)
                return process

            def quick_timer(report, **_):
                return TsumugiProgress(report, velocity_seconds=.01)

            args = (sys.executable, worker, folder, folder, folder, folder / "source.wav", score,
                    folder, folder / "tsumugi.log", os.environ.copy(), lambda *_, **__: None, 30, None)
            with (patch("tsumugi_workflow.TsumugiProgress", side_effect=quick_timer),
                  patch("tsumugi_workflow.subprocess.Popen", side_effect=capture)):
                transcribe_source(*args)
                self.assertEqual(score.read_bytes(), checkpoint.read_bytes())
                self.assertEqual(app.song_library.read_record(folder / VELOCITY_FALLBACK),
                                 {"seconds": 60, "bpm": 85.714})
                checkpoint.write_bytes(b"incomplete")
                with self.assertRaisesRegex(ValueError, "無法讀取已辨識的音符"):
                    transcribe_source(*args)
            self.assertTrue(all(process.poll() is not None for process in processes))
            self.assertEqual(read_cover_notes(score), [[0., .25, 67, 82]])
            self.assertFalse((folder / VELOCITY_FALLBACK).exists())

    def test_successful_velocity_keeps_worker_output(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            score, worker = folder / "source.mid", folder / "test_worker.py"
            worker.write_text("import pathlib, sys\n"
                              "print('Predicting note velocities from separated stems...', flush=True)\n"
                              "pathlib.Path(sys.argv[sys.argv.index('--out') + 1]).write_bytes(b'completed')\n"
                              "print('Updated merged MIDI with predicted velocities: source_velocity.mid', flush=True)\n"
                              "print('Predicting beat, chord, key from MIDI...', flush=True)\n", encoding="utf-8")
            transcribe_source(sys.executable, worker, folder, folder, folder, folder / "source.wav", score,
                              folder, folder / "tsumugi.log", os.environ.copy(), lambda *_, **__: None, 30, None)
            self.assertEqual(score.read_bytes(), b"completed")
            self.assertFalse((folder / VELOCITY_FALLBACK).exists())

    def test_velocity_completion_in_transit_keeps_the_worker_running(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            log = folder / "tsumugi.log"
            progress = TsumugiProgress(lambda *_, **__: None, velocity_seconds=1)
            process = MagicMock()
            process.__enter__.return_value = process
            process.poll.return_value = 0
            events = iter([b"Predicting note velocities from separated stems...\n",
                           b"Updated merged MIDI with predicted velocities: source_velocity.mid\n", b""])

            def wait_for_worker(timeout):
                update = next(events)
                if not update:
                    return 0
                with log.open("ab") as output:
                    output.write(update)
                raise subprocess.TimeoutExpired("worker", timeout)

            process.wait.side_effect = wait_for_worker
            with (patch("tsumugi_workflow.subprocess.Popen", return_value=process),
                  patch("tsumugi_workflow.time.monotonic", side_effect=[10, 11])):
                run_command(["worker"], folder, log, "Tsumugi", on_line=progress,
                            check_timeout=progress.check_timeout)
            process.kill.assert_not_called()
            self.assertIsNone(progress.velocity_deadline)

    def test_instrumental_without_melody_skips_expensive_arrangement_passes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for file in ("transcriber/.venv/Scripts/python.exe", "cover/cover_studio/tsumugi_worker.py", "ready"):
                path = root / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            song = root / "song"
            song.mkdir()
            midi = mido.MidiFile()
            midi.add_track("Piano").extend([mido.Message("note_on", note=60),
                                             mido.Message("note_off", note=60, time=480)])
            midi.save(song / "source.mid")
            with (patch("tsumugi_workflow.runtime_home", return_value=root),
                  patch("transcription.prepare_audio", return_value=(np.zeros(RATE), 1.)),
                  patch("tsumugi_workflow.run_command") as command, patch("groove_cover.isolated_song") as analyze):
                for options in ({"groove": True}, {"steady": True}):
                    with self.assertRaisesRegex(ValueError, "純鋼琴"):
                        run_tsumugi(song, lambda *_: None, **options)
                analyze.assert_not_called()
                self.assertFalse(any(call.args[3] == "Tsumugi V2 鋼琴改編" for call in command.call_args_list))
    def test_cover_reports_generation_in_completed_patches(self):
        received = []
        for line in ("@@cover_model", "@@cover_audio", "@@cover_generate",
                     "@@cover_patch 4 16", "@@cover_patch 18 16"):
            report_cover_progress(line, lambda stage, percent, **info: received.append((stage, percent, info)))
        self.assertEqual([percent for _, percent, _ in received], [55, 57, 60, 61.5])
        self.assertEqual(received[-1][2], {"step_done": 4, "step_total": 16, "step_unit": "區塊"})

    def test_reports_real_separation_and_stem_progress_then_clears_estimate(self):
        job = {"stage": "", "percent": 0}
        parser = TsumugiProgress(lambda stage, percent, **detail: app.update_progress(job, stage, percent, **detail))
        with patch("app.time.time", side_effect=[1, 3, 5, 6, 8, 12, 13]):
            parser('@@progress {"stage":"separate","done":0,"total":8}')
            parser('@@progress {"stage":"separate","done":2,"total":8}')
            parser('@@progress {"stage":"separate","done":4,"total":8}')
            self.assertEqual((job["step_done"], job["step_total"], job["step_rate"]), (4, 8, 1))
            self.assertEqual(job["percent"], 20)
            parser('@@stem {"stem":"bass","duration":40}')
            self.assertNotIn("step_rate", job)
            parser('@@notes {"stem":"bass","pos":8,"notes":[]}')
            parser('@@notes {"stem":"bass","pos":16,"notes":[]}')
            self.assertEqual((job["step_done"], job["step_total"], job["step_rate"]), (16, 40, 2))
            parser('@@stem_done {"stem":"bass"}')
            self.assertNotIn("step_total", job)
        self.assertIn("低音", job["stage"])

    def test_holds_follow_melody_across_tempo_change_without_moving_attacks_or_pedal(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, raw, fixed = (root / name for name in ("source.mid", "cover.mid", "fixed.mid"))
            reference = mido.MidiFile(ticks_per_beat=1000)
            reference.add_track().append(mido.MetaMessage("set_tempo", tempo=1000000))
            reference.add_track("melody").extend([
                mido.Message("note_on", note=60, velocity=92, time=1000),
                mido.Message("note_off", note=60, time=375),
            ])
            reference.add_track("vocal_harmony").extend([
                mido.Message("note_on", note=64, velocity=90, time=1000),
                mido.Message("note_off", note=64, time=600),
            ])
            reference.save(source)
            cover = mido.MidiFile(ticks_per_beat=1000)
            cover.add_track().extend([
                mido.MetaMessage("set_tempo", tempo=500000),
                mido.MetaMessage("set_tempo", tempo=1000000, time=2000),
            ])
            track = cover.add_track("Piano")
            for index, pitch in enumerate((48, 60, 64, 72)):
                track.append(mido.Message("note_on", note=pitch, velocity=72, time=2000 if index == 0 else 0))
            track.append(mido.Message("control_change", control=64, value=127, time=20))
            for pitch in (48, 60, 64, 72):
                track.append(mido.Message("note_on", note=pitch, velocity=0, time=40 if pitch == 48 else 0))
            track.extend([
                mido.Message("note_on", note=60, velocity=75, time=180),
                mido.Message("note_off", note=60, time=50),
                mido.Message("control_change", control=64, value=0, time=210),
            ])
            cover.save(raw)
            self.assertEqual(extend_cover_melody(raw, source, fixed), 2)

            def unchanged(path):
                return [[(tick, event.copy(time=0)) for tick, event in track
                         if event.type in ("set_tempo", "control_change") or
                         (event.type == "note_on" and event.velocity)]
                        for track in absolute_tracks(mido.MidiFile(path))]

            self.assertEqual(unchanged(raw), unchanged(fixed))
            notes = {(round(start, 3), pitch): round(end, 3)
                     for start, end, pitch, _ in read_cover_notes(fixed)}
            self.assertEqual(notes, {(1., 48): 1.06, (1., 60): 1.239, (1., 64): 1.06,
                                     (1., 72): 1.35, (1.24, 60): 1.29})

    def test_roll_reads_model_tempo_across_tracks(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cover.mid"
            midi = mido.MidiFile(type=1, ticks_per_beat=480)
            midi.add_track().extend([
                mido.MetaMessage("set_tempo", tempo=500000),
                mido.MetaMessage("set_tempo", tempo=1000000, time=480),
            ])
            midi.add_track().extend([
                mido.Message("note_on", note=64, velocity=91, time=240),
                mido.Message("control_change", control=64, value=127),
                mido.Message("note_off", note=64, time=480),
                mido.Message("note_on", channel=9, note=38, velocity=85),
                mido.Message("note_off", channel=9, note=38, time=480),
            ])
            midi.save(path)
            original = path.read_bytes()
            self.assertEqual(read_cover_notes(path), [[.25, 1., 64, 91]])
            self.assertEqual(path.read_bytes(), original)

    def test_cover_is_opt_in_and_has_separate_publish_flow(self):
        with (TemporaryDirectory() as directory,
              patch.multiple(app, WORKSPACE=type("Workspace", (), {"name": directory})(),
                             JOBS={}, TASKS=PriorityQueue(), PREP_TASKS=PriorityQueue())):
            client = app.APP.test_client()
            headers = {"X-MIDI-Studio": "1"}
            response = client.post("/jobs", headers=headers, data={
                "audio": (io.BytesIO(b"source"), "Anime Piano Cover.mp3"),
                "workflow": TSUMUGI_V2, "alignment": "triplet",
            })
            self.assertEqual(response.status_code, 202)
            job_id = response.json["id"]
            job = client.get(f"/jobs/{job_id}").json
            self.assertEqual((job["workflow"], job["alignment"]), (TSUMUGI_V2, "off"))
            edit = client.post(f"/jobs/{job_id}/edit", headers=headers, json={"revision": 0, "action": "undo"})
            self.assertEqual(edit.status_code, 409)

    def test_uninstalled_runtime_is_reported_without_touching_the_source(self):
        with TemporaryDirectory() as directory, patch("tsumugi_workflow.runtime_home", return_value=Path(directory)):
            with self.assertRaisesRegex(ValueError, "setup-tsumugi.ps1"):
                run_tsumugi(Path(directory), lambda *_: None)

    def test_audition_keeps_the_final_bar_seekable_without_changing_the_midi(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "input").write_bytes(audio_fixture().getvalue())
            raw = folder / "generated.mid"
            midi = mido.MidiFile(ticks_per_beat=480)
            midi.add_track().extend([
                mido.Message("note_on", note=64, velocity=100, time=1920),
                mido.Message("note_off", note=64, time=480),
            ])
            midi.save(raw)
            media = {"original": True, "duration": 2}
            published = {}
            result = publish_cover(folder, raw, np.zeros(2 * RATE), 2,
                                   lambda *_, **detail: published.update(detail),
                                   media, folder / "run.log")
            self.assertEqual(result[0]["notes"], [[2., 2.5, 64, 100]])
            self.assertEqual((folder / "r0/piano.mid").read_bytes(), raw.read_bytes())
            self.assertAlmostEqual(published["duration"], 2.65, places=3)
            self.assertAlmostEqual(source_duration(folder / "original.mp3"),
                                   source_duration(folder / "r0/piano.mp3"), delta=.05)
