"""Local inference adapter for the author's YourMT3+ demo checkpoint."""
import logging
from math import ceil
import shutil
import sys
import tempfile
import wave
from collections import defaultdict
from pathlib import Path
import subprocess

import mido
import numpy as np
import tinysoundfont

from postprocess import VOICE_PROGRAMS, clean_tracks, piano_hands
from separation import RATE, read_stems, separate, vocal_gate
from rhythm import DEFAULT_ALIGNMENT, analyze_rhythm, load_rhythm, soft_quantize

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
EXPERIMENT = "mc13_256_g4_all_v7_mt3f_sqr_rms_moe_wf4_n8k2_silu_rope_rp_b80_ps2"
CHECKPOINT = ENGINE / "amt/logs/2024" / EXPERIMENT / "checkpoints/model.ckpt"
SOUNDFONT = ROOT / "assets/GeneralUser-GS.sf2"
MAX_SECONDS = 1800
MODEL = None
LOGGER = logging.getLogger(__name__)

sys.path[:0] = [str(ENGINE), str(ENGINE / "amt/src")]


def decode_audio(source, preview, *, preview_min_duration=0, waveform_seconds=None):
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "warning", "-y", "-filter_threads", "1", "-threads", "2",
         "-protocol_whitelist", "file,pipe",
         "-format_whitelist", "wav,mp3,flac,ogg,aac,mov,matroska,webm,aiff,asf",
         "-i", str(source), "-map", "0:a:0", "-t", str(MAX_SECONDS + 1 if waveform_seconds is None else waveform_seconds),
         "-ar", "16000", "-ac", "1", "-f", "f32le", "pipe:1",
         "-map", "0:a:0", "-t", str(MAX_SECONDS + 1),
         *(["-af", f"apad=whole_dur={preview_min_duration:.6f}"] if preview_min_duration else []),
         "-c:a", "libmp3lame",
         "-q:a", "4", "-ac", "2", str(preview)],
        capture_output=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode or not result.stdout:
        raise ValueError("無法讀取音訊。請確認檔案可播放，或改用 WAV、MP3、FLAC 或 M4A。")
    audio = np.frombuffer(result.stdout, dtype="<f4")
    if len(audio) > MAX_SECONDS * 16000:
        raise ValueError("音訊超過 30 分鐘，請切成較短的檔案。")
    return audio, b"filesize and duration do not match" in result.stderr


def load_model(report):
    global MODEL
    import torch
    from model_helper import load_model_checkpoint

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if MODEL is None:
        if not shutil.which("ffmpeg") or CHECKPOINT.stat().st_size < 1_000_000:
            raise RuntimeError("找不到 FFmpeg 或 YourMT3+ 模型。請先執行 setup.ps1。")
        report("載入 YourMT3+ 模型", 5, device=device.upper())
        if device == "cpu":
            torch.set_num_threads(min(8, torch.get_num_threads()))
        args = [
            EXPERIMENT + "@model.ckpt", "-p", "2024", "-tk", "mc13_full_plus_256",
            "-dec", "multi-t5", "-nl", "26", "-enc", "perceiver-tf", "-sqr", "1",
            "-ff", "moe", "-wf", "4", "-nmoe", "8", "-kmoe", "2", "-act", "silu",
            "-epe", "rope", "-rp", "1", "-ac", "spec", "-hop", "300", "-atc", "1",
            "-pr", "32", "-wb", "disabled",
        ]
        MODEL = load_model_checkpoint(args=args, device="cpu")
    if MODEL.device.type != device:
        if device == "cuda":
            torch.cuda.reset_peak_memory_stats()
        MODEL.to(device)
        LOGGER.info("YourMT3+ CUDA loaded: allocated=%d bytes", torch.cuda.memory_allocated())
    return MODEL


def offload_model():
    if MODEL is not None and MODEL.device.type == "cuda":
        import torch

        MODEL.to("cpu")
        torch.cuda.empty_cache()
        LOGGER.info("YourMT3+ CUDA released: allocated=%d bytes, peak=%d bytes",
                    torch.cuda.memory_allocated(), torch.cuda.max_memory_allocated())


