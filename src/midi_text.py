"""A readable, time-accurate event report from the same MIDI served for download."""
import csv
from collections import defaultdict, deque
from io import StringIO
from itertools import accumulate

import mido


def midi_text(midi, *, metadata=None):
    if midi.type == 2:
        raise ValueError("Type 2 MIDI does not have a shared timeline.")
    stream = StringIO()
    rows = csv.writer(stream, dialect="excel-tab", lineterminator="\n")
    rows.writerow(["MIDI Studio 音符報告", "v1"])
    rows.writerow(["type", midi.type, "ticks_per_beat", midi.ticks_per_beat])
    rows.writerow(["track", "name"])
    rows.writerows((index, track.name) for index, track in enumerate(midi.tracks))

    events = sorted(
        (tick, index, order, event)
        for index, track in enumerate(midi.tracks)
        for order, (tick, event) in enumerate(zip(accumulate(event.time for event in track), track))
    )
    tempo = 500_000
    elapsed = last_tick = 0
    programs = defaultdict(int)
    active = defaultdict(deque)
    notes, controls = [], []
    if not any(tick == 0 and event.type == "set_tempo" for tick, _, _, event in events):
        controls.append(("0.000000", 0, "", "", "tempo_bpm", "120"))
    for tick, track, _, event in events:
        elapsed += mido.tick2second(tick - last_tick, midi.ticks_per_beat, tempo)
        last_tick = tick
        at = f"{elapsed:.6f}"
        if event.type == "set_tempo":
            tempo = event.tempo
            controls.append((at, tick, track, "", "tempo_bpm", f"{mido.tempo2bpm(tempo):.6f}"))
        elif event.type == "time_signature":
            controls.append((at, tick, track, "", "time_signature", f"{event.numerator}/{event.denominator}"))
        elif event.type == "program_change":
            programs[event.channel] = event.program
            controls.append((at, tick, track, event.channel, "program", event.program))
        elif event.type == "control_change" and event.control == 64:
            controls.append((at, tick, track, event.channel, "sustain_cc64", event.value))
        elif event.type in ("note_on", "note_off"):
            key = track, event.channel, event.note
            if event.type == "note_on" and event.velocity:
                active[key].append((tick, elapsed, event.velocity, programs[event.channel]))
            elif active.get(key):
                start_tick, start, velocity, program = active[key].popleft()
                notes.append((start_tick, tick, track, event.channel, event.note, velocity, program,
                              f"{start:.6f}", at, f"{elapsed - start:.6f}"))
    if metadata:
        rows.writerow([])
        rows.writerow(["[transcription]"])
        rows.writerows((key, value) for key, value in metadata.items() if value is not None)
    rows.writerow([])
    rows.writerow(["[tempo_and_controls]"])
    rows.writerow(["time_s", "tick", "track", "channel", "event", "value"])
    rows.writerows(controls)
    rows.writerow([])
    rows.writerow(["[notes]"])
    rows.writerow(["start_s", "end_s", "duration_s", "midi_pitch", "velocity", "track", "channel", "program",
                   "start_tick", "end_tick"])
    rows.writerows((start, end, duration, pitch, velocity, track, channel, program, start_tick, end_tick)
                   for start_tick, end_tick, track, channel, pitch, velocity, program, start, end, duration
                   in sorted(notes))
    if pending := sum(map(len, active.values())):
        rows.writerow(["unclosed_note_on", pending])
    return stream.getvalue()
