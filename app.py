"""
yt-dlp Web: a small local web front end for yt-dlp.

Run it with `python app.py`, then open http://127.0.0.1:8765 in a browser.

The page talks to this Flask server, which drives the yt-dlp Python library.
Downloads run in background threads; the page polls /api/jobs for progress.
Finished files are saved in the downloads folder and can also be saved
through the browser.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

try:
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled, DownloadError
    from yt_dlp.version import __version__ as YTDLP_VERSION
except ImportError:  # pragma: no cover - friendly message for first-time users
    sys.exit('yt-dlp is not installed. Run:  pip install -r requirements.txt')


# --------------------------------------------------------------------------
# Configuration (environment variables, all optional)
# --------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / 'static'

DOWNLOAD_DIR = Path(os.environ.get('YTDLP_WEB_DOWNLOAD_DIR', BASE_DIR / 'downloads')).expanduser().resolve()
TEMP_ROOT = DOWNLOAD_DIR / '.incomplete'
HOST = os.environ.get('YTDLP_WEB_HOST', '127.0.0.1')
PORT = int(os.environ.get('YTDLP_WEB_PORT', '8765'))
MAX_CONCURRENT = max(1, int(os.environ.get('YTDLP_WEB_MAX_CONCURRENT', '2')))
FFMPEG_LOCATION = os.environ.get('YTDLP_WEB_FFMPEG', '').strip()
# Extra yt-dlp command-line options applied to every request, e.g.
#   YTDLP_WEB_EXTRA_ARGS="--cookies-from-browser firefox --proxy socks5://127.0.0.1:9050"
EXTRA_ARGS = shlex.split(os.environ.get('YTDLP_WEB_EXTRA_ARGS', ''), posix=os.name != 'nt')
OPEN_BROWSER = os.environ.get('YTDLP_WEB_OPEN_BROWSER', '1') not in ('0', 'false', 'no')

LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
LOCAL_ONLY = HOST in LOOPBACK_HOSTS

TIME_RE = re.compile(r'^\d{1,2}(:\d{1,2}){0,2}(\.\d+)?$')
URL_RE = re.compile(r'^https?://', re.I)


def find_ffmpeg() -> str | None:
    if FFMPEG_LOCATION:
        p = Path(FFMPEG_LOCATION).expanduser()
        if p.is_dir():
            exe = p / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
            return str(exe) if exe.exists() else None
        return str(p) if p.exists() else None
    return shutil.which('ffmpeg')


FFMPEG_PATH = find_ffmpeg()
HAS_FFMPEG = FFMPEG_PATH is not None

# YouTube needs a JavaScript runtime to solve its player challenges. yt-dlp
# only enables Deno by default, so enable whichever supported runtimes exist.
JS_RUNTIMES = [rt for rt in ('deno', 'node', 'bun') if shutil.which(rt)]


def base_argv() -> list[str]:
    """yt-dlp CLI options shared by info lookups and downloads."""
    argv = ['--ignore-config', '--no-color']
    if JS_RUNTIMES:
        argv += ['--no-js-runtimes']
        for rt in JS_RUNTIMES:
            argv += ['--js-runtimes', rt]
    if FFMPEG_LOCATION:
        argv += ['--ffmpeg-location', FFMPEG_LOCATION]
    return argv + EXTRA_ARGS


def build_ydl_opts(argv: list[str]) -> dict:
    """Turn CLI-style options into YoutubeDL params.

    Using yt-dlp's own option parser means postprocessors are set up exactly
    as the yt-dlp command would set them up (ordering, thumbnail conversion,
    and so on), so the web app behaves like the CLI.
    """
    try:
        return yt_dlp.parse_options(argv).ydl_opts
    except SystemExit as e:  # optparse calls sys.exit on bad options
        raise ValueError(f'Invalid yt-dlp options: {shlex.join(argv)}') from e


class QuietLogger:
    """Route yt-dlp's messages into a job (or nowhere) instead of stdout."""

    def __init__(self, job: 'Job | None' = None):
        self.job = job

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        if self.job is not None:
            self.job.add_warning(msg)

    def error(self, msg):
        if self.job is not None:
            self.job.last_error = clean_error(msg)