def infer(audio, report):
    import torch
    from utils.audio import slice_padded_array
    from utils.event2note import merge_zipped_note_events_and_ties_to_notes
    from utils.note2event import mix_notes

    if MODEL is None:
        report('載入 YourMT3+ 模型', 5)
    model = load_model(report)
    frames = model.audio_cfg["input_frames"]
    rate = model.audio_cfg["sample_rate"]
    segments = slice_padded_array(audio[None, :], frames, frames)
    batch_size = 4 if model.device.type == "cuda" else 2
    predictions = []

    with torch.inference_mode():
        for start in range(0, len(segments), batch_size):
            batch = torch.from_numpy(segments[start:start + batch_size].astype(np.float32)).unsqueeze(1)
            tokens, _ = model.inference_file(bsz=batch_size, audio_segments=batch)
            predictions.extend(tokens)
            done = min(start + len(batch), len(segments))
            report("辨識音符", 10 + 78 * done / len(segments), device=model.device.type.upper(),
                   processed=round(min(len(audio), done * frames) / rate, 1))

    offsets = [i * frames / rate for i in range(len(segments))]
    groups = []
    for channel in range(model.task_manager.num_decoding_channels):
        events, _, _ = model.task_manager.detokenize_list_batches(
            [batch[:, channel, :] for batch in predictions], offsets, return_events=True,
        )
        notes, _ = merge_zipped_note_events_and_ties_to_notes(events)
        groups.append(notes)
    return model, mix_notes(groups)


def piano_midi(tracks, path, focus_voice=False, *, bpm=120, retrigger_merge_sec=0.065,
               sustain_gap_sec=0.040, min_dur_sec=0.080, melody_guard_sec=0.030,
               arranged=False):
    midi = mido.MidiFile(type=1, ticks_per_beat=480)
    tempo = mido.bpm2tempo(bpm)
    meta = midi.add_track("Conductor")
    meta.append(mido.MetaMessage("set_tempo", tempo=tempo, time=0))
    meta.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    if arranged:
        right = [note for track in tracks if track["program"] == 100 for note in track["notes"]]
        left = [note for track in tracks if track["program"] == 0 for note in track["notes"]]
    else:
        right, left = piano_hands(tracks, focus_voice=focus_voice, include_velocity=True,
                                  retrigger_merge_sec=retrigger_merge_sec, sustain_gap_sec=sustain_gap_sec,
                                  min_dur_sec=min_dur_sec, melody_guard_sec=melody_guard_sec)
    ticks_per_second = midi.ticks_per_beat * 1_000_000 / tempo
    min_duration_ticks = max(1, ceil(min_dur_sec * ticks_per_second - 1e-9))
    min_retrigger_ticks = ceil(retrigger_merge_sec * ticks_per_second - 1e-9)
    for channel, name, notes, velocity in (
        (0, "Right Hand (Melody)", right, 109),
        (1, "Left Hand (Accompaniment)", left, 62 if focus_voice else 78),
    ):
        track = midi.add_track(name)
        track.append(mido.Message("program_change", channel=channel, program=0))
        events = []
        last_start_by_key = {}
        for onset, end, key, *velocities in notes:
            start_tick = mido.second2tick(onset, midi.ticks_per_beat, tempo)
            end_tick = mido.second2tick(end, midi.ticks_per_beat, tempo)
            attack = velocity
            # Accompaniment carries a fourth field even when arranged on channel 0.
            if channel == 0 and not velocities:
                end_tick = max(start_tick + 1, end_tick)
            else:
                if end_tick - start_tick < min_duration_ticks:
                    continue
                previous = last_start_by_key.get(key)
                if previous is not None and start_tick - previous < min_retrigger_ticks:
                    continue
                last_start_by_key[key] = start_tick
                if channel == 1 and velocities and velocities[0] is not None:
                    attack = velocities[0]
            events.extend(((start_tick, attack, key), (end_tick, 0, key)))
        tick = 0
        for when, force, key in sorted(events):
            kind = "note_on" if force else "note_off"
            track.append(mido.Message(kind, channel=channel, note=key, velocity=force, time=when - tick))
            tick = when
    midi.save(path)


