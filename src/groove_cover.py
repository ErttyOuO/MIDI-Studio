"""Opt-in piano arrangement from a Tsumugi source MIDI, before cover generation."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import contextmanager
import logging
from pathlib import Path
from statistics import median

import mido
import pretty_midi

from groove_articulation import phrase_stem
from postprocess import piano_hands


def source_melody(instruments):
    notes = [[note.start, note.end, note.pitch] for track in instruments
             if not track.is_drum and track.name.strip().casefold() == "melody" for note in track.notes
             if 43 <= note.pitch <= 88 and note.end - note.start >= .09]
    if not notes:
        raise ValueError("這段原音沒有辨識到可用的主旋律。可改選有主唱的段落，或用純鋼琴分析同一段。")
    return notes


def prepare_parts(instruments, *, stems=None):
    voice = source_melody(instruments)
    bass_notes, backing = [], []
    bass_tracks = [track for track in instruments if not track.is_drum and 32 <= track.program <= 39]
    bass = max(bass_tracks, key=lambda track: len(track.notes), default=None)
    for track in instruments:
        if track.is_drum or track.name.strip().casefold() == "melody":
            continue
        if track is bass:
            bass_notes.extend([note.start, note.end, note.pitch, round(53 + .17 * note.velocity)]
                              for note in track.notes)
        elif 0 <= track.program <= 7 or 16 <= track.program <= 28:
            plucked = track.program >= 24
            for note in track.notes:
                if not 48 <= note.pitch <= 76 or note.velocity < 46:
                    continue
                # Keep the source attack and articulation. Calm sustained keys before backing piles up.
                end = min(note.end, note.start + (.45 if plucked else 1.85))
                backing.append([note.start, end, note.pitch, round(38 + .18 * note.velocity) - (3 if stems else 0)])

    if stems:
        voice = phrase_stem(voice, stems[0])
        bass_notes = phrase_stem([note[:3] for note in bass_notes if note[1] - note[0] >= .080],
                                stems[1], bass=True)
    for start, end, pitch, velocity in bass_notes:
        while pitch < 28:
            pitch += 12
        while pitch > 50:
            pitch -= 12
        backing.append([start, end, pitch, velocity])
    right, left = piano_hands([
        {"program": 100, "drum": False, "notes": voice},
        {"program": 0, "drum": False, "notes": backing},
    ], focus_voice=True, backing_limit=4, include_velocity=True)
    if stems:
        strengths = {(start, key): velocity for start, _, key, velocity in voice}
        right = [note + [strengths[note[0], note[2]]] for note in right]
    return right, left


def write_groove_cover(source_path, target_path, *, stems=None, tempo_hint=None):
    source = pretty_midi.PrettyMIDI(str(source_path))
    right, left = prepare_parts(source.instruments, stems=stems)
    tempos = [tempo for tempo in source.get_tempo_changes()[1] if 45 <= tempo <= 220]
    bpm = tempo_hint if tempo_hint is not None else round(median(tempos), 3) if tempos else 120
    write_parts(target_path, right, left, bpm)
    return bpm


def write_parts(target_path, right, left, bpm):
    from transcription import piano_midi

    piano_midi([{"program": 100, "notes": [note[:3] for note in right]}, {"program": 0, "notes": left}],
               target_path, focus_voice=True, bpm=bpm, arranged=True)
    if right and len(right[0]) == 4:
        # Apply the optional melody dynamics to this export alone.
        midi = mido.MidiFile(target_path)
        tempo = mido.bpm2tempo(bpm)
        strengths = {(mido.second2tick(start, midi.ticks_per_beat, tempo), key): velocity
                     for start, _, key, velocity in right}
        tick = 0
        for event in midi.tracks[1]:
            tick += event.time
            if event.type == "note_on" and event.velocity:
                event.velocity = strengths[tick, event.note]
        midi.save(target_path)


def phrase_groove_backing(source_path, groove_path, target_path, bpm):
    """Restore the source accompaniment's ring and instrument changes in Groove."""
    source = pretty_midi.PrettyMIDI(str(source_path))
    parts = pretty_midi.PrettyMIDI(str(groove_path)).instruments
    notes = lambda part: [[n.start, n.end, n.pitch, n.velocity] for n in part.notes]
    right = sorted(note for part in parts if part.name.startswith("Right Hand") for note in notes(part))
    left = sorted(note for part in parts if part.name.startswith("Left Hand") for note in notes(part))
    starts = [note[0] for note in left]
    max_length = max([1.6, *(b - a for a, b, _, _ in left)])
    lead = defaultdict(list)
    for start, end, key, _ in right:
        lead[key].append((start, end))

    def available(start, end, key):
        nearby = left[bisect_left(starts, start - max_length):bisect_left(starts, end + .03)]
        for onset, release in lead[key]:
            if release <= start - .03:
                continue
            if onset >= end + .03:
                break
            end = min(end, onset - .03)
            break
        for onset, release, pitch, _ in nearby:
            if pitch == key and release > start and onset < end:
                end = min(end, onset - .03)
        overlapping = [note for note in nearby if note[0] < end and note[1] > start]
        for at in sorted([start, *(note[0] for note in overlapping if note[0] > start)]):
            if sum(note[0] <= at < note[1] for note in overlapping) >= 4:
                return at
        return end

    guitars = defaultdict(list)
    for track in source.instruments:
        if not track.is_drum and 24 <= track.program <= 28:
            guitars[track.program].extend(notes(track))
    guitar_lanes = defaultdict(list)
    guitar_attacks = {}
    for program, guitar in guitars.items():
        guitar_attacks[program] = sorted({note[0] for note in guitar})
        for note in guitar:
            guitar_lanes[note[2]].append((note[0], note[1], program))
    for note in left:
        start, end, key, velocity = note
        matches = [item for item in guitar_lanes[key] if abs(item[0] - start) <= .006]
        if not matches:
            continue
        onset, release, program = min(matches, key=lambda item: abs(item[0] - start))
        if key >= 60:
            high = min(1., (key - 59) / 11)
            note[3] = max(32, round(velocity - high * (10 if program == 26 else 5)))
        if release - onset >= .68 and .39 <= end - start <= .46:
            attacks = guitar_attacks[program]
            index = bisect_right(attacks, onset + .12)
            next_attack = attacks[index] if index < len(attacks) else float("inf")
            limit = min(release, next_attack, start + 1.55)
            if limit > end + .12:
                note[1] = max(end, available(end, limit, key))

    basses = sorted((part for part in source.instruments if not part.is_drum and 32 <= part.program <= 39),
                    key=lambda part: len(part.notes), reverse=True)
    if len(basses) > 1:
        bass_spans = sorted((n.start, n.end) for n in basses[0].notes if n.end - n.start >= .08)
        for start, end, key, velocity in sorted(note for part in basses[1:] for note in notes(part)):
            if end - start < .14 or velocity < 64:
                continue
            if any(onset < end + .06 and release > start - .12 for onset, release in bass_spans):
                continue
            key += 12 * max(0, (28 - key + 11) // 12)
            key -= 12 * max(0, (key - 50 + 11) // 12)
            release = available(start, min(end, start + 1.5), key)
            if release - start >= .14:
                index = bisect_right(starts, start)
                starts.insert(index, start)
                left.insert(index, [start, release, key, min(66, round(48 + .14 * velocity))])
                bass_spans.append((start, release))

    write_parts(target_path, right, left, bpm)


def stabilize_anime(groove_path, anime_notes, target_path, bpm, *, accent_share=0.):
    """Use the recorded accompaniment's attacks and an anime lead anchored to the vocal line."""
    parts = pretty_midi.PrettyMIDI(str(groove_path)).instruments
    melody = sorted([note.start, note.end, note.pitch, note.velocity] for part in parts
                    if part.name.startswith("Right Hand") for note in part.notes)
    backing = [[note.start, note.end, note.pitch, note.velocity] for part in parts
               if part.name.startswith("Left Hand") for note in part.notes]
    by_key = defaultdict(list)
    for note in sorted(anime_notes):
        by_key[note[2]].append(note)
    starts = {key: [note[0] for note in notes] for key, notes in by_key.items()}
    used = set()
    lead = []
    for start, end, key, velocity in melody:
        candidates = []
        for pitch in (key, key + 12):
            lane = starts.get(pitch, [])
            for match in by_key[pitch][bisect_left(lane, start - .085):bisect_right(lane, start + .085)]:
                if tuple(match) not in used:
                    candidates.append(match)
        if candidates:
            item = min(candidates, key=lambda note: (key != note[2], abs(start - note[0])))
            used.add(tuple(item))
            onset, release, pitch, attack = item
            lead.append([onset, max(end, min(release, end + .12)), pitch, attack])
        else:
            lead.append([start, end, key, velocity])
    lead.sort()
    for previous, following in zip(lead, lead[1:]):
        previous[1] = min(previous[1], following[0])

    # Keep backing verbatim unless a same-key overlap would interfere with the lead.
    occupied = defaultdict(list)
    for start, end, pitch, _ in lead:
        if end > start:
            occupied[pitch].append((start, end))
    clean = []
    for start, end, pitch, velocity in backing:
        for onset, release in occupied.get(pitch, ()):
            if release <= start:
                continue
            end = min(end, onset - .030)
            break
        if end - start >= .080 - .001:
            clean.append([start, end, pitch, velocity])
    if accent_share:
        clean.extend(anime_accents(clean, lead, anime_notes, used, accent_share))
    # Play high notes with a lighter attack while keeping the singer's timing and holds.
    for note in lead:
        pitch, velocity = note[2:]
        high_register = min(1., max(0., (pitch - 65) / 9))
        reduction = high_register * (4 + .30 * max(0, velocity - 78))
        note[3] = max(1, round(velocity - reduction))
    write_parts(target_path, [note for note in lead if note[1] > note[0]], clean, bpm)
    return len(used)


def anime_accents(backing, lead, anime_notes, used, share):
    """Bring back quiet inner-voice attacks supported by the stable arrangement."""
    if not backing:
        return []
    backing = sorted(backing)
    starts = [note[0] for note in backing]
    vocal_lanes = defaultdict(list)
    for start, end, pitch, _ in lead:
        vocal_lanes[pitch].append((start, end))
    candidates = []
    for note in anime_notes:
        start, release, pitch, velocity = note
        if tuple(note) in used or not 51 <= pitch <= 72 or release - start < .095:
            continue
        end = min(release, start + .32)
        nearby = backing[bisect_left(starts, start - 2):bisect_right(starts, end + .16)]
        chord = [item for item in nearby if item[0] <= start + .09 and item[1] >= start - .15]
        if not chord:
            continue
        bass = min(item[2] for item in chord)
        harmonic = any(item[2] % 12 == pitch % 12 for item in chord)
        if not harmonic and (bass > 50 or (pitch - bass) % 12 not in (3, 4, 5, 7, 8, 9)):
            continue
        if any((key == pitch and onset < end + .16 and stop > start - .16)
               or (abs(key - pitch) == 1 and onset < end and stop > start)
               for onset, stop, key, _ in nearby):
            continue
        if any(onset < end + .030 and stop > start - .030
               for key in (pitch - 1, pitch, pitch + 1)
               for onset, stop in vocal_lanes[key]):
            continue
        overlapping = [item for item in nearby if item[0] < end and item[1] > start]
        if any(sum(item[0] <= t < item[1] for item in overlapping) >= 4
               for t in [start, *(item[0] for item in overlapping if item[0] > start)]):
            continue
        accent = [start, end, pitch, min(53, max(43, round(velocity * .65)))]
        candidates.append((not harmonic, -velocity, accent))

    accents = []
    accent_starts = []
    limit = round(len(backing) * share)
    for _, _, accent in sorted(candidates):
        if len(accents) >= limit:
            break
        index = bisect_left(accent_starts, accent[0])
        if any(abs(accent[0] - onset) < .36 for onset in accent_starts[max(0, index - 1):index + 1]):
            continue
        accent_starts.insert(index, accent[0])
        accents.insert(index, accent)
    return accents


@contextmanager
def isolated_song(audio, report=None, *, keep_backing=None):
    from tempfile import TemporaryDirectory

    from long_audio import source_duration
    from separation import RATE, separate

    frames = round(source_duration(audio) * RATE)

    def progress(_, percent, **details):
        if report:
            report("Groove · 分離人聲與貝斯", 55 + .6 * percent, **details)

    with TemporaryDirectory(prefix="midi-groove-stems-", ignore_cleanup_errors=True) as temp:
        stems = separate(Path(temp), frames, progress, isolated=True,
                         rhythm_drums=keep_backing is not None, source=audio, backing_audio=keep_backing is not None)
        if stems is None:
            raise RuntimeError("無法確認原音分軌的長度。")
        try:
            if keep_backing is not None:
                from pianoglow import cache_backing

                try:
                    cache_backing(keep_backing, Path(temp) / "stems")
                except OSError:
                    logging.getLogger(__name__).exception("Unable to cache backing stems for PianoGlow")
            yield stems[:3]
        finally:
            # The caller can still hold references when the Windows temporary directory closes.
            for stem in stems:
                stem._mmap.close()


def analyze_stems(stems, report=None, check_cancel=None):
    import torch
    from groove_articulation import StemFrames
    from melody import release_pitch_model

    device = "cuda" if torch.cuda.is_available() else "cpu"
    try:
        if report:
            report("Groove · 分析主旋律收音與力度", 76, device=device.upper())
        melody = StemFrames.analyze(stems[0], bass=False, device=device, check_cancel=check_cancel)
        if report:
            report("Groove · 分析貝斯延音與頓點", 82)
        return melody, StemFrames.analyze(stems[1], bass=True, device=device, check_cancel=check_cancel)
    finally:
        release_pitch_model()


def analyze_song(audio, *, report=None, check_cancel=None):
    with isolated_song(audio, report) as stems:
        return analyze_stems(stems, report, check_cancel)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="以 Tsumugi 的 source.mid 試作主旋律、貝斯與和弦鋼琴改編。")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--audio", type=Path, help="用原音的分軌校正人聲和貝斯的收音及力度")
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error("輸出須使用不同於來源 MIDI 的檔名。")
    if args.audio and args.audio.resolve() == args.output.resolve():
        parser.error("輸出須使用不同於原始音訊的檔名。")
    if args.audio and not args.audio.is_file():
        parser.error("找不到原始音訊。")
    write_groove_cover(args.source, args.output, stems=analyze_song(args.audio) if args.audio else None)