# Messages that are normal and only confuse people when shown as warnings.
NOISY_WARNINGS = ('[generic] Falling back on generic information extractor',)

ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def clean_error(msg: str) -> str:
    msg = ANSI_RE.sub('', str(msg)).strip()
    return re.sub(r'^(ERROR|WARNING):\s*', '', msg)


# --------------------------------------------------------------------------
# Info lookup
# --------------------------------------------------------------------------

def simplify_format(f: dict) -> dict:
    vcodec = f.get('vcodec') or 'none'
    acodec = f.get('acodec') or 'none'
    if vcodec != 'none' and acodec != 'none':
        kind = 'av'
    elif vcodec != 'none':
        kind = 'video'
    elif acodec != 'none':
        kind = 'audio'
    else:
        kind = 'other'  # storyboards, etc.
    return {
        'id': f.get('format_id'),
        'ext': f.get('ext'),
        'kind': kind,
        'resolution': f.get('resolution') or ('audio only' if kind == 'audio' else None),
        'height': f.get('height'),
        'fps': f.get('fps'),
        'vcodec': None if vcodec == 'none' else vcodec,
        'acodec': None if acodec == 'none' else acodec,
        'tbr': f.get('tbr'),
        'abr': f.get('abr'),
        'asr': f.get('asr'),
        'filesize': f.get('filesize') or f.get('filesize_approx'),
        'size_is_estimate': not f.get('filesize') and bool(f.get('filesize_approx')),
        'note': f.get('format_note'),
        'protocol': f.get('protocol'),
        'dynamic_range': f.get('dynamic_range'),
        'language': f.get('language'),
    }


def summarize_info(info: dict, url: str) -> dict:
    if info.get('_type') == 'playlist':
        entries = [e for e in (info.get('entries') or []) if e]
        return {
            'type': 'playlist',
            'url': url,
            'id': info.get('id'),
            'title': info.get('title') or 'Playlist',
            'uploader': info.get('uploader') or info.get('channel'),
            'count': info.get('playlist_count') or len(entries),
            'thumbnail': pick_thumbnail(info) or next((pick_thumbnail(e) for e in entries if pick_thumbnail(e)), None),
            'entries': [{
                'title': e.get('title'),
                'duration': e.get('duration'),
                'id': e.get('id'),
                'url': e.get('url') or e.get('webpage_url'),
            } for e in entries[:500]],
        }

    formats = [simplify_format(f) for f in info.get('formats') or []]
    formats = [f for f in formats if f['kind'] != 'other']
    heights = sorted({f['height'] for f in formats if f['height'] and f['kind'] in ('video', 'av')}, reverse=True)
    subtitles = sorted((info.get('subtitles') or {}).keys())
    auto_subs = sorted((info.get('automatic_captions') or {}).keys())
    return {
        'type': 'video',
        'url': url,
        'id': info.get('id'),
        'title': info.get('title'),
        'uploader': info.get('uploader') or info.get('channel'),
        'uploader_url': info.get('uploader_url') or info.get('channel_url'),
        'duration': info.get('duration'),
        'view_count': info.get('view_count'),
        'upload_date': info.get('upload_date'),
        'thumbnail': pick_thumbnail(info),
        'webpage_url': info.get('webpage_url') or url,
        'extractor': info.get('extractor_key'),
        'is_live': bool(info.get('is_live')),
        'heights': heights,
        'formats': formats,
        'subtitles': subtitles,
        'auto_subtitles_count': len(auto_subs),
        'has_english_auto_subs': any(l == 'en' or l.startswith('en-') for l in auto_subs),
    }


def pick_thumbnail(info: dict) -> str | None:
    if info.get('thumbnail'):
        return info['thumbnail']
    thumbs = [t for t in (info.get('thumbnails') or []) if t.get('url')]
    if not thumbs:
        return None
    # Prefer a mid-sized jpg; fall back to the last (usually the largest).
    jpgs = [t for t in thumbs if '.jpg' in t['url']]
    return (jpgs or thumbs)[-1]['url']


