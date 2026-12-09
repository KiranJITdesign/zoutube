"""YouTube metadata, search, stream extraction, and download powered by yt-dlp (no API keys)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import re
import shutil
from typing import Any
from urllib.parse import urlparse

import yt_dlp

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
SUPPORTED_COOKIE_BROWSERS = ("firefox", "chrome", "edge", "brave", "chromium", "opera", "vivaldi", "whale", "safari")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}


class ExtractorError(RuntimeError):
    """Raised when input validation or yt-dlp extraction fails."""


@dataclass(frozen=True)
class StreamFormat:
    """Single extracted media format and its direct stream URL."""

    format_id: str
    ext: str
    kind: str  # "muxed", "video_only", "audio_only"
    resolution: str
    height: int | None
    fps: float | None
    vcodec: str
    acodec: str
    tbr_kbps: float | None
    filesize_bytes: int | None
    url: str
    http_headers: dict[str, str] = field(default_factory=dict)

    def to_dict(self, include_headers: bool = False) -> dict[str, Any]:
        """Serialize stream format for CLI/JSON/API responses."""
        data = asdict(self)
        if not include_headers:
            data.pop("http_headers", None)
        return data


@dataclass(frozen=True)
class SearchResult:
    """Single YouTube search hit returned without a Google Data API key."""

    video_id: str
    title: str
    url: str
    channel: str
    duration: int | None
    duration_text: str
    view_count: int | None
    thumbnail: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize search result to a JSON-friendly dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class VideoMetadata:
    """Full video metadata and categorized direct stream URLs."""

    video_id: str
    title: str
    webpage_url: str
    channel: str
    channel_url: str
    duration: int | None
    duration_text: str
    view_count: int | None
    upload_date: str
    description: str
    thumbnail: str
    muxed_streams: list[StreamFormat]
    video_streams: list[StreamFormat]
    audio_streams: list[StreamFormat]

    def all_streams(self) -> list[StreamFormat]:
        """Return all extracted streams across categories."""
        return [*self.muxed_streams, *self.video_streams, *self.audio_streams]

    def find_stream(self, format_id: str) -> StreamFormat | None:
        """Look up an extracted stream by exact format_id."""
        for stream in self.all_streams():
            if stream.format_id == format_id:
                return stream
        return None

    def to_dict(self, include_headers: bool = False) -> dict[str, Any]:
        """Serialize metadata and categorized streams to a JSON-friendly dictionary."""
        return {
            "video_id": self.video_id,
            "title": self.title,
            "webpage_url": self.webpage_url,
            "channel": self.channel,
            "channel_url": self.channel_url,
            "duration": self.duration,
            "duration_text": self.duration_text,
            "view_count": self.view_count,
            "upload_date": self.upload_date,
            "description": self.description,
            "thumbnail": self.thumbnail,
            "muxed_streams": [s.to_dict(include_headers=include_headers) for s in self.muxed_streams],
            "video_streams": [s.to_dict(include_headers=include_headers) for s in self.video_streams],
            "audio_streams": [s.to_dict(include_headers=include_headers) for s in self.audio_streams],
        }


@dataclass(frozen=True)
class DownloadResult:
    """Outcome of a yt-dlp media download."""

    video_id: str
    title: str
    file_path: str
    file_name: str
    size_bytes: int | None
    audio_only: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize download result."""
        return asdict(self)


def strip_ansi(text: str) -> str:
    """Remove ANSI color/control escape sequences from yt-dlp messages."""
    return _ANSI_RE.sub("", text or "")


def validate_cookie_browser(browser: str | None) -> str | None:
    """Validate optional yt-dlp browser name for cookie loading."""
    cleaned = (browser or "").strip().lower()
    if not cleaned:
        return None
    if cleaned not in SUPPORTED_COOKIE_BROWSERS:
        supported = ", ".join(SUPPORTED_COOKIE_BROWSERS)
        raise ExtractorError(f"Unsupported browser '{browser}'. Supported: {supported}.")
    return cleaned


