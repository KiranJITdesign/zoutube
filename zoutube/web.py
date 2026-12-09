"""Flask web UI and REST API for API-key-free YouTube search, streaming, and downloads."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from typing import Any

from flask import Flask, Response, jsonify, render_template, request, send_from_directory, stream_with_context
import requests

from zoutube.extractor import (
    SUPPORTED_COOKIE_BROWSERS,
    ExtractorError,
    VideoMetadata,
    download_media,
    environment_capabilities,
    extract_video,
    normalize_video_target,
    search_videos,
    validate_cookie_browser,
)

_CACHE_TTL_SECONDS = 300.0
_MAX_COOKIE_BYTES = 2 * 1024 * 1024


class _CookieStore:
    """Thread-safe holder for user-supplied YouTube session cookies (file or browser)."""

    def __init__(self, state_dir: Path) -> None:
        self._lock = threading.Lock()
        self._state_dir = state_dir
        self._managed_file = state_dir / "cookies.txt"
        self._external_file: str | None = os.environ.get("ZOUTUBE_COOKIES") or None
        self._browser: str | None = validate_cookie_browser(os.environ.get("ZOUTUBE_COOKIES_FROM_BROWSER"))

    def set_browser(self, browser: str | None) -> None:
        validated = validate_cookie_browser(browser)
        with self._lock:
            self._browser = validated
            if validated:
                self._external_file = None
                self._delete_managed_file_locked()

    def set_cookie_text(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            raise ExtractorError("Cookies content cannot be empty.")
        encoded = (cleaned + "\n").encode("utf-8")
        if len(encoded) > _MAX_COOKIE_BYTES:
            raise ExtractorError("Cookies file exceeds 2 MB limit.")
        with self._lock:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            self._managed_file.write_bytes(encoded)
            self._external_file = str(self._managed_file)
            self._browser = None

    def clear(self) -> None:
        with self._lock:
            self._browser = None
            self._external_file = None
            self._delete_managed_file_locked()

    def _delete_managed_file_locked(self) -> None:
        if self._managed_file.exists():
            self._managed_file.unlink()

    def ydl_kwargs(self) -> dict[str, str]:
        with self._lock:
            if self._external_file:
                return {"cookies_file": self._external_file}
            if self._browser:
                return {"cookies_from_browser": self._browser}
            return {}

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self._external_file:
                mode = "file"
            elif self._browser:
                mode = "browser"
            else:
                mode = "none"
            return {
                "mode": mode,
                "browser": self._browser,
                "has_cookie_file": bool(self._external_file),
                "supported_browsers": list(SUPPORTED_COOKIE_BROWSERS),
            }


class _MetadataCache:
    """Thread-safe short-lived cache for extracted stream URLs across player range requests."""

    def __init__(self, ttl_seconds: float = _CACHE_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, VideoMetadata]] = {}

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def get_or_extract(self, target: str, ydl_kwargs: dict[str, str] | None = None) -> VideoMetadata:
        normalized = normalize_video_target(target)
        now = time.monotonic()
        with self._lock:
            cached = self._items.get(normalized)
            if cached and (now - cached[0]) < self._ttl:
                return cached[1]
        fresh = extract_video(normalized, **(ydl_kwargs or {}))
        with self._lock:
            self._items[normalized] = (time.monotonic(), fresh)
            if len(self._items) > 32:
                oldest_key = min(self._items, key=lambda k: self._items[k][0])
                self._items.pop(oldest_key, None)
        return fresh


def _is_bot_check_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "not a bot" in msg or "--cookies" in msg


def create_app(download_dir: Path | str = "downloads", state_dir: Path | str | None = None) -> Flask:
    """Create and configure the Zoutube Flask application."""
    app = Flask(__name__, template_folder="templates")
    resolved_downloads = Path(download_dir).resolve()
    resolved_downloads.mkdir(parents=True, exist_ok=True)
    resolved_state = Path(state_dir).resolve() if state_dir else (resolved_downloads.parent / ".zoutube_state")
    app.config["DOWNLOAD_DIR"] = resolved_downloads

    cookies = _CookieStore(resolved_state)
    cache = _MetadataCache()

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/health")
    def api_health() -> Response:
        return jsonify({"status": "ok", **environment_capabilities(), "cookies": cookies.status()})

    @app.get("/api/cookies")
    def api_get_cookies() -> Response:
        return jsonify(cookies.status())

    @app.post("/api/cookies")
    def api_set_cookies() -> tuple[Response, int] | Response:
        try:
            if "cookies_file" in request.files:
                uploaded = request.files["cookies_file"]
                raw_bytes = uploaded.read(_MAX_COOKIE_BYTES + 1)
                if len(raw_bytes) > _MAX_COOKIE_BYTES:
                    return jsonify({"error": "Cookies file exceeds 2 MB limit."}), 400
                cookies.set_cookie_text(raw_bytes.decode("utf-8", errors="replace"))
            else:
                payload: dict[str, Any] = request.get_json(silent=True) or {}
                if payload.get("clear"):
                    cookies.clear()
                elif payload.get("cookies_text"):
                    cookies.set_cookie_text(str(payload["cookies_text"]))
                elif "browser" in payload:
                    cookies.set_browser(str(payload.get("browser") or ""))
                else:
                    return jsonify({"error": "Provide cookies_file, cookies_text, browser, or clear=true."}), 400
        except ExtractorError as exc:
            return jsonify({"error": str(exc)}), 400

        cache.clear()
        return jsonify(cookies.status())

    @app.get("/api/search")
    def api_search() -> tuple[Response, int] | Response:
        query = (request.args.get("q") or "").strip()
        raw_limit = request.args.get("limit", "12")
        try:
            limit = int(raw_limit)
        except ValueError:
            return jsonify({"error": "limit must be an integer"}), 400
        try:
            results = search_videos(query, limit=limit)
        except ExtractorError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"query": query, "results": [r.to_dict() for r in results]})

    @app.get("/api/video")
    def api_video() -> tuple[Response, int] | Response:
        target = (request.args.get("target") or "").strip()
        try:
            meta = cache.get_or_extract(target, cookies.ydl_kwargs())
        except ExtractorError as exc:
            return jsonify({"error": str(exc), "needs_cookies": _is_bot_check_error(exc)}), 400
        return jsonify(meta.to_dict())

    @app.get("/api/proxy")
    def api_proxy() -> tuple[Response, int] | Response:
        """Stream an already-extracted YouTube media URL safely (validates target + format_id)."""
        target = (request.args.get("target") or "").strip()
        format_id = (request.args.get("format_id") or "").strip()
        if not format_id:
            return jsonify({"error": "format_id is required"}), 400
        try:
            meta = cache.get_or_extract(target, cookies.ydl_kwargs())
        except ExtractorError as exc:
            return jsonify({"error": str(exc), "needs_cookies": _is_bot_check_error(exc)}), 400

        stream = meta.find_stream(format_id)
        if stream is None:
            return jsonify({"error": f"Unknown format_id '{format_id}' for video"}), 404

        upstream_headers = dict(stream.http_headers)
        if range_header := request.headers.get("Range"):
            upstream_headers["Range"] = range_header

        try:
            upstream = requests.get(stream.url, headers=upstream_headers, stream=True, timeout=20)
        except requests.RequestException as exc:
            return jsonify({"error": f"Upstream stream error: {exc}"}), 502

        forward_headers: dict[str, str] = {}
        for header_name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
            if header_val := upstream.headers.get(header_name):
                forward_headers[header_name] = header_val
        forward_headers.setdefault("Accept-Ranges", "bytes")

        def generate():
            try:
                for chunk in upstream.iter_content(chunk_size=64 * 1024):
                    if chunk:
                        yield chunk
            finally:
                upstream.close()

        return Response(
            stream_with_context(generate()),
            status=upstream.status_code,
            headers=forward_headers,
        )

    @app.post("/api/download")
    def api_download() -> tuple[Response, int] | Response:
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        target = str(payload.get("target") or "").strip()
        audio_only = bool(payload.get("audio_only", False))
        quality = str(payload.get("quality") or "best")
        try:
            result = download_media(
                target=target,
                output_dir=app.config["DOWNLOAD_DIR"],
                audio_only=audio_only,
                quality=quality,
                **cookies.ydl_kwargs(),
            )
        except ExtractorError as exc:
            return jsonify({"error": str(exc), "needs_cookies": _is_bot_check_error(exc)}), 400
        data = result.to_dict()
        data["download_url"] = f"/api/files/{result.file_name}"
        return jsonify(data)

    @app.get("/api/files/<path:filename>")
    def api_get_file(filename: str) -> tuple[Response, int] | Response:
        base_dir: Path = app.config["DOWNLOAD_DIR"]
        candidate = (base_dir / filename).resolve()
        if candidate.parent != base_dir or candidate.name.startswith(".") or not candidate.is_file():
            return jsonify({"error": "File not found"}), 404
        return send_from_directory(base_dir, candidate.name, as_attachment=True)

    return app