def has_playlist_param(url: str) -> bool:
    return bool(re.search(r'[?&]list=', url))


# --------------------------------------------------------------------------
# Download jobs
# --------------------------------------------------------------------------

ACTIVE_STATES = ('queued', 'downloading', 'processing')

PP_LABELS = {
    'Merger': 'Merging video and audio',
    'ExtractAudio': 'Converting audio',
    'VideoRemuxer': 'Remuxing to the chosen container',
    'VideoConvertor': 'Re-encoding video',
    'EmbedThumbnail': 'Embedding thumbnail',
    'Metadata': 'Writing metadata',
    'EmbedSubtitle': 'Embedding subtitles',
    'SubtitlesConvertor': 'Converting subtitles',
    'ThumbnailsConvertor': 'Converting thumbnail',
    'SponsorBlock': 'Fetching SponsorBlock segments',
    'ModifyChapters': 'Removing sponsor segments',
    'FixupM3u8': 'Fixing up stream',
    'FixupM4a': 'Fixing up audio',
    'FixupStretched': 'Fixing up video',
    'FixupDuplicateMoov': 'Fixing up video',
    'FixupTimestamp': 'Fixing up timestamps',
    'FixupDuration': 'Fixing up duration',
    'MoveFiles': 'Finishing up',
}


@dataclass
class Job:
    id: str
    url: str
    request: dict
    title: str
    thumbnail: str | None
    label: str
    created: float = field(default_factory=time.time)
    status: str = 'queued'
    stage: str = 'Waiting in queue'
    percent: float | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed: float | None = None
    eta: int | None = None
    item_index: int | None = None
    item_count: int | None = None
    files: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    error: str | None = None
    last_error: str | None = None
    finished_at: float | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)

    @property
    def temp_dir(self) -> Path:
        return TEMP_ROOT / self.id

    def add_warning(self, msg: str):
        msg = clean_error(msg)
        if msg.startswith(NOISY_WARNINGS):
            return
        if msg and msg not in self.warnings and len(self.warnings) < 20:
            self.warnings.append(msg)

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'url': self.url,
            'title': self.title,
            'thumbnail': self.thumbnail,
            'label': self.label,
            'created': self.created,
            'status': self.status,
            'stage': self.stage,
            'percent': self.percent,
            'downloaded_bytes': self.downloaded_bytes,
            'total_bytes': self.total_bytes,
            'speed': self.speed,
            'eta': self.eta,
            'item_index': self.item_index,
            'item_count': self.item_count,
            'files': [{'index': i, 'name': f['name'], 'size': f['size']} for i, f in enumerate(self.files)],
            'warnings': self.warnings,
            'error': self.error,
            'finished_at': self.finished_at,
        }


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=MAX_CONCURRENT, thread_name_prefix='download')


def describe_request(req: dict) -> str:
    mode = req.get('mode')
    if mode == 'audio':
        a = req.get('audio') or {}
        fmt = (a.get('format') or 'mp3').upper()
        if fmt == 'BEST':
            return 'Audio · original format'
        q = a.get('quality')
        if fmt == 'MP3' and q and q != '0':
            return f'Audio · MP3 {q} kbps'
        return f'Audio · {fmt}'
    if mode == 'custom':
        c = req.get('custom') or {}
        return f"Format {c.get('format_id')}" + (' + best audio' if c.get('add_audio') else '')
    v = req.get('video') or {}
    h = v.get('max_height')
    q = f'{h}p' if h else 'best quality'
    container = 'MP4' if v.get('compat', 'mp4') == 'mp4' else 'best codecs'
    return f'Video · {q} · {container}'


