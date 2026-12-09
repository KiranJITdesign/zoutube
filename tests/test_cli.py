"""Unit tests for zoutube.cli."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from zoutube import cli
from zoutube.extractor import DownloadResult, SearchResult, StreamFormat, VideoMetadata


def test_cli_doctor(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["doctor"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["api_key_required"] is False
    assert "yt_dlp_version" in payload


def test_cli_search_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(
        cli,
        "search_videos",
        lambda q, limit=10: [
            SearchResult(
                video_id="aqz-KE-bpKQ",
                title="Big Buck Bunny",
                url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
                channel="Blender",
                duration=635,
                duration_text="10:35",
                view_count=100,
                thumbnail="",
            )
        ],
    )
    code = cli.main(["search", "bunny", "--limit", "1", "--json"])
    assert code == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["video_id"] == "aqz-KE-bpKQ"


def test_cli_streams_filter(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    meta = VideoMetadata(
        video_id="aqz-KE-bpKQ",
        title="Big Buck Bunny",
        webpage_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        channel="Blender",
        channel_url="",
        duration=635,
        duration_text="10:35",
        view_count=100,
        upload_date="20141110",
        description="",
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
                url="https://cdn/18",
            )
        ],
        video_streams=[],
        audio_streams=[],
    )
    monkeypatch.setattr(cli, "extract_video", lambda target, **kwargs: meta)
    code = cli.main(["streams", "aqz-KE-bpKQ", "--kind", "muxed", "--json"])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["muxed_streams"]) == 1
    assert data["video_streams"] == []


def test_cli_download_and_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(
        cli,
        "download_media",
        lambda target, output_dir, audio_only, quality, **kwargs: DownloadResult(
            video_id="aqz-KE-bpKQ",
            title="Big Buck Bunny",
            file_path=str(Path(output_dir) / "video.mp4"),
            file_name="video.mp4",
            size_bytes=2048,
            audio_only=audio_only,
        ),
    )
    assert cli.main(["download", "aqz-KE-bpKQ", "--out", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["file_name"] == "video.mp4"

    assert cli.main(["info", "https://not-youtube.example/abc"]) == 1
    assert "Error:" in capsys.readouterr().err
