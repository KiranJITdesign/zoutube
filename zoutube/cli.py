"""Command-line interface for Zoutube (API-key-free YouTube extractor via yt-dlp)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import threading
import webbrowser
from typing import Sequence

from zoutube import __version__
from zoutube.extractor import (
    ExtractorError,
    StreamFormat,
    download_media,
    environment_capabilities,
    extract_video,
    search_videos,
)


def _configure_stdio() -> None:
    """Avoid UnicodeEncodeError on Windows consoles (cp1252) with non-ASCII video titles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _format_size(size_bytes: int | None) -> str:
    if not size_bytes:
        return "-"
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return "-"


def _print_stream_group(title: str, streams: list[StreamFormat], limit: int) -> None:
    print(f"\n[{title}] ({len(streams)} available)")
    if not streams:
        print("  (none)")
        return
    for stream in streams[:limit]:
        tbr = f"{stream.tbr_kbps:.0f}kbps" if stream.tbr_kbps else "-"
        print(
            f"  id={stream.format_id:<6} ext={stream.ext:<5} res={stream.resolution:<11} "
            f"v={stream.vcodec:<14} a={stream.acodec:<12} rate={tbr:<8} size={_format_size(stream.filesize_bytes)}"
        )
        print(f"     url: {stream.url}")


