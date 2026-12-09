"""Unit tests for zoutube.extractor."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yt_dlp

from zoutube import extractor


def test_normalize_video_target_accepts_id_and_youtube_urls() -> None:
    assert extractor.normalize_video_target("aqz-KE-bpKQ") == "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    assert extractor.normalize_video_target("https://youtu.be/aqz-KE-bpKQ") == "https://youtu.be/aqz-KE-bpKQ"
    assert (
        extractor.normalize_video_target("https://www.youtube.com/watch?v=aqz-KE-bpKQ")
        == "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    )


@pytest.mark.parametrize("bad_target", ["", "   ", "https://example.com/video", "file:///etc/passwd", "not-an-id"])
def test_normalize_video_target_rejects_invalid_or_non_youtube_urls(bad_target: str) -> None:
    with pytest.raises(extractor.ExtractorError):
        extractor.normalize_video_target(bad_target)


def test_format_duration() -> None:
    assert extractor.format_duration(None) == "--:--"
    assert extractor.format_duration(0) == "0:00"
    assert extractor.format_duration(65) == "1:05"
    assert extractor.format_duration(3661) == "1:01:01"


def test_classify_format_distinguishes_none_vcodec_from_muxed() -> None:
    assert (
        extractor._classify_format({"url": "https://cdn/1", "ext": "m4a", "vcodec": None, "acodec": "iamf"})
        == "audio_only"
    )
    assert (
        extractor._classify_format({"url": "https://cdn/2", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a"})
        == "muxed"
    )
    assert (
        extractor._classify_format({"url": "https://cdn/3", "ext": "webm", "vcodec": "vp9", "acodec": "none"})
        == "video_only"
    )
    assert (
        extractor._classify_format({"url": "https://cdn/4", "ext": "mhtml", "vcodec": "none", "acodec": "none"})
        is None
    )


def test_strip_ansi_and_validate_cookie_browser() -> None:
    assert extractor.strip_ansi("\x1b[0;31mERROR:\x1b[0m [youtube] failed") == "ERROR: [youtube] failed"
    assert extractor.validate_cookie_browser(" Firefox ") == "firefox"
    assert extractor.validate_cookie_browser("") is None
    with pytest.raises(extractor.ExtractorError):
        extractor.validate_cookie_browser("unknown-browser")


def test_build_ydl_opts_supports_optional_cookies(monkeypatch: pytest.MonkeyPatch) -> None:
    opts = extractor._build_ydl_opts(cookies_file="cookies.txt", cookies_from_browser="chrome")
    assert opts["color"] == "no_color"
    assert opts["cookiefile"] == "cookies.txt"
    assert opts["cookiesfrombrowser"] == ("chrome",)

    monkeypatch.setenv("ZOUTUBE_COOKIES", "env_cookies.txt")
    env_opts = extractor._build_ydl_opts()
    assert env_opts["cookiefile"] == "env_cookies.txt"

    blocked_opts = extractor._build_ydl_opts(cookies_file="a.txt", cookies_from_browser="firefox", allow_cookies=False)
    assert "cookiefile" not in blocked_opts
    assert "cookiesfrombrowser" not in blocked_opts


def test_build_format_selector() -> None:
    assert extractor.build_format_selector("best", audio_only=True, has_ffmpeg=False) == "bestaudio/best"
    assert (
        extractor.build_format_selector("720p", audio_only=False, has_ffmpeg=True)
        == "bestvideo[height<=720]+bestaudio/best[height<=720]/best"
    )
    assert extractor.build_format_selector("720p", audio_only=False, has_ffmpeg=False) == "best[height<=720]/best"


def test_search_videos_parses_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> "FakeYDL":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            assert url == "ytsearch2:python"
            assert download is False
            return {
                "entries": [
                    {
                        "id": "abc12345678",
                        "title": "Python Demo",
                        "channel": "Demo Channel",
                        "duration": 125,
                        "view_count": 4200,
                        "thumbnail": "https://i.ytimg.com/vi/abc12345678/hqdefault.jpg",
                    }
                ]
            }

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    hits = extractor.search_videos("python", limit=2)
    assert len(hits) == 1
    assert hits[0].video_id == "abc12345678"
    assert hits[0].duration_text == "2:05"
    assert hits[0].url == "https://www.youtube.com/watch?v=abc12345678"


def test_extract_video_categorizes_and_sorts_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            pass

        def __enter__(self) -> "FakeYDL":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            return {
                "id": "aqz-KE-bpKQ",
                "title": "Big Buck Bunny",
                "webpage_url": url,
                "channel": "Blender",
                "duration": 635,
                "formats": [
                    {"format_id": "18", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "tbr": 500, "url": "https://cdn/18"},
                    {"format_id": "137", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 1080, "tbr": 3500, "url": "https://cdn/137"},
                    {"format_id": "136", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 720, "tbr": 1500, "url": "https://cdn/136"},
                    {"format_id": "251", "ext": "webm", "vcodec": "none", "acodec": "opus", "tbr": 140, "url": "https://cdn/251"},
                    {"format_id": "sb0", "ext": "mhtml", "vcodec": "none", "acodec": "none", "url": "https://cdn/sb0"},
                ],
            }

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    meta = extractor.extract_video("aqz-KE-bpKQ")
    assert meta.title == "Big Buck Bunny"
    assert [s.format_id for s in meta.muxed_streams] == ["18"]
    assert [s.format_id for s in meta.video_streams] == ["137", "136"]
    assert [s.format_id for s in meta.audio_streams] == ["251"]
    assert meta.find_stream("137") is not None
    assert meta.find_stream("missing") is None


def test_download_media_returns_saved_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target_file = tmp_path / "Sample [aqz-KE-bpKQ].mp4"
    target_file.write_bytes(b"mp4bytes")

    class FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> "FakeYDL":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            assert download is True
            return {
                "id": "aqz-KE-bpKQ",
                "title": "Sample",
                "requested_downloads": [{"filepath": str(target_file)}],
            }

        def prepare_filename(self, info: dict[str, Any]) -> str:
            return str(target_file)

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    result = extractor.download_media("aqz-KE-bpKQ", output_dir=tmp_path)
    assert result.file_name == target_file.name
    assert result.size_bytes == 8

    with pytest.raises(extractor.ExtractorError, match="exceeds"):
        extractor.download_media("aqz-KE-bpKQ", output_dir=tmp_path, max_filesize_bytes=4)
    assert not target_file.exists()
