# yt-dlp Web

A small web page for downloading YouTube videos (and anything else
[yt-dlp](https://github.com/yt-dlp/yt-dlp) supports) on your own computer.

Paste a link, look at the title and thumbnail, choose **Video**, **Audio only**
or an exact format, and click **Download**. Progress, speed and time left show
live. Finished files are saved in the `downloads` folder, and you can also save
each one through the browser.

A web page can't run yt-dlp by itself, so this is a tiny local app: a Python
server (Flask) drives the yt-dlp library, and the page talks to it. It listens
on `127.0.0.1` only, so nothing outside your computer can reach it.

## What you need

| Tool | Why | macOS (Homebrew) | Windows | Debian/Ubuntu |
|---|---|---|---|---|
| Python 3.10+ | Runs the app | `brew install python` | python.org installer | `sudo apt install python3 python3-venv` |
| **ffmpeg** | Merges HD video with audio, converts to MP3, embeds covers, trims | `brew install ffmpeg` | `winget install Gyan.FFmpeg` | `sudo apt install ffmpeg` |
| **Deno** (or Node.js) | YouTube now makes yt-dlp solve JavaScript challenges | `brew install deno` | `winget install DenoLand.Deno` | see deno.com |

Without ffmpeg the app still works, but only for pre-merged formats (often
360p) and audio in its original format. Without Deno or Node.js, YouTube
downloads may fail or offer fewer formats. The page shows a notice for each
missing tool.

## Start it

**macOS / Linux**

```bash
cd ytdlp-web
./start.sh        # or: bash start.sh
```

**Windows:** double-click `start.bat`.

The first run creates a virtual environment in `.venv` and installs the
packages from `requirements.txt` (a minute or so). Then your browser opens at
<http://127.0.0.1:8765>. Stop the app with Ctrl+C in the terminal.

Prefer to do it by hand?

```bash
python3 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

## Using it

1. **Paste a link** in the box. Pasting fetches the video at once; you can also
   drop a link onto the page or click **Paste**.
2. **Choose what to download.**
   - **Video:** pick a quality cap (Best, 1080p, 720p, ...) and a file type.
     *MP4, plays everywhere* gives H.264 + AAC, which opens in QuickTime,
     iMovie, phones and TVs; on YouTube that codec normally stops at 1080p.
     *Best quality* allows VP9/AV1 for 1440p, 4K and HDR, saved as MP4 when the
     codecs fit, otherwise MKV (play MKV with VLC or IINA).
   - **Audio only:** MP3 (V0 or 128 to 320 kbps), M4A, Opus, FLAC, WAV, or the
     original stream with no conversion. M4A or Original avoid a lossy
     re-encode.
   - **Pick a format:** the full yt-dlp format table (resolution, fps, codecs,
     bitrate, size). Video-only formats get the best audio added unless you
     untick that.
3. **More options:** embed title, artist and chapters; embed the thumbnail as
   cover art; subtitles (language codes such as `en`, `en.*,fr`); cut sponsor
   segments with SponsorBlock; download only part of a video (start and end as
   seconds or `h:mm:ss`).
4. **Playlists:** for a link with `list=` in it, tick *Download the whole
   playlist*. Files go into a subfolder named after the playlist, numbered in
   order.
5. **Downloads list:** cancel, retry, remove, or click a file name to save it
   through the browser. Two downloads run at a time; the rest wait in a queue.
   The tab title shows the progress.

File names look like `Title [videoID] 1080p.mp4`, so different versions of
one video sit side by side. Downloading the same version again replaces the
old file.

**Bookmarklet:** to send the YouTube page you're on to the app in one click,
make a bookmark with this as its address:

```
javascript:location.href='http://127.0.0.1:8765/?url='+encodeURIComponent(location.href)
```

## Settings

Set these as environment variables before starting, for example
`YTDLP_WEB_PORT=9000 ./start.sh`.

| Variable | Default | What it does |
|---|---|---|
| `YTDLP_WEB_DOWNLOAD_DIR` | `./downloads` | Where files are saved, e.g. `~/Movies/YouTube` |
| `YTDLP_WEB_PORT` | `8765` | Port to listen on |
| `YTDLP_WEB_HOST` | `127.0.0.1` | Set to `0.0.0.0` to use it from other devices on your network. **There is no password**, so only do that on a network you trust. |
| `YTDLP_WEB_MAX_CONCURRENT` | `2` | Downloads that run at the same time |
| `YTDLP_WEB_FFMPEG` | (search PATH) | Path to ffmpeg, or the folder that contains it |
| `YTDLP_WEB_EXTRA_ARGS` | (none) | Extra yt-dlp options added to every request, e.g. `--cookies-from-browser firefox` or `--limit-rate 5M` |
| `YTDLP_WEB_OPEN_BROWSER` | `1` | Set to `0` to stop it opening a browser tab |

## When something goes wrong

- **"Sign in to confirm you're not a bot"** or age-restricted videos: let
  yt-dlp use your browser's YouTube login, e.g.
  `YTDLP_WEB_EXTRA_ARGS="--cookies-from-browser firefox" ./start.sh`
  (`chrome`, `safari`, `brave` and `edge` work too; Safari needs Full Disk
  Access for the terminal on macOS).
- **Downloads that used to work start failing:** YouTube changes often and
  yt-dlp ships fixes within days. Click the yt-dlp version badge at the top of
  the page to update it, then restart the app. Or run
  `.venv/bin/pip install -U "yt-dlp[default]"`. The badge turns orange when
  your copy is more than 60 days old.
- **Only 360p, or "Requested format is not available":** install ffmpeg (and
  Deno), then restart.
- **"Address already in use":** another program uses port 8765; start with
  `YTDLP_WEB_PORT=8770`.
- **Start over cleanly:** delete the `.venv` folder and run the start script
  again.

The terminal running the app prints nothing per download; errors and warnings
show on each item in the Downloads list.

## How it works

```
browser page  ──JSON──▶  app.py (Flask)  ──▶  yt-dlp library  ──▶  ffmpeg
   static/                 /api/info           extract_info()
   index.html              /api/download       background thread per job
   app.js, style.css       /api/jobs (polled)  progress + postprocessor hooks
```

- The page's choices are turned into ordinary yt-dlp command-line options and
  run through yt-dlp's own option parser, so results match what the `yt-dlp`
  command would do with the same flags.
- Partial files go to `downloads/.incomplete/<job>` and are removed when a
  download finishes, fails or is cancelled.
- The download list lives in memory and is cleared when the app restarts; the
  files stay.
- Safety: the server only answers requests addressed to `localhost`/`127.0.0.1`
  (blocks DNS-rebinding tricks) and only accepts JSON, so other websites you
  visit can't start downloads through it.

Please download only content you have the right to download, and respect
YouTube's terms and the creators' rights.
