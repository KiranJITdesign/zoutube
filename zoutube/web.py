"""Flask web UI and REST API for Zoutube with public-deployment security controls."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any

from flask import Flask, Response, jsonify, render_template, request, send_from_directory, stream_with_context
import requests
from werkzeug.middleware.proxy_fix import ProxyFix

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
_DEFAULT_MAX_FILESIZE_BYTES = 250 * 1024 * 1024
_DEFAULT_MAX_STORAGE_BYTES = 1024 * 1024 * 1024
_DEFAULT_MAX_DURATION_SECONDS = 1800
_DEFAULT_FILE_TTL_SECONDS = 900.0
_LOOPBACK_ADDRS = {"127.0.0.1", "::1"}


@dataclass(frozen=True)
class SecurityPolicy:
    """Configurable security, quota, and rate-limit settings for web deployments."""

    public_mode: bool = True
    max_concurrent_downloads: int = 2
    max_filesize_bytes: int = _DEFAULT_MAX_FILESIZE_BYTES
    max_storage_bytes: int = _DEFAULT_MAX_STORAGE_BYTES
    max_duration_seconds: int = _DEFAULT_MAX_DURATION_SECONDS
    file_ttl_seconds: float = _DEFAULT_FILE_TTL_SECONDS
    search_rate_limit: tuple[int, float] = (20, 60.0)
    video_rate_limit: tuple[int, float] = (15, 60.0)
    proxy_rate_limit: tuple[int, float] = (60, 60.0)
    download_rate_limit: tuple[int, float] = (5, 60.0)
    trust_proxy_headers: bool = True
    trust_proxy_hops: int = 0

    @classmethod
    def from_env(cls, public_mode: bool | None = None) -> "SecurityPolicy":
        """Build policy from environment variables with secure public defaults."""
        if public_mode is None:
            env_public = os.environ.get("ZOUTUBE_PUBLIC_MODE", "1").strip().lower()
            resolved_public = env_public not in {"0", "false", "no", "off"}
        else:
            resolved_public = public_mode

        max_mb = int(os.environ.get("ZOUTUBE_MAX_FILESIZE_MB", "250"))
        max_storage_mb = int(os.environ.get("ZOUTUBE_MAX_STORAGE_MB", "1024"))
        max_dur = int(os.environ.get("ZOUTUBE_MAX_DURATION_SECONDS", "1800"))
        max_conc = max(1, int(os.environ.get("ZOUTUBE_MAX_CONCURRENT_DOWNLOADS", "2")))
        ttl = float(os.environ.get("ZOUTUBE_FILE_TTL_SECONDS", "900"))
        proxy_hops = max(0, int(os.environ.get("ZOUTUBE_TRUST_PROXY_HOPS", "0")))
        return cls(
            public_mode=resolved_public,
            max_concurrent_downloads=max_conc,
            max_filesize_bytes=max(1, max_mb) * 1024 * 1024,
            max_storage_bytes=max(1, max_storage_mb) * 1024 * 1024,
            max_duration_seconds=max(0, max_dur),
            file_ttl_seconds=max(10.0, ttl),
            trust_proxy_hops=proxy_hops,
        )


class _RateLimiter:
    """Thread-safe per-IP sliding-window rate limiter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._windows: dict[tuple[str, str], deque[float]] = {}

    def check(self, bucket: str, client_ip: str, limit: int, window_seconds: float) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        key = (bucket, client_ip)
        with self._lock:
            entries = self._windows.setdefault(key, deque())
            while entries and entries[0] <= cutoff:
                entries.popleft()
            if len(entries) >= limit:
                retry_after = max(1, int(entries[0] + window_seconds - now) + 1)
                return False, retry_after
            entries.append(now)
            if len(self._windows) > 4096:
                stale = [k for k, q in self._windows.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    self._windows.pop(k, None)
            return True, 0


class _CookieStore:
    """Thread-safe holder for user-supplied session cookies when public_mode is disabled."""

    def __init__(self, state_dir: Path, public_mode: bool) -> None:
        self._lock = threading.Lock()
        self._public_mode = public_mode
        self._state_dir = state_dir
        self._managed_file = state_dir / "cookies.txt"
        if public_mode:
            self._delete_managed_file_locked()
            self._external_file: str | None = None
            self._browser: str | None = None
        else:
            self._external_file = os.environ.get("ZOUTUBE_COOKIES") or None
            self._browser = validate_cookie_browser(os.environ.get("ZOUTUBE_COOKIES_FROM_BROWSER"))

    def set_browser(self, browser: str | None) -> None:
        if self._public_mode:
            raise ExtractorError("Browser cookie access is disabled in public mode.")
        validated = validate_cookie_browser(browser)
        with self._lock:
            self._browser = validated
            if validated:
                self._external_file = None
                self._delete_managed_file_locked()

    def set_cookie_text(self, text: str) -> None:
        if self._public_mode:
            raise ExtractorError("Cookie uploads are disabled in public mode.")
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

    def ydl_kwargs(self) -> dict[str, Any]:
        if self._public_mode:
            return {"allow_cookies": False}
        with self._lock:
            if self._external_file:
                return {"cookies_file": self._external_file}
            if self._browser:
                return {"cookies_from_browser": self._browser}
            return {}

    def cache_scope(self) -> str:
        if self._public_mode:
            return "public"
        with self._lock:
            if self._external_file:
                return f"file:{self._external_file}"
            if self._browser:
                return f"browser:{self._browser}"
            return "anon"

    def status(self) -> dict[str, Any]:
        if self._public_mode:
            return {
                "mode": "disabled",
                "public_mode": True,
                "browser": None,
                "has_cookie_file": False,
                "supported_browsers": [],
            }
        with self._lock:
            if self._external_file:
                mode = "file"
            elif self._browser:
                mode = "browser"
            else:
                mode = "none"
            return {
                "mode": mode,
                "public_mode": False,
                "browser": self._browser,
                "has_cookie_file": bool(self._external_file),
                "supported_browsers": list(SUPPORTED_COOKIE_BROWSERS),
            }


class _MetadataCache:
    """Thread-safe short-lived cache keyed by (target, cookie_scope)."""

    def __init__(self, ttl_seconds: float = _CACHE_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._items: dict[tuple[str, str], tuple[float, VideoMetadata]] = {}

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def get_or_extract(
        self,
        target: str,
        ydl_kwargs: dict[str, Any] | None = None,
        scope: str = "public",
    ) -> VideoMetadata:
        normalized = normalize_video_target(target)
        key = (normalized, scope)
        now = time.monotonic()
        with self._lock:
            cached = self._items.get(key)
            if cached and (now - cached[0]) < self._ttl:
                return cached[1]
        fresh = extract_video(normalized, **(ydl_kwargs or {}))
        with self._lock:
            self._items[key] = (time.monotonic(), fresh)
            if len(self._items) > 32:
                oldest_key = min(self._items, key=lambda k: self._items[k][0])
                self._items.pop(oldest_key, None)
        return fresh


class _DownloadRegistry:
    """Tracks generated downloads via opaque tokens and enforces TTL + storage limits."""

    def __init__(self, download_dir: Path, ttl_seconds: float, max_storage_bytes: int) -> None:
        self._dir = download_dir
        self._ttl = ttl_seconds
        self._max_storage_bytes = max_storage_bytes
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[Path, float]] = {}

    def register(self, file_path: Path) -> str:
        resolved = file_path.resolve()
        token = secrets.token_urlsafe(18)
        now = time.time()
        with self._lock:
            self._cleanup_locked(now)
            self._tokens[token] = (resolved, now + self._ttl)
        return token

    def resolve(self, token: str) -> Path | None:
        now = time.time()
        with self._lock:
            self._cleanup_locked(now)
            entry = self._tokens.get(token)
            if not entry:
                return None
            file_path, expires_at = entry
            if now >= expires_at or file_path.parent != self._dir or not file_path.is_file():
                self._tokens.pop(token, None)
                return None
            return file_path

    def cleanup(self) -> None:
        with self._lock:
            self._cleanup_locked(time.time())

    def _cleanup_locked(self, now: float) -> None:
        expired_tokens = [tok for tok, (_, exp) in self._tokens.items() if now >= exp]
        for tok in expired_tokens:
            path, _ = self._tokens.pop(tok)
            path.unlink(missing_ok=True)

        files: list[tuple[float, int, Path]] = []
        total_bytes = 0
        for item in self._dir.iterdir():
            if not item.is_file():
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            if (now - stat.st_mtime) >= self._ttl:
                item.unlink(missing_ok=True)
                self._drop_path_tokens_locked(item.resolve())
                continue
            files.append((stat.st_mtime, stat.st_size, item))
            total_bytes += stat.st_size

        if total_bytes > self._max_storage_bytes:
            files.sort(key=lambda entry: entry[0])
            for _, size, item in files:
                if total_bytes <= self._max_storage_bytes:
                    break
                item.unlink(missing_ok=True)
                self._drop_path_tokens_locked(item.resolve())
                total_bytes -= size

    def _drop_path_tokens_locked(self, resolved: Path) -> None:
        matching = [tok for tok, (p, _) in self._tokens.items() if p == resolved]
        for tok in matching:
            self._tokens.pop(tok, None)


def _is_bot_check_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "not a bot" in msg or "--cookies" in msg


def _resolve_client_ip(trust_proxy_headers: bool, trust_proxy_hops: int) -> str:
    remote = (request.remote_addr or "127.0.0.1").strip()
    if trust_proxy_hops > 0:
        return remote
    if trust_proxy_headers and remote in _LOOPBACK_ADDRS:
        cf_ip = (request.headers.get("CF-Connecting-IP") or "").strip()
        if cf_ip:
            return cf_ip
        xff = (request.headers.get("X-Forwarded-For") or "").strip()
        if xff:
            return xff.split(",")[0].strip()
    return remote


def create_app(
    download_dir: Path | str = "downloads",
    state_dir: Path | str | None = None,
    public_mode: bool | None = None,
    policy: SecurityPolicy | None = None,
) -> Flask:
    """Create and configure the Zoutube Flask application."""
    active_policy = policy or SecurityPolicy.from_env(public_mode=public_mode)
    app = Flask(__name__, template_folder="templates")
    if active_policy.trust_proxy_hops > 0:
        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app,
            x_for=active_policy.trust_proxy_hops,
            x_proto=active_policy.trust_proxy_hops,
            x_host=active_policy.trust_proxy_hops,
        )
    resolved_downloads = Path(download_dir).resolve()
    resolved_downloads.mkdir(parents=True, exist_ok=True)
    resolved_state = Path(state_dir).resolve() if state_dir else (resolved_downloads.parent / ".zoutube_state")
    app.config["DOWNLOAD_DIR"] = resolved_downloads
    app.config["POLICY"] = active_policy

    cookies = _CookieStore(resolved_state, public_mode=active_policy.public_mode)
    cache = _MetadataCache()
    limiter = _RateLimiter()
    registry = _DownloadRegistry(
        download_dir=resolved_downloads,
        ttl_seconds=active_policy.file_ttl_seconds,
        max_storage_bytes=active_policy.max_storage_bytes,
    )
    download_semaphore = threading.BoundedSemaphore(active_policy.max_concurrent_downloads)
    registry.cleanup()

    def _enforce_rate_limit(bucket: str, limit_cfg: tuple[int, float]) -> tuple[Response, int] | None:
        client_ip = _resolve_client_ip(active_policy.trust_proxy_headers, active_policy.trust_proxy_hops)
        allowed, retry_after = limiter.check(bucket, client_ip, limit_cfg[0], limit_cfg[1])
        if allowed:
            return None
        resp = jsonify({"error": f"Rate limit exceeded for {bucket}. Retry in {retry_after}s."})
        resp.headers["Retry-After"] = str(retry_after)
        return resp, 429

    @app.after_request
    def _add_security_headers(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' https://i.ytimg.com https://*.ytimg.com data:; "
            "media-src 'self' blob:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'",
        )
        return response

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/health")
    def api_health() -> Response:
        return jsonify(
            {
                "status": "ok",
                **environment_capabilities(),
                "public_mode": active_policy.public_mode,
                "limits": {
                    "max_concurrent_downloads": active_policy.max_concurrent_downloads,
                    "max_filesize_bytes": active_policy.max_filesize_bytes,
                    "max_duration_seconds": active_policy.max_duration_seconds,
                    "file_ttl_seconds": active_policy.file_ttl_seconds,
                },
                "cookies": cookies.status(),
            }
        )

    @app.get("/api/cookies")
    def api_get_cookies() -> Response:
        return jsonify(cookies.status())

    @app.post("/api/cookies")
    def api_set_cookies() -> tuple[Response, int] | Response:
        if active_policy.public_mode:
            return jsonify({"error": "Cookie uploads and browser cookie access are disabled in public mode."}), 403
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
        if limited := _enforce_rate_limit("search", active_policy.search_rate_limit):
            return limited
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
        if limited := _enforce_rate_limit("video", active_policy.video_rate_limit):
            return limited
        target = (request.args.get("target") or "").strip()
        try:
            meta = cache.get_or_extract(target, cookies.ydl_kwargs(), scope=cookies.cache_scope())
        except ExtractorError as exc:
            return jsonify(
                {
                    "error": str(exc),
                    "needs_cookies": (not active_policy.public_mode) and _is_bot_check_error(exc),
                }
            ), 400
        return jsonify(meta.to_dict())

    @app.get("/api/proxy")
    def api_proxy() -> tuple[Response, int] | Response:
        """Stream an already-extracted YouTube media URL safely (validates target + format_id)."""
        if limited := _enforce_rate_limit("proxy", active_policy.proxy_rate_limit):
            return limited
        target = (request.args.get("target") or "").strip()
        format_id = (request.args.get("format_id") or "").strip()
        if not format_id:
            return jsonify({"error": "format_id is required"}), 400
        try:
            meta = cache.get_or_extract(target, cookies.ydl_kwargs(), scope=cookies.cache_scope())
        except ExtractorError as exc:
            return jsonify(
                {
                    "error": str(exc),
                    "needs_cookies": (not active_policy.public_mode) and _is_bot_check_error(exc),
                }
            ), 400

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
        if limited := _enforce_rate_limit("download", active_policy.download_rate_limit):
            return limited

        payload: dict[str, Any] = request.get_json(silent=True) or {}
        target = str(payload.get("target") or "").strip()
        audio_only = bool(payload.get("audio_only", False))
        quality = str(payload.get("quality") or "best")

        if active_policy.public_mode and active_policy.max_duration_seconds > 0:
            try:
                meta = cache.get_or_extract(target, cookies.ydl_kwargs(), scope=cookies.cache_scope())
            except ExtractorError as exc:
                return jsonify({"error": str(exc), "needs_cookies": False}), 400
            if meta.duration is None or meta.duration > active_policy.max_duration_seconds:
                return (
                    jsonify(
                        {
                            "error": (
                                f"Video duration exceeds public limit of "
                                f"{active_policy.max_duration_seconds // 60} minutes."
                            )
                        }
                    ),
                    400,
                )

        if not download_semaphore.acquire(blocking=False):
            return jsonify({"error": "Server download queue is busy. Please retry shortly."}), 429

        try:
            registry.cleanup()
            dl_kwargs: dict[str, Any] = {**cookies.ydl_kwargs()}
            if active_policy.max_filesize_bytes > 0:
                dl_kwargs["max_filesize_bytes"] = active_policy.max_filesize_bytes
            result = download_media(
                target=target,
                output_dir=app.config["DOWNLOAD_DIR"],
                audio_only=audio_only,
                quality=quality,
                **dl_kwargs,
            )
            token = registry.register(Path(result.file_path))
        except ExtractorError as exc:
            return (
                jsonify(
                    {
                        "error": str(exc),
                        "needs_cookies": (not active_policy.public_mode) and _is_bot_check_error(exc),
                    }
                ),
                400,
            )
        finally:
            download_semaphore.release()

        data = result.to_dict()
        data.pop("file_path", None)
        data["download_url"] = f"/api/files/{token}"
        data["expires_in_seconds"] = int(active_policy.file_ttl_seconds)
        return jsonify(data)

    @app.get("/api/files/<token>")
    def api_get_file(token: str) -> tuple[Response, int] | Response:
        resolved = registry.resolve(token)
        if resolved is None:
            return jsonify({"error": "File not found or expired"}), 404
        return send_from_directory(resolved.parent, resolved.name, as_attachment=True)

    return app
