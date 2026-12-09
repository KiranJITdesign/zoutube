"""Unit tests for zoutube.web Flask endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from zoutube import web
from zoutube.extractor import DownloadResult, SearchResult, StreamFormat, VideoMetadata


def _sample_meta() -> VideoMetadata:
    return VideoMetadata(
        video_id="aqz-KE-bpKQ",
        title="Big Buck Bunny",
        webpage_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        channel="Blender",
        channel_url="",
        duration=635,
        duration_text="10:35",
        view_count=500,
        upload_date="20141110",
        description="Open movie",
        thumbnail="",
        muxed_streams=[
            StreamFormat(
                format_id="18",
                ext="mp4",
                kind="muxed",
                resolution="640x360",
                height=360,
                fps=30.0,
                vcodec="avc1",
                acodec="mp4a",
                tbr_kbps=500.0,
                filesize_bytes=1024,
                url="https://rr1.googlevideo.com/videoplayback?id=18",
                http_headers={"User-Agent": "TestAgent"},
            )
        ],
        video_streams=[],
        audio_streams=[],
    )


def test_web_health_and_index(tmp_path: Path) -> None:
    app = web.create_app(download_dir=tmp_path)
    client = app.test_client()

    home = client.get("/")
    assert home.status_code == 200
    assert b"Zoutube" in home.data

    health = client.get("/api/health")
    assert health.status_code == 200
    data = health.get_json()
    assert data["api_key_required"] is False


def test_web_search_and_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        web,
        "search_videos",
        lambda q, limit=12: [
            SearchResult(
                video_id="aqz-KE-bpKQ",
                title="Big Buck Bunny",
                url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
                channel="Blender",
                duration=635,
                duration_text="10:35",
                view_count=500,
                thumbnail="",
            )
        ],
    )
    monkeypatch.setattr(web, "extract_video", lambda target: _sample_meta())

    app = web.create_app(download_dir=tmp_path)
    client = app.test_client()

    res = client.get("/api/search?q=bunny&limit=5")
    assert res.status_code == 200
    assert res.get_json()["results"][0]["video_id"] == "aqz-KE-bpKQ"

    vid = client.get("/api/video?target=aqz-KE-bpKQ")
    assert vid.status_code == 200
    assert vid.get_json()["muxed_streams"][0]["format_id"] == "18"


def test_web_proxy_validates_target_and_streams_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "extract_video", lambda target: _sample_meta())

    class FakeUpstream:
        status_code = 206
        headers = {
            "Content-Type": "video/mp4",
            "Content-Range": "bytes 0-5/100",
            "Content-Length": "6",
        }

        def iter_content(self, chunk_size: int = 65536):
            yield b"abcdef"

        def close(self) -> None:
            return None

    def fake_get(url: str, headers: dict[str, str], stream: bool, timeout: int) -> FakeUpstream:
        assert url == "https://rr1.googlevideo.com/videoplayback?id=18"
        assert headers.get("Range") == "bytes=0-5"
        assert stream is True
        return FakeUpstream()

    monkeypatch.setattr(web.requests, "get", fake_get)

    app = web.create_app(download_dir=tmp_path)
    client = app.test_client()

    bad_target = client.get("/api/proxy?target=https://evil.example/x&format_id=18")
    assert bad_target.status_code == 400

    unknown_fmt = client.get("/api/proxy?target=aqz-KE-bpKQ&format_id=999")
    assert unknown_fmt.status_code == 404

    ok = client.get("/api/proxy?target=aqz-KE-bpKQ&format_id=18", headers={"Range": "bytes=0-5"})
    assert ok.status_code == 206
    assert ok.data == b"abcdef"
    assert ok.headers["Content-Range"] == "bytes 0-5/100"


def test_web_download_and_file_serving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = tmp_path / "demo.mp4"
    saved.write_bytes(b"video-content")

    monkeypatch.setattr(
        web,
        "download_media",
        lambda target, output_dir, audio_only, quality: DownloadResult(
            video_id="aqz-KE-bpKQ",
            title="Demo",
            file_path=str(saved),
            file_name="demo.mp4",
            size_bytes=len(b"video-content"),
            audio_only=audio_only,
        ),
    )

    app = web.create_app(download_dir=tmp_path)
    client = app.test_client()

    dl = client.post("/api/download", json={"target": "aqz-KE-bpKQ", "quality": "720p"})
    assert dl.status_code == 200
    assert dl.get_json()["download_url"] == "/api/files/demo.mp4"

    fetched = client.get("/api/files/demo.mp4")
    assert fetched.status_code == 200
    assert fetched.data == b"video-content"

    traversal = client.get("/api/files/../secret.txt")
    assert traversal.status_code == 404


def test_web_cookies_endpoints_and_bot_check_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    observed_kwargs: list[dict[str, Any]] = []

    def fake_extract(target: str, **kwargs: Any) -> VideoMetadata:
        observed_kwargs.append(kwargs)
        if not kwargs:
            raise web.ExtractorError("ERROR: [youtube] Sign in to confirm you're not a bot. Use --cookies")
        return _sample_meta()

    monkeypatch.setattr(web, "extract_video", fake_extract)

    dl_dir = tmp_path / "downloads"
    state_dir = tmp_path / "state"
    app = web.create_app(download_dir=dl_dir, state_dir=state_dir)
    client = app.test_client()

    blocked = client.get("/api/video?target=GD_vtJl-XcI")
    assert blocked.status_code == 400
    assert blocked.get_json()["needs_cookies"] is True

    bad_browser = client.post("/api/cookies", json={"browser": "invalid"})
    assert bad_browser.status_code == 400

    set_browser = client.post("/api/cookies", json={"browser": "firefox"})
    assert set_browser.status_code == 200
    assert set_browser.get_json()["mode"] == "browser"

    ok_after_browser = client.get("/api/video?target=GD_vtJl-XcI")
    assert ok_after_browser.status_code == 200
    assert observed_kwargs[-1] == {"cookies_from_browser": "firefox"}

    upload = client.post(
        "/api/cookies",
        data={"cookies_file": (io.BytesIO(b"# Netscape HTTP Cookie File\n"), "cookies.txt")},
        content_type="multipart/form-data",
    )
    assert upload.status_code == 200
    assert upload.get_json()["mode"] == "file"
    assert (state_dir / "cookies.txt").exists()

    ok_after_file = client.get("/api/video?target=aqz-KE-bpKQ")
    assert ok_after_file.status_code == 200
    assert observed_kwargs[-1] == {"cookies_file": str((state_dir / "cookies.txt").resolve())}

    cleared = client.post("/api/cookies", json={"clear": True})
    assert cleared.status_code == 200
    assert cleared.get_json()["mode"] == "none"
    assert not (state_dir / "cookies.txt").exists()