def download_argv(job: Job) -> list[str]:
    """Translate the page's choices into yt-dlp command-line options."""
    req = job.request
    mode = req.get('mode', 'video')
    extras = req.get('extras') or {}
    playlist = bool(req.get('playlist'))
    argv = base_argv()

    # Where files go: intermediate files in a per-job temp folder, the final
    # file(s) in the downloads folder. Names carry the choice (height, format,
    # clip range) so different versions of one video don't overwrite each
    # other; asking for the same version again replaces the old file.
    argv += ['-P', str(DOWNLOAD_DIR), '-P', f'temp:{job.temp_dir}',
             '--no-mtime', '--windows-filenames', '--force-overwrites']
    suffix = ''
    if mode == 'video':
        suffix = ' %(height)sp'
    elif mode == 'custom':
        suffix = ' [%(format_id)s]'
    start, end = (extras.get('trim_start') or '').strip(), (extras.get('trim_end') or '').strip()
    if (start or end) and not playlist:
        suffix += f" (clip {(start or '0').replace(':', '.')}-{(end or 'end').replace(':', '.')})"
    if playlist:
        argv += ['--yes-playlist', '-o',
                 f'%(playlist_title).120B/%(playlist_index)03d - %(title).150B [%(id)s]{suffix}.%(ext)s']
    else:
        argv += ['--no-playlist', '-o', f'%(title).170B [%(id)s]{suffix}.%(ext)s']

    if mode == 'audio':
        a = req.get('audio') or {}
        fmt = a.get('format') or 'mp3'
        if fmt not in ('mp3', 'm4a', 'opus', 'flac', 'wav', 'best'):
            raise ValueError(f'Unsupported audio format: {fmt}')
        if HAS_FFMPEG:
            pref = {'m4a': 'ba[ext=m4a]/ba/b', 'opus': 'ba[acodec^=opus]/ba/b'}.get(fmt, 'ba/b')
            argv += ['-f', pref, '-x', '--audio-format', fmt]
            quality = str(a.get('quality') or '0')
            if fmt == 'mp3' and re.fullmatch(r'\d{1,3}', quality):
                argv += ['--audio-quality', quality if quality == '0' else f'{quality}K']
        else:
            # Without ffmpeg we can't convert; take the best audio-only stream as-is.
            argv += ['-f', 'ba[ext=m4a]/ba/b']
            job.add_warning('ffmpeg is not installed, so the audio was saved in its original format.')

    elif mode == 'custom':
        c = req.get('custom') or {}
        fid = str(c.get('format_id') or '')
        if not re.fullmatch(r'[A-Za-z0-9_.\-]+', fid):
            raise ValueError('Pick a format from the table first.')
        if c.get('add_audio') and HAS_FFMPEG:
            argv += ['-f', f'{fid}+ba/{fid}', '--merge-output-format', 'mp4/mkv']
        else:
            argv += ['-f', fid]

    else:  # video
        v = req.get('video') or {}
        h = v.get('max_height')
        h = int(h) if h else None
        limit = f'[height<={h}]' if h else ''
        if HAS_FFMPEG:
            argv += ['-f', f'bv*{limit}+ba/b{limit}/bv*+ba/b']
            if v.get('compat', 'mp4') == 'mp4':
                # Same choices as yt-dlp's "-t mp4" preset: H.264 + AAC in MP4.
                argv += ['-S', 'vcodec:h264,lang,quality,res,fps,hdr:12,acodec:aac',
                         '--merge-output-format', 'mp4', '--remux-video', 'mp4']
            else:
                argv += ['--merge-output-format', 'mp4/mkv']
        else:
            # Only formats that already contain both video and audio work without ffmpeg.
            argv += ['-f', f'b{limit}/b']
            job.add_warning('ffmpeg is not installed, so only pre-merged formats (often 360p) are available.')

    # Extras
    if extras.get('embed_metadata', True) and HAS_FFMPEG:
        argv += ['--embed-metadata']
    if extras.get('embed_thumbnail') and HAS_FFMPEG and mode != 'custom':
        if not (mode == 'audio' and (req.get('audio') or {}).get('format') in ('wav', 'best')):
            argv += ['--embed-thumbnail']
    if extras.get('subtitles') and mode != 'audio':
        langs = str(extras.get('sub_langs') or 'en.*,en')
        if not re.fullmatch(r'[A-Za-z0-9_.*,\-]+', langs):
            raise ValueError('Subtitle languages should look like "en" or "en.*,fr".')
        argv += ['--write-subs', '--write-auto-subs', '--sub-langs', langs]
        if HAS_FFMPEG:
            argv += ['--embed-subs']
    if extras.get('sponsorblock') and HAS_FFMPEG:
        argv += ['--sponsorblock-remove', 'sponsor,selfpromo,interaction']
    if (start or end) and not playlist:
        for t in (start, end):
            if t and not TIME_RE.match(t):
                raise ValueError(f'"{t}" is not a valid time. Use seconds or h:mm:ss.')
        if not HAS_FFMPEG:
            raise ValueError('Trimming needs ffmpeg.')
        argv += ['--download-sections', f'*{start or "0"}-{end or "inf"}']
    return argv