def render_midi(midi_path, wave_path, duration, *, soundfont=None):
    rate = 44100
    synth = tinysoundfont.Synth(samplerate=rate, gain=-12)
    sfid = synth.sfload((soundfont or SOUNDFONT).read_bytes())
    for channel in range(16):
        synth.program_select(channel, sfid, 0, 0, is_drums=channel == 9)
    elapsed = 0.0
    frame = 0
    with wave.open(str(wave_path), "wb") as output:
        output.setparams((2, 2, rate, 0, "NONE", "not compressed"))

        def write_until(target):
            nonlocal frame
            while frame < target:
                count = min(8192, target - frame)
                samples = np.frombuffer(synth.generate_simple(count), dtype='<f4')
                output.writeframesraw((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
                frame += count

        for message in mido.MidiFile(midi_path):
            elapsed += message.time
            write_until(round(elapsed * rate))
            if message.type == "program_change" and message.channel != 9:
                synth.program_select(message.channel, sfid, 0, message.program)
            elif message.type == "control_change" and message.control == 64:
                synth.control_change(message.channel, 64, message.value)
            elif message.type == "note_on" and message.velocity:
                synth.noteon(message.channel, message.note, message.velocity)
            elif message.type in ("note_on", "note_off"):
                synth.noteoff(message.channel, message.note)
        write_until(round((max(duration, elapsed) + 0.15) * rate))


def collect_tracks(notes, vocab, duration, origin=0.0, start=0.0, end=None, *, route="mix", audible=None):
    end = duration if end is None else end
    groups = defaultdict(list)
    for note in notes:
        onset = origin + note.onset
        if not start <= onset < end:
            continue
        offset = min(duration, onset + 0.085 if note.is_drum else origin + note.offset)
        if offset <= onset:
            continue
        program = 128 if note.is_drum else int(vocab.get(note.program, (note.program,))[0])
        if route == "vocals":
            if note.is_drum or not audible(note.onset, note.offset):
                continue
            program = 100
        elif route == "accompaniment" and program in VOICE_PROGRAMS:
            continue
        groups[program].append([round(onset, 4), round(offset, 4), int(note.pitch)])

    return [
        {"program": program,
         "name": "Drums" if program == 128 else vocab.get(program, (program, f"Program {program}"))[1],
         "drum": program == 128, "notes": sorted(events)}
        for program, events in sorted(groups.items())
    ]


def number(data, key, minimum, maximum, *, integer=False):
    value = data.get(key)
    if type(value) not in (float, int) or not minimum <= value <= maximum or (integer and int(value) != value):
        raise ValueError("請檢查段落時間、音高或位移數值。")
    return int(value) if integer else value


def edit_tracks(job_dir, tracks, undo, data, duration, report):
    action = data["action"]
    if action == "undo":
        if undo is None:
            raise ValueError("目前沒有可復原的修改。")
        return undo

    start = number(data, "start", 0, duration)
    end = number(data, "end", start, duration + 0.00001)
    selected_note = data.get("note") if action in ("shift", "delete") else None
    if selected_note is None and end - start < 0.00999:
        raise ValueError("請選擇至少 0.01 秒的段落。")
    target = number(data, "program", -1, 128, integer=True)
    by_program = {track["program"]: track for track in tracks}
    programs = set(by_program) if target == -1 else {target}
    result = {program: {**track, "notes": list(track["notes"])} for program, track in by_program.items()}

    if selected_note is not None and (target not in by_program or selected_note not in by_program[target]["notes"]):
        raise ValueError("選取的音符已變更，請在卷軸重新選取。")

    def within(note):
        if selected_note is not None:
            return note == selected_note
        return start <= note[0] < end

    if action in ("rerun", "voice"):
        if end - start > 90:
            raise ValueError("單次重辨識最多 90 秒，請縮小選取範圍。")
        if action == "voice":
            programs = VOICE_PROGRAMS
        report("讀取選取段落", 0)
        first = max(0, round((start - 2) * RATE))
        last = min(round(duration * RATE), round((end + 2) * RATE))
        origin = first / RATE
        stems = read_stems(job_dir, round(duration * RATE))
        if stems is not None:
            vocal, backing = stems
            detected = []
            if action == "voice" or target == -1 or target in VOICE_PROGRAMS:
                detected.extend(infer_tracks(vocal[first:last], report, duration, origin, "vocals"))
            if action == "rerun" and target not in VOICE_PROGRAMS:
                detected.extend(infer_tracks(backing[first:last], report, duration, origin, "accompaniment"))
        else:
            if action == "voice":
                LOGGER.warning("Job %s has no vocal stem; using mixed-audio voice inference.", job_dir.name)
            audio = read_section(job_dir / "original.mp3", origin, last / RATE)
            detected = infer_tracks(audio, report, duration, origin)
        detected = soft_quantize(detected, load_rhythm(job_dir), duration, region=(start, end))
        found = {}
        for track in detected:
            program = track["program"]
            if (target == -1 and action == "rerun") or program in programs:
                selected = [note for note in track["notes"] if within(note)]
                if selected:
                    found[program] = {**track, "notes": selected}
        if not found:
            raise ValueError("這次沒有找到符合的音符，原段落已保留。可改用另一種重辨識或手動新增音符。")
        # Keep existing parts for instruments the new pass did not detect.
        for program, new_track in found.items():
            old = result.get(program, {"notes": []})
            result[program] = {**new_track, "notes": [n for n in old["notes"] if not within(n)] + new_track["notes"]}
    elif action == "add":
        if target == 100 and target not in result:
            result[target] = {"program": 100, "name": "Singing Voice", "drum": False, "notes": []}
        if target not in result:
            raise ValueError("請選擇要新增音符的音軌。")
        pitch = number(data, "pitch", 0, 127, integer=True)
        result[target]["notes"].append([start, min(duration, end), pitch])
    else:
        if not any(within(note) for program in programs if program in result for note in result[program]["notes"]):
            raise ValueError("選取範圍內沒有音符起點，請擴大範圍或切換音軌。")
        delta = number(data, "shift_ms", -3000, 3000, integer=True) / 1000 if action == "shift" else 0
        steps = number(data, "semitones", -24, 24, integer=True) if action == "shift" else 0
        scale = number(data, "stretch", 50, 200) / 100 if action == "shift" else 1
        if action == "shift" and not delta and not steps and scale == 1:
            raise ValueError("請輸入要套用的音高、時間位移或節奏比例。")
        for program in programs.intersection(result):
            track = result[program]
            changed = []
            if track["drum"] and action == "shift" and steps and not delta and scale == 1:
                if target == 128:
                    raise ValueError("鼓組可微調拍點。若需要換鼓件，請刪除該音符並新增對應的 MIDI 鼓音。")
                continue
            for note in track["notes"]:
                if not within(note):
                    changed.append(note)
                elif action == "shift":
                    onset = min(max(0.0, start + (note[0] - start) * scale + delta), duration - 0.01)
                    offset = min(duration, onset + (note[1] - note[0]) * scale)
                    pitch = note[2] if track["drum"] else min(127, max(0, note[2] + steps))
                    changed.append([round(max(0.0, onset), 4), round(offset, 4), pitch, *note[3:]])
            track["notes"] = changed
    for track in result.values():
        track["notes"].sort()
    return [result[key] for key in sorted(result) if result[key]["notes"]]


def read_section(source, start, end, *, channels=1):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-ss", str(start), "-i", str(source),
               "-t", str(end - start), "-ar", str(RATE), "-ac", str(channels), "-f", "f32le", "pipe:1"]
    result = subprocess.run(command, capture_output=True, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode or not result.stdout:
        raise ValueError("無法讀取選取的原音段落。")
    audio = np.frombuffer(result.stdout, dtype="<f4")
    return audio if channels == 1 else audio.reshape(-1, channels)


def infer_tracks(audio, report, duration, origin=0.0, route="mix"):
    model, notes = infer(audio, report)
    audible = vocal_gate(audio) if route == "vocals" else None
    tracks = collect_tracks(notes, model.midi_output_inverse_vocab, duration, origin,
                            route=route, audible=audible)
    return clean_tracks(tracks, origin=origin)


def export_tracks(tracks, folder, duration, bpm=120, *, arranged=False, piano_solo=False):
    with tempfile.TemporaryDirectory(dir=folder.parent) as staging:
        output = Path(staging) / "exports"
        write_exports(tracks, output, duration, bpm, arranged=arranged, piano_solo=piano_solo)
        output.rename(folder)


def write_exports(tracks, folder, duration, bpm, *, arranged=False, piano_solo=False):
    folder.mkdir(exist_ok=True)
    modes = ["tracks", "piano"]
    if piano_solo:
        from piano_solo import write_piano

        write_piano(tracks, folder / "tracks.mid", bpm, hands=False)
        write_piano(tracks, folder / "piano.mid", bpm, hands=True)
    else:
        from utils.midi import note_event2midi
        from utils.note2event import note2note_event, trim_overlapping_notes
        from utils.note_event_dataclasses import Note

        pitched = [Note(False, t["program"], a, b, key, 1)
                   for t in tracks if not t["drum"] for a, b, key in t["notes"]]
        drums = [Note(True, 128, a, b, key, 1) for t in tracks if t["drum"] for a, b, key in t["notes"]]
        vocabulary = {t["program"]: (t["program"], t["name"]) for t in tracks}
        music_path = folder / "tracks.mid"
        tempo = mido.bpm2tempo(bpm)
        note_event2midi(note2note_event(trim_overlapping_notes(pitched) + drums, return_activity=False),
                        str(music_path), tempo=tempo, output_inverse_vocab=vocabulary)
        midi = mido.MidiFile(music_path)
        midi.tracks[0].insert(0, mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
        midi.tracks[0].insert(0, mido.MetaMessage("set_tempo", tempo=tempo, time=0))
        midi.save(music_path)
        piano_midi(tracks, folder / "piano.mid", bpm=bpm, arranged=arranged)
        if any(t["program"] in VOICE_PROGRAMS for t in tracks):
            piano_midi(tracks, folder / "lead.mid", focus_voice=True, bpm=bpm, arranged=arranged)
            modes.append("lead")

    if tracks:
        for name in modes:
            wav = folder / (name + ".wav")
            render_midi(folder / (name + ".mid"), wav, duration)
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav),
                 "-c:a", "libmp3lame", "-q:a", "4", str(folder / (name + ".mp3"))],
                check=True, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            wav.unlink()


def waveform_peaks(audio):
    width = max(1, (len(audio) + 479) // 480)
    return np.max(np.abs(np.pad(audio, (0, -len(audio) % width)).reshape(-1, width)), axis=1).round(3).tolist()


def decode_job_audio(job_dir):
    audio, duration_mismatch = decode_audio(job_dir / "input", job_dir / "original.mp3")
    sample_count = len(audio)
    duration = sample_count / RATE
    media = dict(original=True, duration=duration, sample_count=sample_count,
                 durationMismatch=duration_mismatch, waveform=waveform_peaks(audio))
    return audio, media


def prepare_audio_cache(job_dir):
    audio, media = decode_job_audio(job_dir)
    audio.astype("<f4", copy=False).tofile(job_dir / "prepared.f32")
    return audio, media


def prepare_audio(job_dir, report, *, prepared=None):
    if prepared is None:
        audio, media = decode_job_audio(job_dir)
    else:
        media = prepared
        audio = np.memmap(job_dir / "prepared.f32", dtype="<f4", mode="r",
                          shape=(media["sample_count"],))
    report("準備辨識", 4, **media)
    return audio, media["duration"]


def run(job_dir, report, alignment=DEFAULT_ALIGNMENT):
    audio, duration = prepare_audio(job_dir, report)
    report("載入 Demucs htdemucs", 5)
    offload_model()
    try:
        stems = separate(job_dir, len(audio), report)
        if stems is None:
            raise RuntimeError("Demucs returned incomplete stem caches")
    except Exception as error:
        LOGGER.warning("Demucs failed for job %s: %s. Falling back to mixed audio.", job_dir.name, error,
                       exc_info=True)
        stems = None
        report("音源分離失敗，改用混音辨識", 33, separation="fallback",
               separationNotice="音源分離未完成，已改用原始混音辨識。")

    if stems is None:
        rhythm_audio = audio
        rhythm_source = "mixture"
        routes = [("mix", audio, "辨識混音", 42, 47)]
    else:
        report("音源分離完成", 33, separation="demucs",
               separationDevice=(job_dir / "stems/device").read_text(encoding="ascii"))
        vocal, backing = stems
        rhythm_audio = backing
        rhythm_source = "accompaniment"
        routes = [("accompaniment", backing, "辨識伴奏", 42, 27),
                  ("vocals", vocal, "辨識人聲", 69, 20)]

    report("分析 BPM 與拍點", 35)
    rhythm = analyze_rhythm(job_dir, rhythm_audio, alignment, rhythm_source)
    report("節拍分析完成", 42, bpm=rhythm["bpm"], rhythmSource=rhythm["rhythmSource"])
    tracks = []
    for route, stem, label, base, span in routes:
        def report_route(stage, percent, **detail):
            report(label if percent >= 10 else stage, base + span * percent / 100, **detail)

        tracks.extend(infer_tracks(stem, report_route, duration, route=route))
    tracks.sort(key=lambda track: track["program"])
    tracks = soft_quantize(tracks, rhythm, duration)

    report("產生 MIDI 與試聽", 90)
    export_tracks(tracks, job_dir / "r0", duration, rhythm["bpm"])
    return tracks
