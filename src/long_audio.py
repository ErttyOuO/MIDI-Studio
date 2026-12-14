"""Stage and cut clips from a local, potentially long audio source."""
import json
import math
import re
import subprocess


LONG_UPLOAD_LIMIT = 1024 * 1024 * 1024
FORMATS = ["-protocol_whitelist", "file,pipe", "-format_whitelist",
           "wav,mp3,flac,ogg,aac,mov,matroska,webm,aiff,asf"]
INVALID_CHARS = str.maketrans('<>:"/\\|?*', '＜＞：＂／＼｜？＊')


def source_duration(source):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", *FORMATS, "-select_streams", "a:0",
             "-show_entries", "stream=duration:format=duration", "-of", "json", str(source)],
            capture_output=True, check=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(result.stdout)
        stream, *_ = data["streams"]
        value = stream.get("duration")
        duration = float(data["format"]["duration"] if value in (None, "N/A") else value)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError
        return duration
    except FileNotFoundError as error:
        raise ValueError("找不到 ffprobe。請確認 FFmpeg 的 bin 資料夾已加入 PATH。") from error
    except (ValueError, KeyError, subprocess.SubprocessError) as error:
        raise ValueError("無法讀取長音檔的音軌或長度。請確認檔案可播放。") from error


def write_audio(source, target, start=None, end=None):
    # Decode on the original time axis with accurate input seeking. Preserve stereo for Demucs.
    cut = start is not None
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", *FORMATS,
             *(["-ss", f"{start:.6f}"] if cut else []), "-i", str(source), "-map", "0:a:0",
             *(["-t", f"{end - start:.6f}", "-ar", "44100", "-ac", "2", "-c:a", "pcm_f32le", "-f", "wav"]
               if cut else ["-c:a", "libmp3lame", "-q:a", "4", "-f", "mp3"]), str(target)],
            capture_output=True, check=True, timeout=180 if cut else 600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if target.stat().st_size <= 120:
            raise ValueError
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError("無法截取長音檔的選取段落。" if cut else "無法建立長音檔的試聽音訊。") from error


def clip_name(title, credit=""):
    def clean(value, byte_limit):
        if not isinstance(value, str):
            raise ValueError("請輸入有效的歌名與作者名稱。")
        value = re.sub(r"[\x00-\x1f\x7f]", " ", value).translate(INVALID_CHARS).strip(" .")
        return value.encode("utf-8", errors="replace")[:byte_limit].decode("utf-8", errors="ignore").rstrip(" .")

    title = clean(title, 156 if credit else 240)
    credit = clean(credit, 80)
    if not title:
        raise ValueError("請輸入歌名。")
    name = f"{title} - {credit}" if credit else title
    if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$)",
                    name.partition(".")[0].rstrip()):
        name = "_" + name
    return name
