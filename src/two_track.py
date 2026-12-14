"""Run the back-to-back two-track trial without routing through the web app."""
import argparse
import hashlib
import json
import logging
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import mido
import numpy as np

from accompaniment import arrange_backing, transcribe_harmony
from melody import (CHROMA_HOP, cqt_chroma, describe_key, energy_floor, frame_rms,
                    key_context, pitch_frames, pitch_notes, release_pitch_model, tune_melody)
from quality import (MAX_ATTACKS, MAX_VOICES, MIN_SIMILARITY, References, bounds, diagnose,
                     refine, score_pass, timing_metrics)
from rhythm import estimate_score_rhythm
from separation import RATE, read_stems, separate
from transcription import decode_audio, render_midi


def write_midi(target, melody, backing, bpm, cello, *, origin=0.0):
    midi = mido.MidiFile(type=1, ticks_per_beat=480)
    tempo = mido.bpm2tempo(bpm)
    meta = midi.add_track("Conductor")
    meta.append(mido.MetaMessage("set_tempo", tempo=tempo, time=0))
    meta.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    parts = ((melody, "Melody", 42 if cello else 0, 100 if cello else 105),
             (backing, "Piano Accompaniment", 0, 65 if cello else 68))
    for channel, (notes, name, program, velocity) in enumerate(parts):
        track = midi.add_track(name)
        track.append(mido.Message("program_change", channel=channel, program=program, time=0))
        events = []
        for note in notes:
            a = mido.second2tick(note.start - origin, 480, tempo)
            b = mido.second2tick(note.end - origin, 480, tempo)
            # Avoid extending a cap-trimmed fragment into the next chord.
            if b - a <= 1:
                continue
            events.extend(((a, velocity, note.pitch), (b, 0, note.pitch)))
        previous = 0
        for tick, force, key in sorted(events):
            track.append(mido.Message("note_on" if force else "note_off", channel=channel,
                                      note=key, velocity=force, time=tick - previous))
            previous = tick
    midi.save(target)


FIELDS = (
    ("vocal_similarity", "主旋律相似度（中位數目標 ≥0.65）", "score"),
    ("backing_similarity", "伴奏相似度（中位數目標 ≥0.65）", "score"),
    ("short", "主旋律 <80 ms 碎音（目標 <10%）", "percent"),
    ("octaves", "孤立八度候選", "integer"),
    ("in_key", "音符時長在調內（目標 ≥85%）", "percent"),
    ("internal", "伴奏內小二度碰撞（目標 <3%）", "percent"),
    ("cross", "主旋律與伴奏小二度碰撞（目標 <2%）", "percent"),
    ("attacks", "任一秒最高伴奏起音數（>14 為暴衝）", "integer"),
    ("polyphony", "伴奏最大同時音數（上限 5）", "integer"),
    ("bass", "伴奏發聲時的低音覆蓋", "percent"),
    ("silent", "靜音內主旋律活動（目標 <1%）", "percent"),
    ("grid_ms", "格線對齊殘差中位數（目標 ≤5 ms）", "ms"),
    ("sync_ms", "左右手共同格點同步誤差中位數（目標 ≤3 ms）", "ms"),
    ("max_sync_ms", "左右手共同格點最大同步誤差", "ms"),
    ("exact_ticks", "左右手完全同 tick 的共同格點數", "integer"),
    ("shared_ticks", "可比對的共同格點數", "integer"),
)


def fmt(value, kind):
    if value is None:
        return "—"
    if kind == "percent":
        return f"{value:.1%}"
    if kind == "ms":
        return f"{value:.2f} ms"
    return f"{value:.3f}" if kind == "score" else str(value)


def flags(stats):
    reasons = []
    names = (("vocal_similarity", "主旋律相似度"), ("backing_similarity", "伴奏相似度"))
    for key, label in names:
        if stats[key] is not None and stats[key] < MIN_SIMILARITY:
            reasons.append(label + "<0.45")
    if (stats["short"] or 0) >= 0.10:
        reasons.append("碎音≥10%")
    if stats["octaves"]:
        reasons.append("孤立八度")
    if stats["in_key"] is not None and stats["in_key"] < 0.85:
        reasons.append("調內時長<85%")
    if (stats["internal"] or 0) >= 0.03:
        reasons.append("伴奏內碰撞≥3%")
    if (stats["cross"] or 0) >= 0.02:
        reasons.append("跨軌碰撞≥2%")
    if stats["attacks"] > MAX_ATTACKS or stats["polyphony"] > MAX_VOICES:
        reasons.append("起音或發音數過密")
    if stats["bass"] == 0:
        reasons.append("有伴奏但無低音")
    if (stats["silent"] or 0) >= 0.01:
        reasons.append("靜音殘留≥1%")
    return "、".join(reasons)


