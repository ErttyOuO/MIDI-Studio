"""Review repeated piano chords against the local recording. No network or model."""
from bisect import bisect_left, bisect_right
from functools import lru_cache
from pathlib import Path
import tempfile
import wave

import numpy as np

RATE = 16000


def analyse(folder, tracks, ranges, duration):
    if (not isinstance(ranges, list) or not 1 <= len(ranges) <= 12 or
            any(not isinstance(r, list) or len(r) != 2 or
                any(type(t) not in (int, float) for t in r) or
                not 0 <= r[0] < r[1] <= duration + .00051 for r in ranges) or
            sum(b-a for a,b in ranges) > 90):
        raise ValueError("請選取最多 12 段，合計不超過 90 秒。")
    if len(tracks) != 1 or tracks[0]["program"] != 0:
        raise ValueError("請選擇完整的純鋼琴轉譜。")
    source = folder / "prepared.f32"
    if not source.is_file() or source.stat().st_size < int(duration * RATE - 1) * 4:
        raise ValueError("缺少原音分析快取，請重新轉譜後再試。")
    x = np.memmap(source, dtype="<f4", mode="r")
    notes = tracks[0]["notes"]
    ordered = sorted((n[0], n[2]) for n in notes)
    starts = [a for a,p in ordered]
    def chord(t):
        return {p for _,p in ordered[bisect_left(starts,t-.023):bisect_right(starts,t+.023)]}

    @lru_cache(maxsize=1024)
    def spectrum(t):
        y = x[round(t*RATE):round(t*RATE)+2528]
        return abs(np.fft.rfft(y*np.hanning(len(y)), RATE))[:4200]

    def level(s, key):
        h = 440 * 2 ** ((key-69)/12)
        w = max(5, .018*h)
        return np.linalg.norm(s[round(h-w):round(h+w)+1])

    def shape(t):
        # Pool adjacent bins to tolerate small tuning and onset differences.
        s = spectrum(t).reshape(-1, 10).max(1)
        return s / max(np.linalg.norm(s), 1e-8)

    refs = {}
    for t,p in ordered:
        refs.setdefault(p, []).append(t)
    results = []
    for i,(a,b,p,v) in enumerate(notes):
        if p < 60 or not any(lo <= a < hi for lo,hi in ranges):
            continue
        group = chord(a) - {p}
        if not group:
            continue
        spec = spectrum(a)
        q = p-12 if p-12 in group else max(group, key=lambda k: level(spec,k))
        strength = level(spec,q)
        if strength < 1 or level(spec,p) > .33 * strength:
            continue
        ratio = level(spec,p)/strength
        best = None
        current = shape(a)
        for t in sorted(refs[q], key=lambda t: abs(a-t))[:256]:
            if abs(t-a)<.5:
                continue
            peer = chord(t)
            if p in peer or (p-q != 12 and len(peer & group)<2):
                continue
            similarity = float(current @ shape(t))
            if similarity < .86 or (best and similarity <= best[0]):
                continue
            ref = spectrum(t)
            if abs(20*np.log10((ratio+.001)/(level(ref,p)/max(level(ref,q),1e-6)+.001))) <= 4:
                best = similarity,t
        if best:
            results.append(dict(index=i, start=a, pitch=p, ms=round((b-a)*1000), reference=best[1],
                                anchor=q, db=round(20*np.log10(max(ratio,1e-6)),1)))
        if len(results)>=24:
            break
    return results


def selected_tracks(tracks, candidates, indices):
    if (not isinstance(indices,list) or not indices or len(indices)>24 or
            any(type(i) is not int for i in indices) or len(set(indices))!=len(indices)
            or not set(indices) <= {c["index"] for c in candidates}):
        raise ValueError("請重新分析並勾選要移除的音符。")
    return [{**tracks[0], "notes":[n for i,n in enumerate(tracks[0]["notes"]) if i not in indices]}]


def preview(folder, tracks, bpm, duration, onset, mode):
    from piano_solo import write_piano
    from transcription import render_midi
    import io
    lo,hi = max(0,onset-.8), min(duration,onset+1.9)
    if mode == "original":
        samples = np.memmap(folder/"prepared.f32", dtype="<f4", mode="r")[round(lo*RATE):round(hi*RATE)]
        data = (samples.clip(-1,1)*32767).astype("<i2").tobytes()
        rate,channels = RATE,1
    else:
        # Include a preroll to capture held keys and sustain before the audition.
        base = max(0,lo-2)
        def clip(events):
            return [[max(a-base,0),min(b,hi)-base,*rest] for a,b,*rest in events if a<hi and b>base]
        track = tracks[0]
        with tempfile.TemporaryDirectory() as temp:
            mid,wav = Path(temp)/"part.mid", Path(temp)/"part.wav"
            write_piano([{**track,"notes":clip(track["notes"]), "pedals":clip(track.get("pedals",[]))}], mid,bpm,hands=True)
            render_midi(mid,wav,hi-base)
            with wave.open(str(wav)) as src:
                rate,channels = src.getframerate(),src.getnchannels()
                src.setpos(round((lo-base)*rate))
                data = src.readframes(round((hi-lo)*rate))
    buf = io.BytesIO()
    with wave.open(buf,"wb") as dest:
        dest.setparams((channels,2,rate,0,"NONE",""))
        dest.writeframes(data)
    return buf.getvalue()