def format_duration(seconds: int | float | None) -> str:
    """Format duration in seconds as MM:SS or HH:MM:SS."""
    if seconds is None:
        return "--:--"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def normalize_video_target(target: str) -> str:
    """Validate and normalize a YouTube URL or 11-character video ID."""
    cleaned = (target or "").strip()
    if not cleaned:
        raise ExtractorError("Video URL or video ID cannot be empty.")

    if _VIDEO_ID_RE.match(cleaned):
        return f"https://www.youtube.com/watch?v={cleaned}"

    parsed = urlparse(cleaned)
    if parsed.scheme in {"http", "https"} and (parsed.hostname or "").lower() in _YOUTUBE_HOSTS:
        return cleaned

    raise ExtractorError(
        "Unsupported target. Provide an 11-character YouTube video ID or a youtube.com / youtu.be URL."
    )


def detect_js_runtimes() -> dict[str, dict[str, Any]]:
    """Detect available JavaScript runtimes for yt-dlp YouTube challenge solving."""
    for runtime in ("deno", "node", "bun", "qjs"):
        if shutil.which(runtime):
            return {runtime: {}}
    return {}


def detect_ffmpeg_location() -> str | None:
    """Locate ffmpeg on PATH or via bundled imageio-ffmpeg."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def environment_capabilities() -> dict[str, Any]:
    """Return runtime capability details for health checks and diagnostics."""
    return {
        "yt_dlp_version": yt_dlp.version.__version__,
        "js_runtimes": list(detect_js_runtimes().keys()),
        "ffmpeg_available": detect_ffmpeg_location() is not None,
        "api_key_required": False,
    }


def _build_ydl_opts(
    extra: dict[str, Any] | None = None,
    cookies_file: str | None = None,
    cookies_from_browser: str | None = None,
    allow_cookies: bool = True,
) -> dict[str, Any]:
    """Construct shared YoutubeDL options across all extractor operations."""
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "color": "no_color",
    }
    js_runtimes = detect_js_runtimes()
    if js_runtimes:
        opts["js_runtimes"] = js_runtimes
    ffmpeg_path = detect_ffmpeg_location()
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path

    if allow_cookies:
        resolved_cookie_file = cookies_file or os.environ.get("ZOUTUBE_COOKIES")
        if resolved_cookie_file:
            opts["cookiefile"] = resolved_cookie_file

        resolved_browser = validate_cookie_browser(
            cookies_from_browser
            if cookies_from_browser is not None
            else os.environ.get("ZOUTUBE_COOKIES_FROM_BROWSER")
        )
        if resolved_browser:
            opts["cookiesfrombrowser"] = (resolved_browser,)

    if extra:
        opts.update(extra)
    return opts


def _has_codec(codec_value: Any) -> bool:
    """Return True when a yt-dlp codec field represents an active audio or video track."""
    return bool(codec_value) and str(codec_value).lower() != "none"


def _classify_format(fmt: dict[str, Any]) -> str | None:
    """Classify a yt-dlp format entry into muxed, video_only, audio_only, or None to skip."""
    url = fmt.get("url")
    ext = (fmt.get("ext") or "").lower()
    protocol = (fmt.get("protocol") or "").lower()
    if not url or ext == "mhtml" or protocol == "mhtml":
        return None

    has_video = _has_codec(fmt.get("vcodec"))
    has_audio = _has_codec(fmt.get("acodec"))

    if has_video and has_audio:
        return "muxed"
    if has_video:
        return "video_only"
    if has_audio:
        return "audio_only"
    return None


def _pick_thumbnail(info: dict[str, Any]) -> str:
    """Choose the best thumbnail URL from a yt-dlp info dictionary."""
    if info.get("thumbnail"):
        return str(info["thumbnail"])
    thumbnails = info.get("thumbnails") or []
    for thumb in reversed(thumbnails):
        if thumb.get("url"):
            return str(thumb["url"])
    return ""


def _parse_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _parse_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _to_stream_format(fmt: dict[str, Any], kind: str) -> StreamFormat:
    height = _parse_int(fmt.get("height"))
    width = _parse_int(fmt.get("width"))
    resolution = str(fmt.get("resolution") or "")
    if not resolution and width and height:
        resolution = f"{width}x{height}"
    elif not resolution:
        resolution = "audio only" if kind == "audio_only" else "unknown"

    size = _parse_int(fmt.get("filesize")) or _parse_int(fmt.get("filesize_approx"))
    headers = {str(k): str(v) for k, v in (fmt.get("http_headers") or {}).items()}
    return StreamFormat(
        format_id=str(fmt.get("format_id") or ""),
        ext=str(fmt.get("ext") or ""),
        kind=kind,
        resolution=resolution,
        height=height,
        fps=_parse_float(fmt.get("fps")),
        vcodec=str(fmt.get("vcodec") or "none"),
        acodec=str(fmt.get("acodec") or "none"),
        tbr_kbps=_parse_float(fmt.get("tbr")),
        filesize_bytes=size,
        url=str(fmt.get("url") or ""),
        http_headers=headers,
    )


def search_videos(query: str, limit: int = 10) -> list[SearchResult]:
    """Search YouTube directly via yt-dlp ytsearch without any API key."""
    cleaned = (query or "").strip()
    if not cleaned:
        raise ExtractorError("Search query cannot be empty.")
    bounded_limit = max(1, min(int(limit), 25))

    opts = _build_ydl_opts({"extract_flat": "in_playlist"}, allow_cookies=False)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            raw = ydl.extract_info(f"ytsearch{bounded_limit}:{cleaned}", download=False)
    except yt_dlp.utils.DownloadError as exc:
        raise ExtractorError(f"YouTube search failed: {strip_ansi(str(exc))}") from exc

    results: list[SearchResult] = []
    for entry in (raw or {}).get("entries") or []:
        if not entry:
            continue
        vid = str(entry.get("id") or "")
        duration = _parse_int(entry.get("duration"))
        webpage = str(entry.get("url") or "")
        if vid and not webpage.startswith("http"):
            webpage = f"https://www.youtube.com/watch?v={vid}"
        results.append(
            SearchResult(
                video_id=vid,
                title=str(entry.get("title") or "Untitled"),
                url=webpage,
                channel=str(entry.get("channel") or entry.get("uploader") or "Unknown channel"),
                duration=duration,
                duration_text=format_duration(duration),
                view_count=_parse_int(entry.get("view_count")),
                thumbnail=_pick_thumbnail(entry),
            )
        )
    return results


def extract_video(
    target: str,
    cookies_file: str | None = None,
    cookies_from_browser: str | None = None,
    allow_cookies: bool = True,
) -> VideoMetadata:
    """Extract video metadata and direct video/audio stream URLs."""
    normalized_url = normalize_video_target(target)
    opts = _build_ydl_opts(
        cookies_file=cookies_file,
        cookies_from_browser=cookies_from_browser,
        allow_cookies=allow_cookies,
    )
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(normalized_url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        raise ExtractorError(f"Video extraction failed: {strip_ansi(str(exc))}") from exc

    if not info:
        raise ExtractorError("No metadata returned by yt-dlp.")

    muxed: list[StreamFormat] = []
    video_only: list[StreamFormat] = []
    audio_only: list[StreamFormat] = []

    for raw_fmt in info.get("formats") or []:
        kind = _classify_format(raw_fmt)
        if kind is None:
            continue
        stream = _to_stream_format(raw_fmt, kind)
        if kind == "muxed":
            muxed.append(stream)
        elif kind == "video_only":
            video_only.append(stream)
        else:
            audio_only.append(stream)

    muxed.sort(key=lambda s: (s.height or 0, s.tbr_kbps or 0.0), reverse=True)
    video_only.sort(key=lambda s: (s.height or 0, s.fps or 0.0, s.tbr_kbps or 0.0), reverse=True)
    audio_only.sort(key=lambda s: (s.tbr_kbps or 0.0), reverse=True)

    duration = _parse_int(info.get("duration"))
    return VideoMetadata(
        video_id=str(info.get("id") or ""),
        title=str(info.get("title") or "Untitled"),
        webpage_url=str(info.get("webpage_url") or normalized_url),
        channel=str(info.get("channel") or info.get("uploader") or "Unknown channel"),
        channel_url=str(info.get("channel_url") or info.get("uploader_url") or ""),
        duration=duration,
        duration_text=format_duration(duration),
        view_count=_parse_int(info.get("view_count")),
        upload_date=str(info.get("upload_date") or ""),
        description=str(info.get("description") or ""),
        thumbnail=_pick_thumbnail(info),
        muxed_streams=muxed,
        video_streams=video_only,
        audio_streams=audio_only,
    )


def build_format_selector(quality: str, audio_only: bool, has_ffmpeg: bool) -> str:
    """Build a yt-dlp format selector string honoring quality and ffmpeg availability."""
    if audio_only:
        return "bestaudio/best"

    normalized = (quality or "best").strip().lower().rstrip("p")
    if normalized != "best" and normalized.isdigit():
        height = int(normalized)
        if has_ffmpeg:
            return f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best"
        return f"best[height<={height}]/best"

    if has_ffmpeg:
        return "bestvideo+bestaudio/best"
    return "best"


def download_media(
    target: str,
    output_dir: str | Path = "downloads",
    audio_only: bool = False,
    quality: str = "best",
    cookies_file: str | None = None,
    cookies_from_browser: str | None = None,
    allow_cookies: bool = True,
    max_filesize_bytes: int | None = None,
) -> DownloadResult:
    """Download video or extract audio locally via yt-dlp without an API key."""
    normalized_url = normalize_video_target(target)
    dest_dir = Path(output_dir).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    has_ffmpeg = detect_ffmpeg_location() is not None
    extra_opts: dict[str, Any] = {
        "outtmpl": str(dest_dir / "%(title).120s [%(id)s].%(ext)s"),
        "format": build_format_selector(quality=quality, audio_only=audio_only, has_ffmpeg=has_ffmpeg),
        "restrictfilenames": True,
    }
    if max_filesize_bytes is not None and max_filesize_bytes > 0:
        extra_opts["max_filesize"] = int(max_filesize_bytes)

    if audio_only and has_ffmpeg:
        extra_opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    elif has_ffmpeg:
        extra_opts["merge_output_format"] = "mp4"

    opts = _build_ydl_opts(
        extra_opts,
        cookies_file=cookies_file,
        cookies_from_browser=cookies_from_browser,
        allow_cookies=allow_cookies,
    )
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(normalized_url, download=True)
            resolved_path = _resolve_downloaded_file(ydl, info, audio_only=audio_only, has_ffmpeg=has_ffmpeg)
    except yt_dlp.utils.DownloadError as exc:
        raise ExtractorError(f"Download failed: {strip_ansi(str(exc))}") from exc

    size_bytes = resolved_path.stat().st_size if resolved_path.exists() else None
    if max_filesize_bytes is not None and size_bytes is not None and size_bytes > max_filesize_bytes:
        resolved_path.unlink(missing_ok=True)
        raise ExtractorError(f"Downloaded file exceeds {max_filesize_bytes // (1024 * 1024)} MB limit.")
    return DownloadResult(
        video_id=str((info or {}).get("id") or ""),
        title=str((info or {}).get("title") or resolved_path.stem),
        file_path=str(resolved_path),
        file_name=resolved_path.name,
        size_bytes=size_bytes,
        audio_only=audio_only,
    )


def _resolve_downloaded_file(
    ydl: yt_dlp.YoutubeDL,
    info: dict[str, Any] | None,
    audio_only: bool,
    has_ffmpeg: bool,
) -> Path:
    """Determine the final output path produced by yt-dlp after optional postprocessing."""
    if not info:
        raise ExtractorError("Download completed without video metadata.")

    requested = info.get("requested_downloads") or []
    for item in requested:
        filepath = item.get("filepath")
        if filepath and Path(filepath).exists():
            return Path(filepath)

    candidate = Path(ydl.prepare_filename(info))
    if audio_only and has_ffmpeg:
        mp3_path = candidate.with_suffix(".mp3")
        if mp3_path.exists():
            return mp3_path
    if not audio_only and has_ffmpeg:
        mp4_path = candidate.with_suffix(".mp4")
        if mp4_path.exists():
            return mp4_path
    return candidate
