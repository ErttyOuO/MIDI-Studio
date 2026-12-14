"""Runnable checks for note cleanup, editing and rendered MIDI structure."""
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import mido
import numpy as np

from postprocess import SEGMENT_SECONDS, clean_tracks, debounce_backing, monophonic, piano_hands
from separation import read_stems, vocal_gate
from rhythm import estimate_beats, soft_quantize
from transcription import collect_tracks, edit_tracks, export_tracks, piano_midi, run


def track(program, notes):
    return {"program": program, "name": str(program), "drum": program == 128, "notes": notes}


def check_cleanup():
    boundary = SEGMENT_SECONDS
    cleaned = clean_tracks([
        track(100, [[1.0, boundary - 0.015, 60], [boundary + 0.021, 3.0, 60],
                    [1.2, 1.29, 72], [3.0, 3.7, 63], [3.06, 3.3, 75],
                    [3.8, 3.83, 64], [4.0, 5.0, 89]]),
        track(101, [[1.0, 1.037, 71], [1.070, 1.11, 71]]),
        track(0, [[0.2, 0.22, 50], [0.3, 1, 54]]),
        track(128, [[0.1, 0.11, 36]]),
    ])
    by_program = {part["program"]: part["notes"] for part in cleaned}
    assert by_program[100] == [[1.0, 3.0, 60], [3.0, 3.7, 63]], by_program
    assert by_program[101] == [[1.0, 1.11, 71]]
    assert by_program[0] == [[0.3, 1, 54]]
    assert by_program[128] == [[0.1, 0.11, 36]]


def check_piano(root):
    tracks = [
        track(100, [[0.5, 1.4, 72]]),
        track(0, [[0.49, 0.8, 72], [1.39, 1.6, 72], [2, 2.5, 72], [0.1, 0.4, 120]]),
        track(33, [[0.12, 1.4, 12], *[[0.49, 1.0, key] for key in range(50, 60)]]),
        track(128, [[0.25, 1, 37], [0.44, 0.5, 58]]),
    ]
    for focus, filename, velocity in [(False, "piano.mid", 78), (True, "lead.mid", 62)]:
        assert piano_hands(tracks, focus_voice=focus) == piano_hands(tracks[:-1], focus_voice=focus)
        path = root / filename
        piano_midi(tracks, path, focus)
        midi = mido.MidiFile(path)
        assert midi.type == 1 and len(midi.tracks) == 3 and midi.ticks_per_beat == 480
        assert [(m.type, m.tempo) for m in midi.tracks[0] if m.type == "set_tempo"] == [("set_tempo", 500000)]
        assert any(m.type == "time_signature" and m.numerator == 4 and m.denominator == 4 for m in midi.tracks[0])
        assert [part.name for part in midi.tracks[1:]] == ["Right Hand (Melody)", "Left Hand (Accompaniment)"]
        for channel, part in enumerate(midi.tracks[1:]):
            assert [(m.channel, m.program) for m in part if m.type == "program_change"] == [(channel, 0)]
            assert {m.velocity for m in part if m.type == "note_on"} == {109 if channel == 0 else velocity}
        right, left = piano_hands(tracks, focus_voice=focus)
        assert right == [[0.5, 1.4, 72]]
        assert [on for on, _, pitch in left if pitch == 72] == [2]
        assert {24, 108}.issubset({key for _, _, key in left})
        assert max(sum(on <= point < end for on, end, _ in left) for point, _, _ in left) <= 6
        print(filename, midi.type, len(midi.tracks), [(len(part), min(n[2] for n in part),
              max(n[2] for n in part)) for part in (right, left)])


def check_edit(root):
    tracks = [track(0, [[1, 1.5, 60], [1, 1.5, 64], [4, 5, 67]]),
              track(128, [[1, 1.085, 36]])]

    def report(*_args, **_kwargs):
        pass

    region = {"start": 1, "end": 2, "program": 0}
    shifted = edit_tracks(root, tracks, None, {
        **region, "action": "shift", "note": [1, 1.5, 60],
        "shift_ms": 100, "semitones": 2, "stretch": 100,
    }, 6, report)
    assert shifted[0]["notes"] == [[1, 1.5, 64], [1.1, 1.6, 62], [4, 5, 67]]
    assert shifted[1] == tracks[1] and tracks[0]["notes"][0] == [1, 1.5, 60]
    edited = edit_tracks(root, shifted, tracks, {
        **region, "action": "add", "program": 100, "pitch": 72,
    }, 6, report)
    assert edited[1]["notes"] == [[1, 2, 72]]
    assert edit_tracks(root, edited, tracks, {"action": "undo"}, 6, report) == tracks