def update_job(job: Job, **changes):
    with JOBS_LOCK:
        for k, v in changes.items():
            setattr(job, k, v)


def make_progress_hook(job: Job):
    def hook(d: dict):
        if job.cancel_event.is_set():
            raise DownloadCancelled('Cancelled by user')
        info = d.get('info_dict') or {}
        idx, count = info.get('playlist_index'), info.get('n_entries') or info.get('playlist_count')
        if d['status'] == 'downloading':
            total = d.get('total_bytes') or d.get('total_bytes_estimate')
            done = d.get('downloaded_bytes')
            percent = None
            if total and done is not None:
                percent = min(100.0, done * 100.0 / total)
            elif d.get('fragment_count') and d.get('fragment_index'):
                percent = d['fragment_index'] * 100.0 / d['fragment_count']
            if info.get('vcodec') == 'none':
                what = 'audio'
            elif info.get('acodec') == 'none':
                what = 'video'
            else:
                what = 'file'
            update_job(job, status='downloading', stage=f'Downloading {what}',
                       percent=percent, downloaded_bytes=done, total_bytes=total,
                       speed=d.get('speed'), eta=d.get('eta'),
                       item_index=idx if count else None, item_count=count)
        elif d['status'] == 'finished':
            update_job(job, percent=100.0, speed=None, eta=None)
    return hook


def make_pp_hook(job: Job):
    def hook(d: dict):
        if job.cancel_event.is_set():
            raise DownloadCancelled('Cancelled by user')
        if d.get('status') == 'started':
            label = PP_LABELS.get(d.get('postprocessor'), 'Processing')
            update_job(job, status='processing', stage=label, speed=None, eta=None)
    return hook


def make_post_hook(job: Job):
    def hook(filepath: str):
        p = Path(filepath).resolve()
        try:
            size = p.stat().st_size
        except OSError:
            return
        with JOBS_LOCK:
            if not any(f['path'] == p for f in job.files):
                job.files.append({'path': p, 'name': p.name, 'size': size})
    return hook


def run_job(job: Job):
    if job.cancel_event.is_set():
        return
    update_job(job, status='downloading', stage='Starting')
    try:
        argv = download_argv(job)
        opts = build_ydl_opts(argv)
        opts.update({
            'logger': QuietLogger(job),
            'quiet': True,
            'noprogress': True,
            'progress_hooks': [make_progress_hook(job)],
            'postprocessor_hooks': [make_pp_hook(job)],
            'post_hooks': [make_post_hook(job)],
        })
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        with yt_dlp.YoutubeDL(opts) as ydl:
            retcode = ydl.download([job.url])
        if job.cancel_event.is_set():
            raise DownloadCancelled('Cancelled by user')
        if retcode and not job.files:
            raise DownloadError(job.last_error or 'yt-dlp reported an error.')
        update_job(job, status='finished', stage='Done', percent=100.0, finished_at=time.time())
        if retcode:
            job.add_warning(job.last_error or 'Some items could not be downloaded.')
    except DownloadCancelled:
        update_job(job, status='cancelled', stage='Cancelled', speed=None, eta=None, finished_at=time.time())
    except Exception as e:  # noqa: BLE001 - surface any failure to the page
        if job.cancel_event.is_set():
            update_job(job, status='cancelled', stage='Cancelled', speed=None, eta=None, finished_at=time.time())
        else:
            msg = job.last_error or clean_error(str(e)) or type(e).__name__
            update_job(job, status='error', stage='Failed', error=msg, speed=None, eta=None,
                       finished_at=time.time())
    finally:
        shutil.rmtree(job.temp_dir, ignore_errors=True)


