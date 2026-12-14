"""Recover held melody notes from the source transcription in a Tsumugi cover."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import accumulate

import mido


class TempoMap:
    def __init__(self, midi, tracks):
        self.ppq = midi.ticks_per_beat
        changes = {0: 500_000}
        for track in tracks:
            changes.update((tick, event.tempo) for tick, event in track if event.type == "set_tempo")
        self.ticks, self.tempos = zip(*sorted(changes.items()))
        intervals = (
            mido.tick2second(end - start, self.ppq, tempo)
            for start, end, tempo in zip(self.ticks, self.ticks[1:], self.tempos)
        )
        self.times = tuple(accumulate(intervals, initial=0.))

    def seconds(self, tick):
        index = bisect_right(self.ticks, tick) - 1
        return self.times[index] + mido.tick2second(tick - self.ticks[index], self.ppq, self.tempos[index])

    def tick(self, seconds):
        index = bisect_right(self.times, seconds) - 1
        return self.ticks[index] + mido.second2tick(seconds - self.times[index], self.ppq, self.tempos[index])


def absolute_tracks(midi):
    return [list(zip(accumulate(event.time for event in track), track)) for track in midi.tracks]


def key_lanes(tracks, indexes):
    lanes = defaultdict(list)
    for index in indexes:
        for order, (tick, event) in enumerate(tracks[index]):
            if event.type in ("note_on", "note_off") and event.channel != 9:
                pressed = event.type == "note_on" and event.velocity > 0
                lanes[event.channel, event.note].append((tick, index, order, pressed))
    return {key: sorted(events) for key, events in lanes.items()}


def paired_notes(events):
    # Match explicit releases. Ambiguous overlapping attacks yield no adjustable note.
    onset = None
    for tick, track, order, pressed in events:
        if pressed:
            onset = tick if onset is None else -1
        else:
            if onset is not None and 0 <= onset < tick:
                yield onset, tick, track, order
            onset = None


def extend_cover_melody(cover, source, destination, *, onset_tolerance=.065, min_extension=.060):
    """Change only matched key-up times. Return the count of extended notes."""
    reference = mido.MidiFile(source)
    melody = [i for i, track in enumerate(reference.tracks) if track.name.strip().casefold() == "melody"]
    if not melody or reference.type == 2:
        return 0
    reference_tracks = absolute_tracks(reference)
    reference_tempo = TempoMap(reference, reference_tracks)
    voice_by_key = defaultdict(list)
    for (_, pitch), events in key_lanes(reference_tracks, melody).items():
        for start, end, *_ in paired_notes(events):
            onset, release = reference_tempo.seconds(start), reference_tempo.seconds(end)
            voice_by_key[pitch].append((onset, release))
    if not voice_by_key:
        return 0
    starts = sorted({start for notes in voice_by_key.values() for start, _ in notes})
    voices = {}
    for pitch, notes in voice_by_key.items():
        voices[pitch] = []
        for start, end in sorted(notes):
            next_index = bisect_right(starts, start + .025)
            if next_index < len(starts):
                end = min(end, starts[next_index])
            if end - start >= .15:
                voices[pitch].append((start, end))

    midi = mido.MidiFile(cover)
    if midi.type == 2:
        return 0
    tracks = absolute_tracks(midi)
    tempo = TempoMap(midi, tracks)
    releases = defaultdict(dict)
    for (_, pitch), events in key_lanes(tracks, range(len(tracks))).items():
        notes = list(paired_notes(events))
        onsets = [event[0] for event in events if event[-1]]
        seconds = [tempo.seconds(note[0]) for note in notes]
        # Match the melody itself and its upper-octave doubling, never the lower octave.
        for reference_pitch in (pitch, pitch - 12):
            for vocal_start, vocal_end in voices.get(reference_pitch, ()):
                index = bisect_left(seconds, vocal_start)
                nearby = range(max(0, index - 1), min(len(notes), index + 1))
                candidate = min(nearby, key=lambda i: abs(seconds[i] - vocal_start), default=None)
                if candidate is None or abs(seconds[candidate] - vocal_start) > onset_tolerance:
                    continue
                start, end, track, order = notes[candidate]
                release = tempo.seconds(end)
                target = min(vocal_end - .025, release + .85)
                if target - release < min_extension:
                    continue
                new_tick = tempo.tick(target)
                following = bisect_right(onsets, start)
                if following < len(onsets):
                    new_tick = min(new_tick, onsets[following] - 1)
                if tempo.seconds(new_tick) - release >= min_extension:
                    releases[track][order] = max(new_tick, releases[track].get(order, end))

    for track, changes in releases.items():
        events = tracks[track]
        updated = mido.MidiTrack()
        previous = 0
        for position in sorted(range(len(events)), key=lambda i: (changes.get(i, events[i][0]), i)):
            tick, event = events[position]
            tick = changes.get(position, tick)
            updated.append(event.copy(time=tick - previous))
            previous = tick
        midi.tracks[track] = updated
    if releases:
        midi.save(destination)
    return sum(map(len, releases.values()))