def check_stems(root):
    audio = np.zeros(16000, dtype="<f4")
    audio[3200:6400] = 0.1
    stems = root / "stems"
    stems.mkdir()
    audio.tofile(stems / "vocals.f32")
    (-audio).tofile(stems / "accompaniment.f32")
    assert read_stems(root, 15999) is None
    assert all(a.shape == (16000,) and a.dtype == np.float32 for a in read_stems(root, 16000))
    audible = vocal_gate(audio)
    notes = [SimpleNamespace(onset=on, offset=off, program=program, pitch=key, is_drum=drum)
             for on, off, program, key, drum in [(0.2, 0.35, 74, 64, False), (0.55, 0.7, 100, 65, False),
                                                (0.2, 0.35, 128, 37, True)]]
    vocals = collect_tracks(notes, {}, 1, route="vocals", audible=audible)
    assert [(t["program"], t["notes"]) for t in vocals] == [(100, [[0.2, 0.35, 64]])]
    backing = collect_tracks(notes, {}, 1, route="accompaniment")
    assert [t["program"] for t in backing] == [74, 128]



def check_rhythm(root):
    regular = {"beats": [0, 0.5, 1, 1.5], "alignment": "sixteenth"}
    parts = [track(0, [[0.15, 0.35, 60], [0.19, 0.30, 66]]), track(100, [[0.54, 0.8, 72]])]
    result = soft_quantize(parts, regular, 2)
    onset, offset, key = result[0]["notes"][0]
    assert key == 60 and abs(onset - 0.13875) <= 0.000051 and abs((offset - onset) - 0.2) < 0.0001
    assert result[0]["notes"][1] == [0.19, 0.3, 66]
    assert result[1] == parts[1]
    assert soft_quantize(parts, {**regular, "alignment": "off"}, 2) == parts
    assert soft_quantize(parts, regular, 2, region=(0.145, 0.18)) == parts
    triplet = soft_quantize(parts, {**regular, "alignment": "triplet"}, 2)
    assert triplet[0]["notes"][0][0] == 0.1575

    # Known-speed click tracks check that the estimator does not pick half/double speed.
    for expected in (120, 173):
        audio = np.zeros(14 * 16000, dtype=np.float32)
        pulse = np.random.default_rng(1).normal(0, 0.2, 160) * np.hanning(160)
        for onset in np.arange(0.25, 13.8, 60 / expected):
            first = round(onset * 16000)
            audio[first:first + 160] = pulse
        bpm, beats = estimate_beats(audio)
        assert abs(bpm - expected) <= 2 and len(beats) >= 20, (expected, bpm, beats)

    for bpm in (120, 173):
        export_tracks(parts, root / str(bpm), 2, bpm)

    def times(path):
        midi = mido.MidiFile(path)
        elapsed = 0.0
        onsets = []
        assert any(event.type == "time_signature" and (event.numerator, event.denominator) == (4, 4)
                   for event in midi.tracks[0])
        for event in midi:
            elapsed += event.time
            if event.type == "note_on" and event.velocity:
                onsets.append(elapsed)
        return onsets

    for name in ("tracks.mid", "piano.mid", "lead.mid"):
        slow = times(root / "120" / name)
        fast = times(root / "173" / name)
        assert len(slow) == len(fast) and len(slow) > 0
        assert max(abs(a - b) for a, b in zip(slow, fast)) < 0.0015, (name, slow, fast)
        tempo = next(m.tempo for m in mido.MidiFile(root / "173" / name).tracks[0] if m.type == "set_tempo")
        assert tempo == mido.bpm2tempo(173)



def check_separation_fallback(root):
    source = np.ones(16000, dtype=np.float32) * 0.01
    progress = []
    backing = [track(0, [[0.25, 0.5, 60]])]

    def report(stage, percent, **detail):
        progress.append((stage, percent, detail))

    with (patch("transcription.decode_audio", return_value=(source, False)),
          patch("transcription.separate", side_effect=ImportError("simulated missing Demucs")),
          patch("transcription.LOGGER.warning") as warning,
          patch("transcription.infer_tracks", return_value=backing) as infer,
          patch("transcription.analyze_rhythm", return_value={"bpm": 120, "beats": [],
                                                             "alignment": "off", "rhythmSource": "default"}),
          patch("transcription.export_tracks") as export):
        assert run(root, report, "off") == backing
        assert infer.call_args.kwargs["route"] == "mix"
        assert any(detail.get("separation") == "fallback" for _, _, detail in progress)
        assert warning.called and export.call_args.args[-1] == 120


