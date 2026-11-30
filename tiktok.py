import tempfile
from pathlib import Path

import yt_dlp

QUALITY_FORMATS = {
    "360": "b[height<=360]/b",
    "720": "b[height<=720]/b",
    "1080": "b[height<=1080]/b",
    "best": "b",
}

MAX_DURATION_SECONDS = 600
MAX_FILESIZE = 48 * 1024 * 1024


class DownloadError(Exception):
    pass


def _match_filter(info, **kwargs):
    duration = info.get("duration")
    if duration and duration > MAX_DURATION_SECONDS:
        return "TOO_LONG: video is longer than allowed"
    return None


def _make_ydl(outtmpl: str, quality: str, hook) -> yt_dlp.YoutubeDL:
    fmt = QUALITY_FORMATS.get(quality, QUALITY_FORMATS["best"])
    return yt_dlp.YoutubeDL(
        {
            "format": fmt,
            "merge_output_format": "mp4",
            "outtmpl": outtmpl,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "restrictfilenames": True,
            "retries": 3,
            "fragment_retries": 3,
            "socket_timeout": 20,
            "concurrent_fragment_downloads": 4,
            "http_chunk_size": 1024 * 1024,
            "max_filesize": MAX_FILESIZE,
            "match_filter": _match_filter,
            "progress_hooks": [hook] if hook else [],
        }
    )


def download_video(url: str, quality: str = "best", progress=None) -> Path:
    workdir = Path(tempfile.mkdtemp(prefix="tt_"))
    ydl = _make_ydl(str(workdir / "%(id)s.%(ext)s"), quality, progress)

    try:
        info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as exc:
        raise DownloadError(str(exc)) from exc

    if not info:
        raise DownloadError("empty response from tiktok")

    if "entries" in info:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise DownloadError("no video found")
        info = entries[0]

    path = Path(ydl.prepare_filename(info))
    if path.exists():
        return path

    files = [p for p in workdir.iterdir() if p.is_file()]
    if files:
        return files[0]

    duration = info.get("duration")
    if duration and duration > MAX_DURATION_SECONDS:
        raise DownloadError("TOO_LONG: video is longer than allowed")
    raise DownloadError("NO_FILE: nothing was downloaded")
