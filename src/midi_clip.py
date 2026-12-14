"""Crop a generated MIDI on its existing tempo map."""
from bisect import bisect_right

import mido

from melody_sustain import TempoMap, absolute_tracks


def crop_midi(source, destination, start, end):
    midi = mido.MidiFile(source)
    tracks = absolute_tracks(midi)
    tempo = TempoMap(midi, tracks)
    first, last = tempo.tick(start), tempo.tick(end)
    if last <= first:
        raise ValueError("裁切範圍太短，無法寫入 MIDI。")

    for index, events in enumerate(tracks):
        names, state, sounding, kept = [], {}, {}, []
        initial = held = None
        for tick, msg in events:
            if tick >= first and initial is None:
                initial, held = state.copy(), sounding.copy()
            if tick >= last:
                break
            if msg.type == "end_of_track":
                continue
            if msg.type == "track_name":
                names.append(msg)
                continue
            if tick >= first and (tick != first or msg.type != "set_tempo"):
                kept.append((tick - first, msg))
            if msg.type in ("note_on", "note_off"):
                key = msg.channel, msg.note
                if msg.type == "note_on" and msg.velocity:
                    sounding[key] = msg
                else:
                    sounding.pop(key, None)
            elif msg.type == "control_change":
                state[msg.type, msg.channel, msg.control] = msg
            elif msg.type in ("program_change", "pitchwheel", "time_signature", "key_signature"):
                state[msg.type, getattr(msg, "channel", None)] = msg
        # Replay the state just before the cut so held notes and pedal keep their meaning.
        if initial is None:
            initial, held = state, sounding
        for tick, msg in kept:
            if tick != 0:
                break
            if msg.type in ("note_on", "note_off"):
                held.pop((msg.channel, msg.note), None)
        header = names + list(initial.values()) + list(held.values())
        if index == 0:
            header.insert(0, mido.MetaMessage("set_tempo", tempo=tempo.tempos[bisect_right(tempo.ticks, first) - 1]))
        for channel, key in sounding:
            kept.append((last - first, mido.Message("note_off", channel=channel, note=key)))
        for msg in state.values():
            if msg.type == "control_change" and msg.control == 64 and msg.value >= 64:
                kept.append((last - first, msg.copy(value=0)))
        kept.append((last - first, mido.MetaMessage("end_of_track")))
        prior = 0
        result = mido.MidiTrack(msg.copy(time=0) for msg in header)
        for tick, msg in kept:
            result.append(msg.copy(time=tick - prior))
            prior = tick
        midi.tracks[index] = result
    midi.save(destination)


def crop_tracks(tracks, start, end):
    def clip(events):
        return [[max(a, start) - start, min(b, end) - start, *values]
                for a, b, *values in events if min(b, end) > max(a, start)]

    return [{**track, "notes": clip(track["notes"]),
             **({"pedals": clip(track["pedals"])} if "pedals" in track else {})}
            for track in tracks]