def check_vocal_syllables():
    assert monophonic([[0, 1.1, 60], [0.9, 1.05, 62]]) == [[0, 0.9, 60], [0.9, 1.05, 62]]
    assert monophonic([[0, 1, 60], [0.08, 0.4, 62]]) == [[0, 1, 60]]
    assert monophonic([[0, 0.3, 72], [0, 0.8, 60]]) == [[0, 0.8, 60]]
    assert monophonic([[0, 0.18, 72], [0.06, 0.8, 60]]) == [[0.06, 0.8, 60]]
    assert monophonic([[0, 1, 60], [0.5, 0.61, 72]]) == [[0, 1, 60]]
    assert monophonic([[0, 1, 60], [0.5, 0.62, 72]]) == [[0, 0.5, 60], [0.5, 0.62, 72]]
    assert monophonic([[0, 1, 60], [0.95, 1.05, 72]]) == [[0, 0.95, 60], [0.95, 1.05, 72]]


def check_stitch_gaps():
    boundary = SEGMENT_SECONDS
    first, second = [0.8, 0.9, 60], [0.93, 1.1, 60]
    crossing = [[1.9, boundary - 0.02, 62], [boundary + 0.02, 2.2, 62]]
    overlap = [[2.5, 2.7, 64], [2.65, 2.8, 64]]
    notes = [first, second, *crossing, *overlap]
    backing, voice = clean_tracks([track(0, notes), track(101, notes)])
    assert backing["notes"] == [first, second, [1.9, 2.2, 62], [2.5, 2.8, 64]]
    assert voice["notes"] == [[0.8, 1.1, 60], [1.9, 2.2, 62], [2.5, 2.8, 64]]
    for program in (0, 101):
        apart = [[0.8, 0.9, 60], [0.94, 1.1, 60]]
        assert clean_tracks([track(program, apart)])[0]["notes"] == apart


def check_quantized_order():
    settings = {"beats": [0, 0.5, 1], "alignment": "sixteenth"}
    vocal = track(100, [[0.19, 0.31, 62], [0.15, 0.35, 60], [0.15, 0.25, 68]])
    backing = track(0, [[0.19, 0.31, 60], [0.15, 0.35, 60], [0.15, 0.25, 48], [0.15, 0.26, 48]])
    lead, chords = soft_quantize([vocal, backing], settings, 1)
    assert lead["notes"] == [[0.1387, 0.19, 60], [0.19, 0.31, 62]]
    assert chords["notes"] == [[0.1387, 0.2487, 48], [0.1387, 0.19, 60], [0.19, 0.31, 60]]
    assert vocal["notes"][1] == [0.15, 0.35, 60]


def check_vocal_attack():
    audio = np.full(16000, 0.0001, dtype=np.float32)
    audio[3840:6400] = 0.013
    audio[10880:] = 0.2
    audible = vocal_gate(audio)
    assert audible(0.0, 0.4)
    assert not audible(0.0, 0.12)
    assert not audible(0.42, 0.6)
    assert not audible(0.6, 0.6)
    assert vocal_gate(np.full(16000, 0.0016, dtype=np.float32))(0.1, 0.2)


def check_piano_arrangements(root):
    lyrics = [[2, 2.4, 72], [5, 5.4, 74]]
    treble = [[0.2, 0.5, 60], [3.1, 4.3, 64], [6.1, 6.7, 67]]
    guarded = [[0.2, 0.55, 59], [1.1, 1.4, 63], [1.2, 1.5, 69]]
    backing = track(0, treble + guarded + [[3, 3.05, 65], [2.01, 2.25, 72]])
    parts = [track(100, lyrics), backing, track(128, [[3.5, 3.6, 77]])]
    assert piano_hands(parts) == (sorted(lyrics + treble), guarded)
    assert piano_hands(parts, focus_voice=True) == (lyrics, sorted(treble + guarded))
    assert piano_hands([track(0, [[0, 0.5, 59], [0, 0.5, 60]])]) == (
        [[0, 0.5, 60]], [[0, 0.5, 59]])

    def keys(part):
        return [event.note for event in part if event.type == "note_on" and event.velocity]

    for focus, filename in [(False, "arranged-piano.mid"), (True, "arranged-lead.mid")]:
        piano_midi(parts, root / filename, focus_voice=focus)
        midi = mido.MidiFile(root / filename)
        assert keys(midi.tracks[1]) == ([72, 74] if focus else [60, 72, 64, 74, 67])
        assert len(keys(midi.tracks[2])) == (6 if focus else 3)
        assert 77 not in keys(midi.tracks[1]) + keys(midi.tracks[2])


