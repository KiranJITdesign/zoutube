# Zoutube

API-key-free YouTube search, metadata extraction, direct stream URL extraction, local playback, and media downloader powered by open-source [`yt-dlp`](https://github.com/yt-dlp/yt-dlp) and [`imageio-ffmpeg`](https://github.com/imageio/imageio-ffmpeg).

No Google / YouTube Data API key or login is required.

## Setup

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run CLI

```powershell
# Check yt-dlp, JavaScript runtime, and ffmpeg availability
.\.venv\Scripts\python.exe run.py doctor

# Search YouTube without an API key
.\.venv\Scripts\python.exe run.py search "blender big buck bunny" --limit 5

# Inspect metadata for a video URL or 11-character ID
.\.venv\Scripts\python.exe run.py info aqz-KE-bpKQ

# List direct video & audio stream URLs
.\.venv\Scripts\python.exe run.py streams aqz-KE-bpKQ --kind muxed

# Download video or extract MP3 audio
.\.venv\Scripts\python.exe run.py download aqz-KE-bpKQ --quality 720p
.\.venv\Scripts\python.exe run.py download aqz-KE-bpKQ --audio
```

## Run Local Web App (Public-Safe by Default)

```powershell
# Runs via Waitress in Public Safe Mode (cookies disabled, rate limits & auto-cleanup enabled)
.\.venv\Scripts\python.exe run.py serve --port 8000

# Optional: enable local single-user cookie management on localhost only
.\.venv\Scripts\python.exe run.py serve --port 8000 --local-cookies
```

Open `http://127.0.0.1:8000` in your browser to search YouTube, inspect stream URLs, play extracted streams directly, or download video/MP3 files.

### Public Mode Defaults (Environment Variables)
- `ZOUTUBE_PUBLIC_MODE=1` (disables cookie uploads and `cookies_from_browser`, isolates cache, adds security headers, and serves downloads only via expiring tokens)
- `ZOUTUBE_TRUST_PROXY_HOPS=0` (set to `1` behind Render / Nginx reverse proxy; `0` uses loopback `CF-Connecting-IP` for Cloudflare Tunnel)
- `ZOUTUBE_MAX_CONCURRENT_DOWNLOADS=2`
- `ZOUTUBE_MAX_FILESIZE_MB=250`
- `ZOUTUBE_MAX_STORAGE_MB=1024`
- `ZOUTUBE_MAX_DURATION_SECONDS=1800`
- `ZOUTUBE_FILE_TTL_SECONDS=900`

## Deploy on Render (Docker Web Service)

1. Push your branch (`security/public-deployment` or merged `main`) to GitHub.
2. On Render, choose **New + -> Blueprint** (uses `render.yaml`) or **New + -> Web Service** with **Runtime: Docker** (do **not** choose *Static Site*, which causes `Not Found`).
3. Keep `gunicorn -w 1 --threads 8` (already configured in `Dockerfile`) so rate limits and download tokens share one process.

## Optional Cookies (If YouTube Requests Bot Verification)

If YouTube flags your IP with *"Sign in to confirm you're not a bot"*, pass your own browser session or `cookies.txt`:

```powershell
.\.venv\Scripts\python.exe run.py streams <url_or_id> --cookies-from-browser chrome
# Or via cookies.txt / environment variable for serve:
$env:ZOUTUBE_COOKIES_FROM_BROWSER = "chrome"
.\.venv\Scripts\python.exe run.py serve --port 8000
```

## Run Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
