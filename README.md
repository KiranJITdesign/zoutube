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

## Run Local Web App

```powershell
.\.venv\Scripts\python.exe run.py serve --port 8000
```

Open `http://127.0.0.1:8000` in your browser to search YouTube, inspect stream URLs, play extracted streams directly, or download video/MP3 files.

## Optional Cookies (If YouTube Requests Bot Verification)

If YouTube flags your IP with *"Sign in to confirm you're not a bot"*, pass your own browser session or `cookies.txt`:

```powershell
.\.venv\Scripts\python.exe run.py streams <url_or_id> --cookies-from-browser chrome
# Or via cookies.txt / environment variable for serve:
$env:ZOUTUBE_COOKIES_FROM_BROWSER = "chrome"
.\.venv\Scripts\python.exe run.py serve --port 8000
```


## language used
'''
C++20 (.cpp, .h) with Qt 6 (src/, tests/)

JavaScript (.js, .mjs) for injected WebEngine page scripts (src/web/scripts/) and helper scripts (scripts/cdp-eval.mjs)

CMake (CMakeLists.txt, cmake/*.cmake), Bash (scripts/*.sh), Python (scripts/screenshots.py), YAML (snap/snapcraft.yaml, .github/workflows/*.yml), and Markdown (README.md, DOCS/).
'''

## Run Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