def check_backing_retriggers(root):
    pulses = [[0, .006, 48, 65], [.006, .30, 48, 92], [.057, .36, 48, 76], [.109, .39, 48, 85]]
    assert debounce_backing(reversed(pulses)) == [[0, .39, 48, 92]]
    assert debounce_backing([[1, 1.30, 49], [1.333, 1.39, 49, 81]]) == [[1, 1.39, 49, 81]]
    assert debounce_backing([[2, 2.35, 50], [2.24, 2.51, 50]]) == [
        [2, 2.24 - .030, 50, None], [2.24, 2.51, 50, None]]
    assert debounce_backing([[3, 3.30, 51], [3.10, 3.42, 51]]) == [[3.10, 3.42, 51, None]]
    assert len(debounce_backing([[0, .020, 48], [.065, .20, 48]])) == 2
    assert len(debounce_backing([[0, .20, 48], [.24, .28, 48]])) == 2
    assert len(debounce_backing([[0, .020, 48], [.065, .20, 48]], retrigger_merge_sec=.070)) == 1

    voice = [[5, 5.4, 54], [6, 6.5, 55], [7, 7.5, 56]]
    backing = track(0, pulses + [[4.7, 5.2, 54], [5.9667, 6.2, 55], [7.46, 7.49, 56],
                                [7.51, 7.9, 56], [9, 9.05, 57]])
    # A weak retrigger inside the vocal must not leak a new note out of the guarded key.
    assert piano_hands([track(100, voice), backing], focus_voice=True) == (
        voice, [[0, .39, 48], [4.7, 4.97, 54]])
    assert piano_hands([track(100, voice), track(0, [[4.88, 5.2, 54]])],
                       focus_voice=True, collision=.04)[1] == []
    assert piano_hands([track(100, voice), track(0, [[4.88, 5.2, 54]])],
                       focus_voice=True, melody_guard_sec=.02)[1] == [[4.88, 4.98, 54]]
    capped = [track(0, [[8, 8.5, 67], [8.02, 8.5, 40]])]
    assert piano_hands(capped, focus_voice=True, backing_limit=1)[1] == [[8.02, 8.5, 40]]

    def note_ticks(messages):
        active = {}
        tick = 0
        result = []
        for event in messages:
            tick += event.time
            if event.type == "note_on" and event.velocity:
                assert event.note not in active
                active[event.note] = (tick, event.velocity)
            elif event.type in ("note_off", "note_on"):
                start, velocity = active.pop(event.note)
                result.append((start, tick, event.note, velocity))
        assert not active
        return result

    for bpm in (75, 79.98, 173):
        path = root / f"retrigger-{bpm}.mid"
        piano_midi([track(100, voice), backing], path, True, bpm=bpm)
        midi = mido.MidiFile(path)
        tempo = mido.bpm2tempo(bpm)
        left = note_ticks(midi.tracks[2])
        assert [(key, velocity) for _, _, key, velocity in left] == [(48, 92), (54, 62)]
        assert all((b-a) * tempo >= 80_000 * midi.ticks_per_beat for a, b, _, _ in left)
        assert note_ticks(midi.tracks[1]) == [
            (mido.second2tick(a, 480, tempo), mido.second2tick(b, 480, tempo), key, 109)
            for a, b, key in voice]

    # Verify the writer rejects an 80 ms input that rounds to less than 80 ms,
    # a duplicate too close in tick space, and a zero-tick note.
    path = root / "tick-defense.mid"
    with patch("transcription.piano_hands", return_value=(
        [[0, .00001, 60]],
        [[0, .080, 47, None], [0, .00001, 48, None], [0, .20, 49, None], [.062, .30, 49, None]],
    )):
        piano_midi([], path, True, bpm=79.98)
    midi = mido.MidiFile(path)
    assert note_ticks(midi.tracks[1]) == [(0, 1, 60, 109)]
    assert [key for _, _, key, _ in note_ticks(midi.tracks[2])] == [49]

    # In piano.mid, a moved treble note may round down to less than 80 ms.
    path = root / "treble-tick-defense.mid"
    piano_midi([track(100, [[2, 2.00001, 72]]),
                track(0, [[0, .080, 60], [.2, .3, 64, 96]])], path, bpm=79.98)
    midi = mido.MidiFile(path)
    treble, voice = note_ticks(midi.tracks[1])
    assert treble[2:] == (64, 109)
    assert voice[2:] == (72, 109) and voice[1] - voice[0] == 1
    assert note_ticks(midi.tracks[2]) == []


class TranscriptionRegressionTests(TestCase):
    def test_note_cleanup(self):
        for check in (check_cleanup, check_vocal_syllables, check_stitch_gaps, check_quantized_order, check_vocal_attack):
            with self.subTest(check=check.__name__):
                check()

    def test_exports_edits_stems_and_rhythm(self):
        for check in (check_piano, check_piano_arrangements, check_backing_retriggers, check_edit,
                      check_stems, check_rhythm, check_separation_fallback):
            with self.subTest(check=check.__name__), TemporaryDirectory() as folder:
                check(Path(folder))


if __name__ == "__main__":
    main()
