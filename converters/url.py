import os
import re
import tempfile
import threading
from pathlib import Path

import yt_dlp
from yt_dlp.utils import download_range_func, parse_duration

_AUDIO_FMTS = {"mp3", "wav", "flac", "opus"}


class _SilentLogger:
    def debug(self, msg): pass
    def info(self, msg):  pass
    def warning(self, msg): pass
    def error(self, msg): pass


def _seconds(raw: str | None, label: str) -> float | None:
    if not raw:
        return None
    s = parse_duration(raw)
    if s is None:
        raise RuntimeError(f"Invalid {label}: {raw}")
    return s


def _clock(seconds: float) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s   = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _tag(seconds: float) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s   = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s"


def _watch_progress(path: Path, total: float | None, stop: threading.Event) -> None:
    while not stop.wait(0.5):
        try:
            times = re.findall(r"out_time_us=(\d+)", path.read_text(errors="ignore"))
        except OSError:
            continue
        if times:
            line = _clock(int(times[-1]) / 1e6) + (f" / {_clock(total)}" if total else "")
            print(f"\r  Downloading... {line}   ", end="", flush=True)


def convert(input_url: str, fmt: str, opts: dict, out_dir: Path, stem: str) -> Path:
    start = _seconds(opts.get("trim_start"), "start time")
    end   = _seconds(opts.get("trim_end"), "end time")
    if end is not None and end <= (start or 0):
        raise RuntimeError("End time must be after start time.")
    section = start is not None or end is not None

    name = "%(title)s"
    if section:
        name += f" ({_tag(start or 0)}-{_tag(end) if end is not None else 'end'})"
    template = str(out_dir / f"{name}.%(ext)s")
    last_pct  = [-1]

    def _progress(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate", 0)
            done  = d.get("downloaded_bytes", 0)
            if total > 0:
                pct = min(10 + round(done / total * 80), 90)
                if pct != last_pct[0]:
                    print(f"\r  Downloading... {pct:3d}%", end="", flush=True)
                    last_pct[0] = pct

    def _pp_hook(d):
        if d["status"] == "started":
            name = d.get("postprocessor", "")
            if "Merge" in name:
                print("\r  Merging streams..." + " " * 30, end="", flush=True)
            else:
                print("\r  Converting..." + " " * 30, end="", flush=True)

    common = {
        "outtmpl":            template,
        "noplaylist":         True,
        "quiet":              True,
        "no_warnings":        True,
        "logger":             _SilentLogger(),
        "progress_hooks":     [_progress],
        "postprocessor_hooks": [_pp_hook],
    }

    if fmt in _AUDIO_FMTS:
        ydl_opts = {**common,
            "format":         "bestaudio/best",
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": fmt}],
        }
    else:
        h      = opts.get("max_height")
        fmt_sel = f"bestvideo[height<={h}]+bestaudio/best[height<={h}]" if h else "bestvideo+bestaudio/best"
        ydl_opts = {**common,
            "format":               fmt_sel,
            "merge_output_format":  fmt,
            "postprocessor_args":   {"merger": ["-c:v", "copy", "-c:a", "aac"]},
        }

    watcher = None
    if section:
        fd, progress_name = tempfile.mkstemp(prefix="vexc-progress-", suffix=".txt")
        os.close(fd)
        progress_file = Path(progress_name)
        ydl_opts["download_ranges"] = download_range_func(None, [(start or 0, end if end is not None else float("inf"))])
        ydl_opts["external_downloader_args"] = {"ffmpeg_o": ["-progress", str(progress_file)]}
        stop    = threading.Event()
        watcher = threading.Thread(
            target=_watch_progress,
            args=(progress_file, end - (start or 0) if end is not None else None, stop),
            daemon=True,
        )
        watcher.start()

    print("  Downloading...", end="", flush=True)
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([input_url])
    except yt_dlp.utils.DownloadError as e:
        print()
        raise RuntimeError(str(e))
    finally:
        if watcher:
            stop.set()
            watcher.join()
            progress_file.unlink(missing_ok=True)

    print("\r  Done!" + " " * 30)

    candidates = sorted(
        [f for f in out_dir.iterdir()
         if f.is_file() and f.suffix.lower().lstrip(".") == fmt],
        key=lambda f: f.stat().st_mtime, reverse=True,
    )
    if not candidates:
        raise RuntimeError("Downloaded file not found.")
    return candidates[0]