def _add_cookie_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("--cookies", default=None, help="Optional Netscape cookies.txt file path.")
    subparser.add_argument(
        "--cookies-from-browser",
        default=None,
        help="Optional browser name for yt-dlp cookies (e.g. chrome, edge, firefox).",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build top-level CLI parser for Zoutube."""
    parser = argparse.ArgumentParser(
        prog="zoutube",
        description="API-key-free YouTube search, stream extraction, playback, and download via yt-dlp.",
    )
    parser.add_argument("--version", action="version", version=f"zoutube {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    search_p = subparsers.add_parser("search", help="Search YouTube without a Google API key.")
    search_p.add_argument("query", help="Search keywords.")
    search_p.add_argument("--limit", type=int, default=10, help="Number of results (1-25).")
    search_p.add_argument("--json", action="store_true", help="Print JSON output.")

    info_p = subparsers.add_parser("info", help="Extract video metadata and summary stream info.")
    info_p.add_argument("target", help="YouTube URL or 11-character video ID.")
    info_p.add_argument("--json", action="store_true", help="Print JSON output.")
    _add_cookie_args(info_p)

    streams_p = subparsers.add_parser("streams", help="Extract direct video/audio stream URLs.")
    streams_p.add_argument("target", help="YouTube URL or 11-character video ID.")
    streams_p.add_argument(
        "--kind",
        choices=("all", "muxed", "video", "audio"),
        default="all",
        help="Filter extracted stream category.",
    )
    streams_p.add_argument("--limit", type=int, default=8, help="Max streams per category to display.")
    streams_p.add_argument("--json", action="store_true", help="Print JSON output.")
    _add_cookie_args(streams_p)

    dl_p = subparsers.add_parser("download", help="Download video or MP3 audio locally via yt-dlp.")
    dl_p.add_argument("target", help="YouTube URL or 11-character video ID.")
    dl_p.add_argument("--audio", action="store_true", help="Extract audio only (MP3 when ffmpeg is available).")
    dl_p.add_argument("--quality", default="best", help="Target max height (e.g. best, 1080p, 720p, 360p).")
    dl_p.add_argument("--out", default="downloads", help="Destination folder.")
    dl_p.add_argument("--json", action="store_true", help="Print JSON output.")
    _add_cookie_args(dl_p)

    serve_p = subparsers.add_parser("serve", help="Run the Zoutube web app UI (public-safe by default).")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve_p.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000).")
    serve_p.add_argument("--out", default="downloads", help="Download destination folder.")
    serve_p.add_argument(
        "--local-cookies",
        action="store_true",
        help="Disable public-mode restrictions and allow local cookie management (localhost only).",
    )
    serve_p.add_argument("--no-browser", action="store_true", help="Do not open browser automatically.")

    subparsers.add_parser("doctor", help="Show yt-dlp, JS runtime, and ffmpeg readiness.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.command == "doctor":
            caps = environment_capabilities()
            print(json.dumps(caps, indent=2))
            return 0

        if args.command == "search":
            hits = search_videos(args.query, limit=args.limit)
            if args.json:
                print(json.dumps([h.to_dict() for h in hits], indent=2))
                return 0
            if not hits:
                print("No videos found.")
                return 0
            for idx, item in enumerate(hits, start=1):
                print(f"{idx:>2}. {item.title}")
                print(f"    channel: {item.channel} | duration: {item.duration_text} | id: {item.video_id}")
                print(f"    url: {item.url}")
            return 0

        if args.command == "info":
            meta = extract_video(
                args.target,
                cookies_file=args.cookies,
                cookies_from_browser=args.cookies_from_browser,
            )
            if args.json:
                print(json.dumps(meta.to_dict(), indent=2))
                return 0
            print(f"Title    : {meta.title}")
            print(f"Channel  : {meta.channel}")
            print(f"Video ID : {meta.video_id}")
            print(f"Duration : {meta.duration_text}")
            print(f"Views    : {meta.view_count if meta.view_count is not None else '-'}")
            print(f"Uploaded : {meta.upload_date or '-'}")
            print(f"URL      : {meta.webpage_url}")
            print(
                f"Streams  : {len(meta.muxed_streams)} muxed, "
                f"{len(meta.video_streams)} video-only, {len(meta.audio_streams)} audio-only"
            )
            return 0

        if args.command == "streams":
            meta = extract_video(
                args.target,
                cookies_file=args.cookies,
                cookies_from_browser=args.cookies_from_browser,
            )
            if args.json:
                payload = {
                    "video_id": meta.video_id,
                    "title": meta.title,
                    "muxed_streams": [s.to_dict() for s in meta.muxed_streams]
                    if args.kind in ("all", "muxed")
                    else [],
                    "video_streams": [s.to_dict() for s in meta.video_streams]
                    if args.kind in ("all", "video")
                    else [],
                    "audio_streams": [s.to_dict() for s in meta.audio_streams]
                    if args.kind in ("all", "audio")
                    else [],
                }
                print(json.dumps(payload, indent=2))
                return 0
            print(f"{meta.title} ({meta.video_id}) [{meta.duration_text}]")
            if args.kind in ("all", "muxed"):
                _print_stream_group("Muxed Video + Audio", meta.muxed_streams, args.limit)
            if args.kind in ("all", "video"):
                _print_stream_group("Video Only", meta.video_streams, args.limit)
            if args.kind in ("all", "audio"):
                _print_stream_group("Audio Only", meta.audio_streams, args.limit)
            return 0

        if args.command == "download":
            res = download_media(
                args.target,
                output_dir=args.out,
                audio_only=args.audio,
                quality=args.quality,
                cookies_file=args.cookies,
                cookies_from_browser=args.cookies_from_browser,
            )
            if args.json:
                print(json.dumps(res.to_dict(), indent=2))
            else:
                print(f"Saved: {res.file_path} ({_format_size(res.size_bytes)})")
            return 0

        if args.command == "serve":
            from zoutube.web import create_app

            public_mode = not args.local_cookies
            app = create_app(download_dir=Path(args.out), public_mode=public_mode)
            url = f"http://{args.host}:{args.port}"
            mode_label = "Public Safe Mode" if public_mode else "Local Cookies Mode"
            print(f"Zoutube running at {url} ({mode_label}; no Google API key required)")
            if not args.no_browser:
                threading.Timer(1.0, lambda: webbrowser.open(url)).start()
            try:
                import waitress  # type: ignore[import-not-found]

                waitress.serve(app, host=args.host, port=args.port, threads=8)
            except ImportError:
                app.run(host=args.host, port=args.port, debug=False)
            return 0

    except ExtractorError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0