def stamp(seconds):
    minutes = int(seconds // 60)
    return f"{minutes}:{seconds % 60:05.2f}"


def report_text(source, rhythm, grid, calibration, key, refs, device, model, tuned,
                summary, phases, accepted):
    windows = bounds(refs.duration)
    final = phases[-1]
    anomalies = [(a, b, flags(item)) for (a, b), item in zip(windows, final) if flags(item)]
    lag, applied, matches = calibration
    lines = [
        f"# {source.name} · 兩軌自我回測",
        "",
        f"- 長度 {stamp(refs.duration)}。全曲估計調性 **{describe_key(key)}**。"
        f"鼓組與低音估計 Tempo **{rhythm.bpm:.3f} BPM**"
        f"{'（節拍證據不足，使用預設值）' if not rhythm.detected else ''}。",
        f"- 音高模型 torchcrepe full（{device.upper()}），和聲模型 {model}。"
        f"低信心主旋律在 Pass 1 校準了 {tuned} 顆音。鼓組只參與節奏分析。",
        f"- Pass 2 只提議一輪修改。最後採用 **{len(accepted)} / {len(windows)}** 個視窗。"
        "任一聲部聲學相似度下降超過 0.02 即拒絕，且至少有一個相似度、碰撞率或碎音率改善 0.01。",
        f"- Pass 3 以固定 4/4 網格對齊。第一個估計重拍在原音 **{rhythm.downbeat_offset:.3f} 秒**，"
        f"MIDI／MP3 開頭補 **{-rhythm.origin:.3f} 秒**，使該重拍對應到小節線。",
        f"- 人聲與節奏峰值匹配 {matches} 次，延遲中位數 {lag * 1000:.1f} ms，"
        f"採用的系統性預校準 {applied * 1000:.1f} ms。"
        f"每兩小節選四等分 {grid.divisions.count(4)} 段、三連音 {grid.divisions.count(3)} 段。",
        "- 同步值取兩手都在同一格點 ±0.45 個細分步長內、且各手最靠近該點的起音，"
        "以 MIDI tick 換算誤差。格線殘差包含所有音符，在四階段共用同一套格線。"
        "Pass 3 優先對齊樂譜，聲學護欄只用於 Pass 2。",
        "- CQT 與 MIDI chroma 在約 32 ms 時間格比較。相似度是各有效 2 秒窗的中位數，"
        "碰撞按發聲時間框計算，力度不參與比對。— 表示該段無可用分母。調性與相似度均為聲學估算。",
        "- MIDI 寫檔會略過取整後不超過 1 tick 的片段，避免極短裁切殘片延長至下一個和弦並超出同時發音上限。",
        "",
        "## 全曲比較",
        "",
        "| 指標 | Pass 1 | Pass 2 候選 | Pass 2 採用後 | Pass 3 |",
        "|---|---:|---:|---:|---:|",
    ]
    for field, label, kind in FIELDS:
        values = " | ".join(fmt(item[field], kind) for item in summary)
        lines.append(f"| {label} | {values} |")
    lines += ["", "## 採用後仍異常的秒數", ""]
    lines.extend(f"- {stamp(a)}–{stamp(b)}（{a:.2f}–{b:.2f} 秒） · {reason}" for a, b, reason in anomalies)
    if not anomalies:
        lines.append("沒有異常視窗。")
    lines += ["", "## 每兩秒檢查", "",
              "時間沿用原曲，尚未加上開頭留白。每格依序為 **Pass 1 → Pass 2 候選 → Pass 2 採用後 → Pass 3**。", "",
              "| 時間 | 局部調性 | 採用 Pass 2 | 旋律相似 | 伴奏相似 | 碎音 | 八度 | 調內 | 伴奏碰撞 | 跨軌碰撞 | 每秒起音 | 最大和弦 | 低音覆蓋 | 靜音殘留 | 格線殘差 | 雙手中位誤差 | 雙手最大誤差 | 同 tick 數 | 共同格點數 |",
              "|" + "---|" * (len(FIELDS) + 3)]
    for i, (a, b) in enumerate(windows):
        cells = [" → ".join(fmt(values[i][field], kind) for values in phases) for field, _, kind in FIELDS]
        local = int(refs.local_keys[min(len(refs.local_keys) - 1, int((a + b) / 2 * RATE / CHROMA_HOP))])
        lines.append(f"| {stamp(a)}–{stamp(b)} | {describe_key(local)} | {'是' if i in accepted else '否'} | "
                     + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def source_hash(source):
    with source.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def analyze(source, out, report=print):
    import torch

    device = "cuda" if torch.cuda.is_available() else "cpu"
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as temp:
        mixed, _ = decode_audio(source, Path(temp) / "source.mp3")
        metadata = {"sha256": source_hash(source), "samples": len(mixed)}
        metadata_path = out / "source.json"
        if metadata_path.exists() and json.loads(metadata_path.read_text(encoding="ascii")) != metadata:
            raise ValueError("輸出資料夾的音源快取屬於其他歌曲。請使用新的輸出資料夾。")
        metadata_path.write_text(json.dumps(metadata), encoding="ascii")
        stems = read_stems(out, len(mixed), isolated=True, rhythm_drums=True)
        duration = len(mixed) / RATE
        if stems is None:
            if (out / "stems").exists():
                raise ValueError("目前資料夾已存放舊版分離快取。請另指定一個輸出資料夾以產生節奏鼓軌。")
            stems = separate(out, len(mixed), lambda stage, pct, **_: report(f"{stage} {pct:.0f}%"),
                             isolated=True, rhythm_drums=True, source=source)
        if stems is None:
            raise RuntimeError("分離未產生完整的 vocals / bass / other / drums 快取")
        del mixed
        vocal, bass, other, drums = stems
        backing = np.asarray(bass) + other

        report("抽取 vocal / bass F0 與 periodicity")
        try:
            lead, midi, _ = pitch_notes(vocal, *pitch_frames(vocal, device=device))
            low, _, _ = pitch_notes(bass, *pitch_frames(bass, bass=True, device=device), bass=True)
        finally:
            release_pitch_model()

        report(f"建立 CQT 與整體／局部音階（初步人聲 {len(lead)}、低音 {len(low)}）")
        vc, bc, oc = cqt_chroma(vocal), cqt_chroma(backing), cqt_chroma(other)
        total = np.asarray(vocal) + backing
        key, local, scales = key_context(cqt_chroma(total), total)
        lead, tuned = tune_melody(lead, midi, scales, vc)
        v_rms = frame_rms(vocal, CHROMA_HOP, vc.shape[1])
        b_rms = frame_rms(backing, CHROMA_HOP, bc.shape[1])
        refs = References(vc, bc, oc, scales, local, v_rms >= energy_floor(v_rms),
                          b_rms >= energy_floor(b_rms), duration)
        rhythm = estimate_score_rhythm(drums, bass, vocal, other)
        report(f"估計 {describe_key(key)} / {rhythm.bpm:.3f} BPM，辨識其他伴奏的鋼琴和聲")
        harmony, model = transcribe_harmony(other, oc, scales, device)
        first_backing = arrange_backing(low + harmony, lead)
        report(f"Pass 1 自我回測與 Pass 2 微調（初版伴奏 {len(first_backing)} 音）")
        second_lead, second_backing, summary, phases, accepted, candidate = refine(lead, first_backing, refs)
        report("Pass 3 重拍、細分網格與時值對齊")
        final_lead, final_backing, grid, calibration = score_pass(second_lead, second_backing, rhythm, duration)
        if not final_lead or not final_backing:
            raise RuntimeError(f"轉譜結果缺少聲部（旋律 {len(final_lead)}、伴奏 {len(final_backing)}）")
        whole, charts = diagnose(final_lead, final_backing, refs)
        summary, phases = (*summary, whole), (*phases, charts)
        passes = ((lead, first_backing), candidate, (second_lead, second_backing), (final_lead, final_backing))
        for (voice, accompaniment), totals, windows in zip(passes, summary, phases):
            totals.update(timing_metrics(voice, accompaniment, grid, rhythm))
            for (a, b), window in zip(bounds(duration), windows):
                window.update(timing_metrics([note for note in voice if a <= note.start < b],
                                             [note for note in accompaniment if a <= note.start < b], grid, rhythm))

        staging = Path(temp)
        for name, cello in (("piano", False), ("cello-piano", True)):
            midi_path, wav = staging / f"{name}.mid", staging / f"{name}.wav"
            write_midi(midi_path, final_lead, final_backing, rhythm.bpm, cello, origin=rhythm.origin)
            render_midi(midi_path, wav, duration - rhythm.origin)
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav),
                            "-c:a", "libmp3lame", "-q:a", "3", str(staging / f"{name}.mp3")],
                           check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        quality = report_text(source, rhythm, grid, calibration, key, refs, device, model, tuned,
                              summary, phases, accepted)
        (staging / "quality-report.md").write_text(quality, encoding="utf-8")
        for filename in ("piano.mid", "piano.mp3", "cello-piano.mid", "cello-piano.mp3", "quality-report.md"):
            (staging / filename).replace(out / filename)
    report(f"完成。主旋律 {len(final_lead)} 音、伴奏 {len(final_backing)} 音、Pass 2 採用 {len(accepted)} 個視窗")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    analyze(args.audio.resolve(), args.output.resolve(), lambda message: print(message, flush=True))