# --------------------------------------------------------------------------
# Web app
# --------------------------------------------------------------------------

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path='/static')


@app.before_request
def guard_host():
    # Block DNS-rebinding attacks while the server is bound to loopback only.
    if LOCAL_ONLY:
        host = (request.host or '').rsplit(':', 1)[0].strip('[]').lower()
        if host not in LOOPBACK_HOSTS:
            abort(403)


def json_body() -> dict:
    # Requiring a JSON content type also forces a CORS preflight, which this
    # server never approves, so other websites can't drive it from a browser.
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, 'Expected a JSON body.')
    return data


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
def json_error(e):
    return jsonify(error=getattr(e, 'description', str(e))), e.code


@app.errorhandler(500)
def json_500(e):
    return jsonify(error='Internal error in yt-dlp Web. See the terminal for details.'), 500


@app.get('/')
def index():
    return send_file(STATIC_DIR / 'index.html')


@app.get('/api/status')
def api_status():
    age_days = None
    m = re.match(r'(\d{4})\.(\d{1,2})\.(\d{1,2})', YTDLP_VERSION)
    if m:
        age_days = (date.today() - date(*map(int, m.groups()))).days
    return jsonify(
        ytdlp_version=YTDLP_VERSION,
        ytdlp_age_days=age_days,
        ffmpeg=FFMPEG_PATH,
        js_runtimes=JS_RUNTIMES,
        download_dir=str(DOWNLOAD_DIR),
        max_concurrent=MAX_CONCURRENT,
        local_only=LOCAL_ONLY,
    )


@app.post('/api/info')
def api_info():
    data = json_body()
    url = str(data.get('url') or '').strip()
    if not URL_RE.match(url):
        return jsonify(error='Paste a full link that starts with http:// or https://'), 400
    playlist = bool(data.get('playlist'))
    argv = base_argv() + (['--yes-playlist', '--flat-playlist'] if playlist else ['--no-playlist'])
    try:
        opts = build_ydl_opts(argv)
        opts.update({'logger': QuietLogger(), 'quiet': True, 'skip_download': True})
        if playlist:
            opts['extract_flat'] = 'in_playlist'
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.sanitize_info(ydl.extract_info(url, download=False))
    except Exception as e:  # noqa: BLE001
        return jsonify(error=clean_error(str(e)) or 'Could not read that link.'), 422
    summary = summarize_info(info, url)
    summary['playlist_available'] = has_playlist_param(url) or summary['type'] == 'playlist'
    return jsonify(summary)


@app.post('/api/download')
def api_download():
    data = json_body()
    url = str(data.get('url') or '').strip()
    if not URL_RE.match(url):
        return jsonify(error='Missing or invalid URL.'), 400
    req = {k: data.get(k) for k in ('mode', 'video', 'audio', 'custom', 'extras', 'playlist')}
    job = Job(id=uuid.uuid4().hex[:12], url=url, request=req,
              title=str(data.get('title') or url)[:300],
              thumbnail=data.get('thumbnail'), label=describe_request(req))
    try:
        download_argv(job)  # validate now so mistakes show up immediately
        job.warnings.clear()
    except ValueError as e:
        return jsonify(error=str(e)), 400
    with JOBS_LOCK:
        JOBS[job.id] = job
    EXECUTOR.submit(run_job, job)
    return jsonify(job.to_dict()), 201


@app.get('/api/jobs')
def api_jobs():
    with JOBS_LOCK:
        jobs = sorted(JOBS.values(), key=lambda j: j.created, reverse=True)
        return jsonify([j.to_dict() for j in jobs])


def get_job(job_id: str) -> Job:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        abort(404, 'No such download.')
    return job


