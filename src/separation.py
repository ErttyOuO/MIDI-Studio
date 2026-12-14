"""Separate stereo audio locally and cache sample-aligned 16 kHz stems."""
from contextlib import ExitStack
import logging
import subprocess
import tempfile

import soundfile as sf
from pathlib import Path

import numpy as np

LOGGER = logging.getLogger(__name__)
RATE = 16000
BLOCK_SECONDS = 30
CONTEXT_SECONDS = 2
STEM_NAMES = ("vocals", "accompaniment")
ISOLATED_STEMS = ("vocals", "bass", "other")


def read_stems(job_dir, expected_samples, *, isolated=False, rhythm_drums=False):
    names = ISOLATED_STEMS if isolated else STEM_NAMES
    if rhythm_drums:
        names += ("drums",)
    paths = [job_dir / "stems" / (name + ".f32") for name in names]
    if not all(path.is_file() and path.stat().st_size == expected_samples * 4 for path in paths):
        return None
    return tuple(np.memmap(path, dtype="<f4", mode="r") for path in paths)


def _separate(job_dir, samples, report, device, isolated, rhythm_drums, drumless, source_path, backing_audio):
    from scipy.signal import resample_poly
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    model = get_model("htdemucs")
    rate = model.samplerate
    channels = model.audio_channels
    if (rate, channels) != (44100, 2):
        raise RuntimeError(f"unexpected htdemucs audio format: {rate} Hz, {channels} channels")
    vocals_index = model.sources.index("vocals")
    excluded = {"vocals", "drums"} if drumless else {"vocals"}
    other_indices = [index for index, name in enumerate(model.sources) if name not in excluded]
    names = ISOLATED_STEMS if isolated else STEM_NAMES
    if rhythm_drums:
        names += ("drums",)
    source_indices = [model.sources.index(name) for name in names] if isolated else None
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
        LOGGER.info("Demucs CUDA before separation: allocated=%d bytes", torch.cuda.memory_allocated())

    try:
        with tempfile.TemporaryDirectory(dir=job_dir) as scratch:
            scratch = Path(scratch)
            stereo_file = scratch / "input.f32"
            output = scratch / "stems"
            output.mkdir()
            command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
                       "-format_whitelist", "wav,mp3,flac,ogg,aac,mov,matroska,webm,aiff,asf",
                       "-i", str(source_path), "-map", "0:a:0", "-t", str(samples / RATE + 0.05),
                       "-ar", str(rate), "-ac", str(channels), "-f", "f32le", str(stereo_file)]
            subprocess.run(command, check=True, capture_output=True, timeout=180,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            frame_bytes = channels * 4
            frames = stereo_file.stat().st_size // frame_bytes
            if frames == 0:
                raise ValueError("Demucs input is empty")
            full_block = BLOCK_SECONDS * RATE
            context_frames = CONTEXT_SECONDS * rate

            with ExitStack() as stack, stereo_file.open("rb") as source, torch.inference_mode():
                outputs = [stack.enter_context((output / (name + ".f32")).open("wb")) for name in names]
                backing_outputs = {}
                if backing_audio:
                    for name in ("bass", "other", "drums"):
                        backing_outputs[model.sources.index(name)] = stack.enter_context(
                            sf.SoundFile(output / (name + ".flac"), mode="w", samplerate=rate, channels=channels,
                                         format="FLAC", subtype="PCM_24"))
                for start in range(0, samples, full_block):
                    length = min(full_block, samples - start)
                    first = max(0, start * rate // RATE - context_frames)
                    last = min(frames, ((start + length) * rate + RATE - 1) // RATE + context_frames)
                    source.seek(first * frame_bytes)
                    raw = source.read(max(0, last - first) * frame_bytes)
                    mix = torch.from_numpy(np.frombuffer(raw, dtype="<f4").reshape(-1, channels).T.copy())
                    scale = mix.mean(0).std().item() if mix.shape[1] >= 2 else 0.0
                    if mix.shape[1] >= 2 and scale <= 1e-7:
                        scale = mix.std().item()
                    if backing_outputs:
                        clip_first = round(start * rate / RATE)
                        clip_frames = round((start + length) * rate / RATE) - clip_first
                        clip_offset = clip_first - first
                    if scale > 1e-7:
                        average = mix.mean().item()
                        sources = apply_model(model, ((mix - average) / scale)[None], device=device,
                                              split=True, overlap=0.25, shifts=0, progress=False)[0]
                        for index, target in backing_outputs.items():
                            stereo = sources[index, :, clip_offset:clip_offset + clip_frames].T.cpu().numpy() * scale
                            stereo = np.pad(stereo, ((0, clip_frames - len(stereo)), (0, 0)))
                            target.write(np.clip(stereo, -1, 1))
                        if isolated:
                            stems = sources[source_indices]
                        else:
                            stems = torch.stack((sources[vocals_index], sources[other_indices].sum(0)))
                        stems = stems.mean(1).cpu().numpy() * scale
                        if not isolated:
                            stems[1] += average
                        mono = resample_poly(stems, 160, 441, axis=1)
                        offset = start - first * RATE // rate
                        mono = mono[:, offset:offset + length]
                    else:
                        for target in backing_outputs.values():
                            target.write(np.zeros((clip_frames, channels), dtype=np.float32))
                        mono = np.empty((len(names), 0), dtype=np.float32)
                    mono = np.pad(mono, ((0, 0), (0, length - mono.shape[1])))
                    for target, stem in zip(outputs, mono):
                        target.write(stem.astype("<f4", copy=False).tobytes())
                    report("分離人聲與伴奏", 5 + 28 * (start + length) / samples, device=device.upper(),
                           step_done=(start + length) / RATE, step_total=samples / RATE, step_unit="秒音訊")
                (output / "device").write_text(device.upper(), encoding="ascii")
            output.rename(job_dir / "stems")
    finally:
        # BagOfModels returns its members to CPU on success. Also offload after any failure.
        model.to("cpu")
        del model
        if device == "cuda":
            torch.cuda.empty_cache()
            LOGGER.info("Demucs CUDA released: allocated=%d bytes, peak=%d bytes",
                        torch.cuda.memory_allocated(), torch.cuda.max_memory_allocated())
    return read_stems(job_dir, samples, isolated=isolated, rhythm_drums=rhythm_drums)


def separate(job_dir, samples, report, *, isolated=False, rhythm_drums=False, drumless=False, source=None,
             backing_audio=False):
    """Use CUDA first, recover from CUDA OOM on CPU, and let the caller handle other failures."""
    import torch

    if rhythm_drums and not isolated:
        raise ValueError("A rhythm drum stem requires isolated source separation")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    source = job_dir / "input" if source is None else source
    try:
        return _separate(job_dir, samples, report, device, isolated, rhythm_drums, drumless, source, backing_audio)
    except torch.cuda.OutOfMemoryError:
        if device != "cuda":
            raise
        LOGGER.warning("Demucs ran out of CUDA memory, retrying on CPU.")
    # The failed call and its traceback are out of scope before the retry.
    torch.cuda.empty_cache()
    report("顯示記憶體不足，改用 CPU 分離", 5, device="CPU")
    return _separate(job_dir, samples, report, "cpu", isolated, rhythm_drums, drumless, source, backing_audio)


def vocal_gate(audio):
    """Check peak frame energy across a candidate note, including a quiet attack."""
    hop = 320
    padded = np.pad(audio, (0, -len(audio) % hop)).reshape(-1, hop)
    rms = np.sqrt(np.mean(np.square(padded), axis=1))
    reference = np.percentile(rms, 90) if rms.size else 0.0
    threshold = max(0.0015, min(0.020, 0.06 * reference))

    def audible(onset, offset):
        if offset <= onset:
            return False
        first = max(0, int(onset * RATE) // hop)
        last = min(len(rms), int(np.ceil(offset * RATE / hop)))
        return last > first and np.max(rms[first:last]) >= threshold

    return audible
