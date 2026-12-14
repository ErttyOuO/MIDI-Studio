"""Build an aligned PianoGlow audio override from piano and non-vocal stems."""
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import soundfile as sf

from gpu_queue import gpu_slot
from long_audio import clip_name, source_duration, write_audio
from piano_preview import CREDIT, yamaha_available, yamaha_font, yamaha_gain
from separation import RATE, separate
from song_library import write_record

LAYERS = ("piano", "drums", "bass", "other")
BACKING = ("bass", "other", "drums")
DEFAULTS = {"piano": 18, "drums": -6, "bass": -6, "other": -6}
DEFAULT_MASTER = -6
MIX_FORMAT = 3
CYMBAL_HZ, CYMBAL_DB = 6500, -4
TONES = {"classic": "GeneralUser GS（舊音色）", "yamaha": "Yamaha Disklavier"}
PREVIEW_RATE = 44100
PREVIEW_SECONDS = 6
DRUM_CROSSFEED = .11


def mix_tone(tone):
    if not isinstance(tone, str) or tone not in TONES:
        raise ValueError("請選擇 Yamaha 或舊鋼琴音色。")
    if tone == "yamaha" and not yamaha_available():
        raise ValueError("Yamaha 音色尚未安裝，請重新啟動下載或先選舊音色。")
    return tone


def mix_settings(data):
    if not isinstance(data, dict) or data.keys() != DEFAULTS.keys():
        raise ValueError("請提供每一軌的音量或靜音設定。")
    if any(gain is not None and (type(gain) is not int or not -45 <= gain <= 18)
           for gain in data.values()):
        raise ValueError("音量須為 −45 至 +18 dB 的整數。")
    if all(gain is None for gain in data.values()):
        raise ValueError("請至少開啟一軌。")
    return {layer: data[layer] for layer in LAYERS}


def has_backing(cache):
    try:
        info = [sf.info(cache / "stems" / (name + ".flac")) for name in BACKING]
    except (OSError, sf.LibsndfileError):
        return False
    return (all(stem.samplerate == 44100 and stem.channels == 2 and stem.frames > 0 for stem in info)
            and len({stem.frames for stem in info}) == 1)


def cache_backing(cache, stems_directory):
    if has_backing(cache):
        return
    cache.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="stems-", dir=cache) as staging:
        stems = Path(staging) / "stems"
        stems.mkdir()
        for layer in BACKING:
            source = stems_directory / (layer + ".flac")
            target = stems / source.name
            try:
                target.hardlink_to(source)
            except OSError:
                shutil.copyfile(source, target)
        target = cache / "stems"
        if target.is_dir():
            shutil.rmtree(target)
        stems.replace(target)


def prepare_backing(cache, source, report, check_cancel):
    if has_backing(cache):
        return
    if source is None:
        raise ValueError("找不到原音，無法加入背景聲部。")
    path, start, end = source
    with TemporaryDirectory(prefix="separation-", dir=cache) as staging:
        work = Path(staging)
        if end is not None:
            cut = work / "clip.wav"
            write_audio(path, cut, start, end)
            path = cut
        samples = round(source_duration(path) * RATE)
        with gpu_slot(lambda stage: report(stage, 6), check_cancel):
            check_cancel()
            def progress(stage, percent, **_):
                check_cancel()
                report(stage, 10 + min(1, percent / 33) * 68)
            stems = separate(work, samples, progress, isolated=True, rhythm_drums=True,
                             source=path, backing_audio=True)
            if stems is None:
                raise ValueError("無法取得對齊的鼓、貝斯與其他伴奏。")
            for stem in stems:
                stem._mmap.close()
        cache_backing(cache, work / "stems")