@app.post('/api/jobs/<job_id>/cancel')
def api_cancel(job_id):
    job = get_job(job_id)
    if job.status not in ACTIVE_STATES:
        return jsonify(error='This download is not running.'), 409
    job.cancel_event.set()
    if job.status == 'queued':
        update_job(job, status='cancelled', stage='Cancelled', finished_at=time.time())
    else:
        update_job(job, stage='Cancelling…')
    return jsonify(job.to_dict())


@app.post('/api/jobs/<job_id>/retry')
def api_retry(job_id):
    old = get_job(job_id)
    job = Job(id=uuid.uuid4().hex[:12], url=old.url, request=old.request,
              title=old.title, thumbnail=old.thumbnail, label=old.label)
    with JOBS_LOCK:
        JOBS.pop(old.id, None)
        JOBS[job.id] = job
    EXECUTOR.submit(run_job, job)
    return jsonify(job.to_dict()), 201


@app.delete('/api/jobs/<job_id>')
def api_remove(job_id):
    job = get_job(job_id)
    if job.status in ACTIVE_STATES:
        return jsonify(error='Cancel the download before removing it.'), 409
    with JOBS_LOCK:
        JOBS.pop(job_id, None)
    return jsonify(ok=True)


@app.post('/api/jobs/clear')
def api_clear():
    with JOBS_LOCK:
        for jid in [j.id for j in JOBS.values() if j.status not in ACTIVE_STATES]:
            del JOBS[jid]
    return jsonify(ok=True)


@app.get('/api/jobs/<job_id>/files/<int:index>')
def api_file(job_id, index):
    job = get_job(job_id)
    if not 0 <= index < len(job.files):
        abort(404, 'No such file.')
    path: Path = job.files[index]['path']
    if not path.is_relative_to(DOWNLOAD_DIR) or not path.is_file():
        abort(404, 'The file is no longer in the downloads folder.')
    return send_file(path, as_attachment=True, download_name=path.name)


@app.post('/api/open-folder')
def api_open_folder():
    if not LOCAL_ONLY:
        return jsonify(error='Only available when running locally.'), 403
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if sys.platform.startswith('win'):
            os.startfile(DOWNLOAD_DIR)  # type: ignore[attr-defined]
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', str(DOWNLOAD_DIR)])
        else:
            subprocess.Popen(['xdg-open', str(DOWNLOAD_DIR)])
    except Exception as e:  # noqa: BLE001
        return jsonify(error=f'Could not open the folder: {e}'), 500
    return jsonify(ok=True)


@app.post('/api/update-ytdlp')
def api_update_ytdlp():
    if not LOCAL_ONLY:
        return jsonify(error='Only available when running locally.'), 403
    cmd = [sys.executable, '-m', 'pip', 'install', '-U', 'yt-dlp[default]']
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except Exception as e:  # noqa: BLE001
        return jsonify(error=str(e)), 500
    tail = (out.stdout + out.stderr).strip().splitlines()[-6:]
    if out.returncode != 0:
        return jsonify(error='pip failed:\n' + '\n'.join(tail)), 500
    return jsonify(ok=True, output='\n'.join(tail),
                   message='Updated. Restart the app to use the new version.')


def main():
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)  # leftovers from a previous run
    url = f'http://{"127.0.0.1" if HOST in ("0.0.0.0", "::") else HOST}:{PORT}'
    print(f'\n  yt-dlp Web  ·  yt-dlp {YTDLP_VERSION}')
    print(f'  ffmpeg:      {FFMPEG_PATH or "NOT FOUND (merging, MP3 conversion and trimming are disabled)"}')
    print(f'  JS runtime:  {", ".join(JS_RUNTIMES) or "NOT FOUND (YouTube downloads may fail; install Deno)"}')
    print(f'  Downloads:   {DOWNLOAD_DIR}')
    print(f'\n  Open {url} in your browser. Press Ctrl+C to stop.\n')
    if not LOCAL_ONLY:
        print('  WARNING: listening beyond this computer with no password. Anyone on your network can use it.\n')
    # Hide the development-server banner and the per-request log lines
    # (the page polls for progress about once a second).
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    if OPEN_BROWSER:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host=HOST, port=PORT, debug=False, threaded=True)


if __name__ == '__main__':
    main()
