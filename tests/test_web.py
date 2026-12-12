"""Unit and security tests for zoutube.web Flask endpoints."""

from __future__ import annotations

import io
import os
from pathlib import Path
import threading
import time
from typing import Any

import pytest

from zoutube import web
from zoutube.extractor import DownloadResult, SearchResult, StreamFormat, VideoMetadata


def _sample_meta(duration: int | None = 635) -> VideoMetadata:
    return VideoMetadata(
        video_id="aqz-KE-bpKQ",
        title="Big Buck Bunny",
        webpage_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        channel="Blender",
        channel_url="",
        duration=duration,
        duration_text="10:35" if duration else "--:--",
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


def test_web_health_and_security_headers(tmp_path: Path) -> None:
    app = web.create_app(download_dir=tmp_path / "dl", state_dir=tmp_path / "state")
    client = app.test_client()

    home = client.get("/")
    assert home.status_code == 200
    assert b"Zoutube" in home.data
    assert home.headers["X-Content-Type-Options"] == "nosniff"
    assert home.headers["X-Frame-Options"] == "DENY"
    assert home.headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in home.headers["Content-Security-Policy"]

    health = client.get("/api/health")
    assert health.status_code == 200
    data = health.get_json()
    assert data["api_key_required"] is False
    assert data["public_mode"] is True
    assert data["cookies"]["mode"] == "disabled"


def test_web_search_and_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[dict[str, Any]] = []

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

    def fake_extract(target: str, **kwargs: Any) -> VideoMetadata:
        observed.append(kwargs)
        return _sample_meta()

    monkeypatch.setattr(web, "extract_video", fake_extract)

    app = web.create_app(download_dir=tmp_path / "dl", state_dir=tmp_path / "state")
    client = app.test_client()

    res = client.get("/api/search?q=bunny&limit=5")
    assert res.status_code == 200
    assert res.get_json()["results"][0]["video_id"] == "aqz-KE-bpKQ"

    vid = client.get("/api/video?target=aqz-KE-bpKQ")
    assert vid.status_code == 200
    assert vid.get_json()["muxed_streams"][0]["format_id"] == "18"
    assert observed[-1] == {"allow_cookies": False}


def test_web_proxy_validates_target_and_streams_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "extract_video", lambda target, **kwargs: _sample_meta())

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

    app = web.create_app(download_dir=tmp_path / "dl", state_dir=tmp_path / "state")
    client = app.test_client()

    bad_target = client.get("/api/proxy?target=https://evil.example/x&format_id=18")
    assert bad_target.status_code == 400

    unknown_fmt = client.get("/api/proxy?target=aqz-KE-bpKQ&format_id=999")
    assert unknown_fmt.status_code == 404

    ok = client.get("/api/proxy?target=aqz-KE-bpKQ&format_id=18", headers={"Range": "bytes=0-5"})
    assert ok.status_code == 206
    assert ok.data == b"abcdef"
    assert ok.headers["Content-Range"] == "bytes 0-5/100"


def test_web_download_uses_opaque_tokens_and_hides_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir()
    saved = dl_dir / "demo.mp4"
    saved.write_bytes(b"video-content")

    monkeypatch.setattr(web, "extract_video", lambda target, **kwargs: _sample_meta())
    monkeypatch.setattr(
        web,
        "download_media",
        lambda target, output_dir, audio_only, quality, **kwargs: DownloadResult(
            video_id="aqz-KE-bpKQ",
            title="Demo",
            file_path=str(saved),
            file_name="demo.mp4",
            size_bytes=len(b"video-content"),
            audio_only=audio_only,
        ),
    )

    app = web.create_app(download_dir=dl_dir, state_dir=tmp_path / "state")
    client = app.test_client()

    dl = client.post("/api/download", json={"target": "aqz-KE-bpKQ", "quality": "720p"})
    assert dl.status_code == 200
    payload = dl.get_json()
    assert "file_path" not in payload
    assert payload["download_url"].startswith("/api/files/")
    assert payload["download_url"] != "/api/files/demo.mp4"

    fetched = client.get(payload["download_url"])
    assert fetched.status_code == 200
    assert fetched.data == b"video-content"

    direct_guess = client.get("/api/files/demo.mp4")
    assert direct_guess.status_code == 404

    traversal = client.get("/api/files/../secret.txt")
    assert traversal.status_code == 404