def render_mix(piano, stems, settings, output, *, piano_adjustment=0., master_db=DEFAULT_MASTER):
    command = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(piano)]
    layers = ["piano", *(layer for layer in LAYERS[1:] if settings[layer] is not None)]
    for layer in layers[1:]:
        command.extend(["-i", str(stems / (layer + ".flac"))])
    filters = []
    for i, layer in enumerate(layers):
        gain = settings[layer]
        volume = "0" if gain is None else f"{gain + (piano_adjustment if layer == 'piano' else 0):g}dB"
        stereo = "aresample=44100,aformat=channel_layouts=stereo"
        if layer == "drums":
            # Keep stereo transients but bring wide cymbals closer to the piano's center.
            cross = DRUM_CROSSFEED
            stereo += f",pan=stereo|c0={1-cross:g}*c0+{cross:g}*c1|c1={cross:g}*c0+{1-cross:g}*c1"
            stereo += f",treble=f={CYMBAL_HZ}:g={CYMBAL_DB}:t=s:w=1"
        filters.append(f"[{i}:a]{stereo},volume={volume}[m{i}]")
    nodes = "".join(f"[m{i}]" for i in range(len(layers)))
    filters.append(f"{nodes}amix=inputs={len(layers)}:duration=first:normalize=0,"
                   f"volume={master_db:g}dB,alimiter=limit=0.79:level=0:latency=1[out]")
    subprocess.run(command + ["-filter_complex", ";".join(filters), "-map", "[out]",
                              "-c:a", "pcm_s16le", str(output)],
                   capture_output=True, check=True, timeout=300,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def render_piano_layer(exports, output, tone):
    from transcription import render_midi

    duration = max(0, sf.info(exports / "piano.mp3").duration - .15)
    if tone == "yamaha":
        render_midi(exports / "piano.mid", output, duration, soundfont=yamaha_font())
        return yamaha_gain(output, exports / "piano.mp3")
    render_midi(exports / "piano.mid", output, duration)
    return 0.


def preview_piano_path(cache, revision, tone):
    return cache / "preview" / f"r{revision}-{tone}.wav"


def ready_preview(cache, revision, tone):
    path = preview_piano_path(cache, revision, tone)
    try:
        result = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        if path.is_file() and all((cache / "stems" / (name + ".flac")).is_file() for name in BACKING):
            return result
    except (OSError, ValueError):
        pass
    return None


def backing_peaks(stems):
    peaks = {}
    for name in BACKING:
        with sf.SoundFile(stems / (name + ".flac")) as audio:
            width = max(1, (len(audio) + 959) // 960)
            levels = np.array([np.max(np.abs(chunk)) for chunk in audio.blocks(blocksize=width, dtype="float32")])
            peaks[name] = (levels / max(.001, levels.max())).round(3).tolist()
    return peaks


def prepare_preview(folder, revision, tone, source, report, check_cancel):
    cache = folder / "pianoglow"
    path = preview_piano_path(cache, revision, tone)
    path.parent.mkdir(parents=True, exist_ok=True)
    prepare_backing(cache, source, report, check_cancel)
    check_cancel()
    report("準備可即時調整的鋼琴與伴奏", 84)
    with TemporaryDirectory(dir=path.parent) as staging:
        pending = Path(staging) / "piano.wav"
        adjustment = render_piano_layer(folder / f"r{revision}", pending, tone)
        piano = sf.info(pending)
        duration = sf.info(cache / "stems" / "drums.flac").duration
        result = {"state": "ready", "percent": 100, "revision": revision, "tone": tone,
                  "seconds": PREVIEW_SECONDS, "rate": PREVIEW_RATE, "layers": LAYERS,
                  "adjustment": adjustment, "frames": piano.frames,
                  "backing_duration": duration, "peaks": backing_peaks(cache / "stems")}
        check_cancel()
        pending.replace(path)
        write_record(path.with_suffix(".json"), result)
    for prior in path.parent.glob("r*-*.*"):
        if prior.is_file() and not prior.name.startswith(f"r{revision}-"):
            try:
                prior.unlink()
            except OSError:
                pass
    return result


def preview_chunk(cache, revision, tone, index):
    piano = preview_piano_path(cache, revision, tone)
    start = index * PREVIEW_SECONDS * PREVIEW_RATE
    frames = min(PREVIEW_SECONDS * PREVIEW_RATE, sf.info(piano).frames - start)
    if frames <= 0:
        return None
    samples = np.zeros((len(LAYERS), frames, 2), dtype="<i2")
    for i, name in enumerate(LAYERS):
        path = piano if name == "piano" else cache / "stems" / (name + ".flac")
        with sf.SoundFile(path) as track:
            if start >= len(track):
                continue
            track.seek(start)
            data = track.read(frames, dtype="int16", always_2d=True)
        if name == "drums":
            data = np.rint((1 - DRUM_CROSSFEED) * data + DRUM_CROSSFEED * data[:, ::-1]).astype("<i2")
        samples[i, :len(data)] = data
    return samples.tobytes()


def ready_mix(cache, revision):
    try:
        result = json.loads((cache / "latest.json").read_text(encoding="utf-8"))
        if result["revision"] == revision and all(
                (cache / f"{result['token']}.{ext}").is_file() for ext in ("wav", "zip")):
            return result
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def build_package(folder, revision, token, settings, source, name, report, check_cancel,
                  *, tone="classic", master_db=DEFAULT_MASTER):
    tone = mix_tone(tone)
    cache = folder / "pianoglow"
    cache.mkdir(exist_ok=True)
    exports = folder / f"r{revision}"
    if any(settings[layer] is not None for layer in BACKING):
        prepare_backing(cache, source, report, check_cancel)
    check_cancel()
    report("混合鋼琴與背景聲部", 84)
    with TemporaryDirectory(prefix="export-", dir=cache) as staging:
        work = Path(staging)
        override = work / "audio-override.wav"
        piano = work / "piano.wav"
        adjustment = render_piano_layer(exports, piano, tone if settings["piano"] is not None else "classic")
        render_mix(piano, cache / "stems", settings, override, piano_adjustment=adjustment, master_db=master_db)
        check_cancel()
        report("打包 PianoGlow 檔案", 94)
        package = work / "package.zip"
        labels = {"piano": "鋼琴", "drums": "鼓組", "bass": "原曲貝斯", "other": "其他原曲伴奏"}
        gains = "\n".join(f"{labels[layer]}  " + ("靜音" if gain is None else f"{gain:+d} dB")
                          for layer, gain in settings.items())
        suffix = Path(name).suffix.lower()
        title = clip_name(Path(name).stem if suffix in (
            ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".aif", ".aiff", ".wma", ".opus", ".webm") else name)
        score_name, wave_name = f"{title}.mid", f"{title} - Audio Override.wav"
        guide = (f"{title}\n\n1. 解壓縮後，在 PianoGlow 匯入「{score_name}」。"
                 f"\n2. 在 Player 的 Audio Override 選擇「{wave_name}」。"
                 "\n3. 從 0:00 播放。混音已包含鋼琴與選取的背景聲部。"
                 "\nMania 可載入這份 MIDI 譜面。實測「播放器中的歌曲」只帶入譜面，替換的 WAV 不會跟著匯入。"
                 f"\n\n鋼琴音色　{TONES[tone] if settings['piano'] is not None else '靜音'}"
                 f"\n音量設定\n{gains}\n輸出總音量  {master_db:+d} dB\n")
        if tone == "yamaha" and settings["piano"] is not None:
            guide += ("\nYamaha Disklavier Pro Piano Multisamples\n" + CREDIT
                      + "\nhttps://freepats.zenvoid.org/Piano/acoustic-grand-piano.html"
                      + "\nhttps://creativecommons.org/licenses/by/3.0/\n")
        with ZipFile(package, "w", compression=ZIP_DEFLATED, compresslevel=3) as zip_file:
            zip_file.write(exports / "piano.mid", score_name)
            zip_file.write(override, wave_name)
            zip_file.writestr(f"{title} - 使用說明.txt", guide.encode("utf-8-sig"))
        override.replace(cache / f"{token}.wav")
        package.replace(cache / f"{token}.zip")
    data = {"state": "ready", "percent": 100, "stage": "試聽和 ZIP 已就緒",
            "token": token, "revision": revision, "settings": settings, "tone": tone,
            "master_db": master_db, "mix_format": MIX_FORMAT}
    write_record(cache / "latest.json", data)
    for path in cache.iterdir():
        if path.suffix in (".zip", ".mp3", ".wav") and path.stem != token:
            try:
                path.unlink()
            except OSError:
                pass
    return data