def test_public_mode_blocks_cookie_uploads_and_browser_access(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    stale_cookie = state_dir / "cookies.txt"
    stale_cookie.write_text("# stale", encoding="utf-8")

    app = web.create_app(download_dir=tmp_path / "dl", state_dir=state_dir, public_mode=True)
    client = app.test_client()

    assert not stale_cookie.exists()
    assert client.post("/api/cookies", json={"browser": "firefox"}).status_code == 403
    assert client.post("/api/cookies", json={"cookies_text": "abc"}).status_code == 403
    assert client.get("/api/cookies").get_json()["mode"] == "disabled"


def test_public_mode_rate_limits_and_cf_ip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "search_videos", lambda q, limit=12: [])
    policy = web.SecurityPolicy(public_mode=True, search_rate_limit=(2, 60.0))
    app = web.create_app(download_dir=tmp_path / "dl", state_dir=tmp_path / "state", policy=policy)
    client = app.test_client()

    assert client.get("/api/search?q=a", headers={"CF-Connecting-IP": "198.51.100.10"}).status_code == 200
    assert client.get("/api/search?q=b", headers={"CF-Connecting-IP": "198.51.100.10"}).status_code == 200
    blocked = client.get("/api/search?q=c", headers={"CF-Connecting-IP": "198.51.100.10"})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1

    # Different public visitor IP behind local cloudflared tunnel gets its own quota
    assert client.get("/api/search?q=d", headers={"CF-Connecting-IP": "198.51.100.11"}).status_code == 200

    # Non-loopback remote_addr cannot spoof CF-Connecting-IP
    assert client.get(
        "/api/search?q=e",
        environ_base={"REMOTE_ADDR": "203.0.113.5"},
        headers={"CF-Connecting-IP": "198.51.100.99"},
    ).status_code == 200
    assert client.get(
        "/api/search?q=f",
        environ_base={"REMOTE_ADDR": "203.0.113.5"},
        headers={"CF-Connecting-IP": "198.51.100.88"},
    ).status_code == 200
    assert client.get(
        "/api/search?q=g",
        environ_base={"REMOTE_ADDR": "203.0.113.5"},
        headers={"CF-Connecting-IP": "198.51.100.77"},
    ).status_code == 429


def test_render_proxy_hops_rate_limits_by_forwarded_ip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "search_videos", lambda q, limit=12: [])
    policy = web.SecurityPolicy(public_mode=True, search_rate_limit=(1, 60.0), trust_proxy_hops=1)
    app = web.create_app(download_dir=tmp_path / "dl", state_dir=tmp_path / "state", policy=policy)
    client = app.test_client()

    assert client.get(
        "/api/search?q=a",
        environ_base={"REMOTE_ADDR": "10.0.0.5"},
        headers={"X-Forwarded-For": "198.51.100.40"},
    ).status_code == 200
    assert client.get(
        "/api/search?q=b",
        environ_base={"REMOTE_ADDR": "10.0.0.5"},
        headers={"X-Forwarded-For": "198.51.100.40"},
    ).status_code == 429
    # Different visitor IP behind Render's proxy gets its own bucket
    assert client.get(
        "/api/search?q=c",
        environ_base={"REMOTE_ADDR": "10.0.0.5"},
        headers={"X-Forwarded-For": "198.51.100.41"},
    ).status_code == 200


def test_public_mode_duration_concurrency_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir()

    # Pre-seed an expired file and an over-quota older file
    old_file = dl_dir / "old.mp4"
    old_file.write_bytes(b"123456")
    old_mtime = time.time() - 500
    os.utime(old_file, (old_mtime, old_mtime))

    policy = web.SecurityPolicy(
        public_mode=True,
        max_concurrent_downloads=1,
        max_duration_seconds=600,
        max_storage_bytes=10,
        file_ttl_seconds=60.0,
    )

    # Video exceeding duration limit is rejected before download
    monkeypatch.setattr(web, "extract_video", lambda target, **kwargs: _sample_meta(duration=900))
    app = web.create_app(download_dir=dl_dir, state_dir=tmp_path / "state", policy=policy)
    assert not old_file.exists()  # startup cleanup removed expired file

    client = app.test_client()
    too_long = client.post("/api/download", json={"target": "aqz-KE-bpKQ"})
    assert too_long.status_code == 400
    assert "exceeds public limit" in too_long.get_json()["error"]

    # Concurrent download slot exhaustion returns 429
    monkeypatch.setattr(web, "extract_video", lambda target, **kwargs: _sample_meta(duration=60))
    entered = threading.Event()
    release = threading.Event()

    def slow_download(target: str, output_dir: Path, audio_only: bool, quality: str, **kwargs: Any) -> DownloadResult:
        entered.set()
        release.wait(timeout=3)
        out = Path(output_dir) / "fresh.mp4"
        out.write_bytes(b"ok")
        return DownloadResult(
            video_id="aqz-KE-bpKQ",
            title="Fresh",
            file_path=str(out),
            file_name="fresh.mp4",
            size_bytes=2,
            audio_only=audio_only,
        )

    monkeypatch.setattr(web, "download_media", slow_download)

    first_status: list[int] = []

    def run_first() -> None:
        with app.test_client() as c1:
            r = c1.post("/api/download", json={"target": "YE7VzlLtp-4"})
            first_status.append(r.status_code)

    t = threading.Thread(target=run_first)
    t.start()
    assert entered.wait(timeout=2)

    second = client.post("/api/download", json={"target": "YE7VzlLtp-4"})
    assert second.status_code == 429

    release.set()
    t.join(timeout=3)
    assert first_status == [200]


def test_local_cookies_mode_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    observed_kwargs: list[dict[str, Any]] = []

    def fake_extract(target: str, **kwargs: Any) -> VideoMetadata:
        observed_kwargs.append(kwargs)
        if "cookies_file" not in kwargs and "cookies_from_browser" not in kwargs:
            raise web.ExtractorError("ERROR: [youtube] Sign in to confirm you're not a bot. Use --cookies")
        return _sample_meta()

    monkeypatch.setattr(web, "extract_video", fake_extract)

    dl_dir = tmp_path / "downloads"
    state_dir = tmp_path / "state"
    app = web.create_app(download_dir=dl_dir, state_dir=state_dir, public_mode=False)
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
