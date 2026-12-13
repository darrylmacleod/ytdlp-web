'use strict';

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const state = {
  status: null,        // /api/status
  info: null,          // /api/info result for the current link
  mode: 'video',       // video | audio | custom
  maxHeight: null,     // null = best
  audioFormat: 'mp3',
  formatId: null,      // custom mode
  formatFilter: 'all',
  pollTimer: null,
  knownStatuses: {},   // job id -> last status, to notice when a job finishes
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
async function api(path, options = {}) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (opts.body !== undefined && typeof opts.body !== 'string') {
    opts.body = JSON.stringify(opts.body);
    opts.headers['Content-Type'] = 'application/json';
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new Error('Cannot reach the yt-dlp Web server. Is it still running?');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function formatBytes(n) {
  if (n == null || !isFinite(n)) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n >= 100 || i === 0 ? 0 : 1)} ${units[i]}`;
}

function formatDuration(s) {
  if (s == null || !isFinite(s)) return '';
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const mm = h ? String(m).padStart(2, '0') : String(m);
  return (h ? `${h}:` : '') + `${mm}:${String(sec).padStart(2, '0')}`;
}

function formatCount(n) {
  if (n == null) return '';
  return new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

function formatDate(yyyymmdd) {
  if (!yyyymmdd || yyyymmdd.length !== 8) return '';
  const d = new Date(+yyyymmdd.slice(0, 4), +yyyymmdd.slice(4, 6) - 1, +yyyymmdd.slice(6, 8));
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

function shortCodec(c) {
  if (!c) return '';
  const lc = c.toLowerCase();
  if (lc.startsWith('avc1') || lc.startsWith('h264')) return 'H.264';
  if (lc.startsWith('av01')) return 'AV1';
  if (lc.startsWith('vp09') || lc.startsWith('vp9')) return 'VP9';
  if (lc.startsWith('hev') || lc.startsWith('hvc')) return 'HEVC';
  if (lc.startsWith('mp4a')) return 'AAC';
  if (lc.startsWith('opus')) return 'Opus';
  return c.split('.')[0];
}

let toastTimer;
function toast(msg, isError = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.toggle('error', isError);
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), isError ? 6000 : 3000);
}

function setBusy(btn, busy) {
  btn.disabled = busy;
  btn.classList.toggle('busy', busy);
}

// ---------------------------------------------------------------------------
// Server status
// ---------------------------------------------------------------------------
async function loadStatus() {
  try {
    state.status = await api('/api/status');
  } catch (e) {
    showBanner('Server not reachable', e.message);
    return;
  }
  const s = state.status;
  const box = $('#status');
  box.replaceChildren();

  const ver = document.createElement('button');
  ver.className = 'pill' + (s.ytdlp_age_days > 60 ? ' warn' : '');
  ver.textContent = `yt-dlp ${s.ytdlp_version}`;
  ver.title = s.ytdlp_age_days > 60
    ? `This yt-dlp is ${s.ytdlp_age_days} days old. YouTube changes often; click to update.`
    : 'Click to update yt-dlp';
  ver.addEventListener('click', updateYtdlp);
  box.append(ver);

  const ff = document.createElement('span');
  ff.className = 'pill' + (s.ffmpeg ? '' : ' bad');
  ff.textContent = s.ffmpeg ? 'ffmpeg' : 'no ffmpeg';
  ff.title = s.ffmpeg || 'ffmpeg not found: merging HD video, MP3 conversion and trimming are disabled.';
  box.append(ff);

  const js = document.createElement('span');
  js.className = 'pill' + (s.js_runtimes.length ? '' : ' warn');
  js.textContent = s.js_runtimes.length ? s.js_runtimes.join(', ') : 'no JS runtime';
  js.title = s.js_runtimes.length
    ? 'JavaScript runtime used to solve YouTube challenges'
    : 'No Deno or Node.js found. YouTube downloads may fail or be limited. Install Deno.';
  box.append(js);

  $('#download-dir').textContent = s.download_dir;
  $('#open-folder-btn').hidden = !s.local_only;

  const problems = [];
  if (!s.ffmpeg) problems.push('<b>ffmpeg</b> is not installed, so you only get pre-merged formats (often 360p) and no MP3 conversion.');
  if (!s.js_runtimes.length) problems.push('No JavaScript runtime (<b>Deno</b> or <b>Node.js</b>) was found. YouTube needs one, so downloads may fail.');
  if (s.ytdlp_age_days > 60) problems.push(`yt-dlp is ${s.ytdlp_age_days} days old. If YouTube downloads fail, click the version badge to update.`);
  if (problems.length) showBanner('Setup check', problems.join('<br>'), true);

  if (!s.ffmpeg) {
    $('#ffmpeg-note').hidden = false;
    for (const id of ['opt-metadata', 'opt-thumbnail', 'opt-sponsor', 'opt-start', 'opt-end']) {
      $('#' + id).disabled = true;
    }
    $('#trim-row').classList.add('disabled');
  }
}

function showBanner(title, body, html = false) {
  const b = $('#banner');
  b.replaceChildren();
  const t = document.createElement('strong');
  t.textContent = title;
  const p = document.createElement('div');
  if (html) p.innerHTML = body; else p.textContent = body; // html only for our own fixed strings
  b.append(t, p);
  b.hidden = false;
}

async function updateYtdlp() {
  if (!confirm('Update yt-dlp to the latest version now? This runs pip and takes a minute.')) return;
  toast('Updating yt-dlp…');
  try {
    const r = await api('/api/update-ytdlp', { method: 'POST', body: {} });
    showBanner('yt-dlp updated', r.message);
  } catch (e) {
    toast(e.message, true);
  }
}

// ---------------------------------------------------------------------------
// Fetching info
// ---------------------------------------------------------------------------
async function fetchInfo(playlist = false) {
  const url = $('#url').value.trim();
  if (!url) return;
  const btn = $('#fetch-btn');
  setBusy(btn, true);
  try {
    const info = await api('/api/info', { method: 'POST', body: { url, playlist } });
    state.info = info;
    renderInfo();
  } catch (e) {
    toast(e.message, true);
  } finally {
    setBusy(btn, false);
  }
}

function renderInfo() {
  const info = state.info;
  const card = $('#info-card');
  card.hidden = false;

  const thumb = $('#info-thumb');
  if (info.thumbnail) { thumb.src = info.thumbnail; thumb.hidden = false; } else { thumb.removeAttribute('src'); thumb.hidden = true; }
  $('#info-title').textContent = info.title || 'Untitled';

  const isPlaylist = info.type === 'playlist';
  $('#info-duration').textContent = isPlaylist ? `${info.count} videos` : (info.is_live ? 'LIVE' : formatDuration(info.duration));

  const meta = [];
  if (info.uploader) meta.push(info.uploader);
  if (!isPlaylist) {
    if (info.view_count != null) meta.push(`${formatCount(info.view_count)} views`);
    if (info.upload_date) meta.push(formatDate(info.upload_date));
    if (info.extractor && info.extractor !== 'Youtube') meta.push(info.extractor);
  }
  $('#info-meta').textContent = meta.join(' · ');

  // Playlist toggle
  const toggle = $('#playlist-toggle');
  toggle.hidden = !info.playlist_available;
  $('#playlist-check').checked = isPlaylist;
  $('#playlist-label').textContent = isPlaylist
    ? `Download the whole playlist (${info.count} videos)`
    : 'Download the whole playlist instead';

  // Quality chips
  const chips = $('#quality-chips');
  chips.replaceChildren();
  const heights = isPlaylist ? [2160, 1440, 1080, 720, 480, 360] : info.heights.filter(h => h >= 144);
  const options = [{ label: 'Best', value: null }];
  const seen = new Set();
  for (const h of heights) {
    const std = [4320, 2160, 1440, 1080, 720, 480, 360, 240, 144].find(x => h >= x) || h;
    if (seen.has(std)) continue;
    seen.add(std);
    options.push({ label: std >= 2160 ? `${std}p ${std === 2160 ? '4K' : '8K'}` : `${std}p`, value: std });
  }
  if (state.maxHeight && !options.some(o => o.value === state.maxHeight)) state.maxHeight = null;
  for (const o of options) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip' + (o.value === state.maxHeight ? ' active' : '');
    b.textContent = o.label;
    b.addEventListener('click', () => {
      state.maxHeight = o.value;
      $$('.chip', chips).forEach(c => c.classList.toggle('active', c === b));
      updateSummary();
    });
    chips.append(b);
  }

  // Custom formats only make sense for a single video
  $('#custom-tab').disabled = isPlaylist;
  if (isPlaylist && state.mode === 'custom') setMode('video');
  state.formatId = null;
  renderFormats();

  // Subtitles availability
  const subsHint = !isPlaylist && info.subtitles.length === 0 && !info.has_english_auto_subs;
  $('#subs-row').title = subsHint ? 'This video has no English subtitles listed.' : '';
  $('#trim-row').classList.toggle('disabled', isPlaylist || !state.status?.ffmpeg);

  updateSummary();
  card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function renderFormats() {
  const tbody = $('#format-rows');
  tbody.replaceChildren();
  const info = state.info;
  if (!info || info.type !== 'video') return;

  const rows = info.formats
    .filter(f => state.formatFilter === 'all'
      || (state.formatFilter === 'audio' ? f.kind === 'audio' : f.kind !== 'audio'))
    .slice()
    .reverse(); // yt-dlp lists worst → best; show best first

  for (const f of rows) {
    const tr = document.createElement('tr');
    tr.dataset.id = f.id;
    if (f.id === state.formatId) tr.classList.add('selected');
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'format';
    radio.checked = f.id === state.formatId;
    const kind = { av: 'video+audio', video: 'video only', audio: 'audio only' }[f.kind];
    const codecs = [shortCodec(f.vcodec), shortCodec(f.acodec)].filter(Boolean).join(' + ');
    const br = f.tbr ? `${Math.round(f.tbr)}k` : (f.abr ? `${Math.round(f.abr)}k` : '');
    const size = f.filesize ? (f.size_is_estimate ? '≈' : '') + formatBytes(f.filesize) : '';
    const res = f.kind === 'audio' ? (f.asr ? `${Math.round(f.asr / 1000)} kHz` : '') : (f.resolution || '');
    const note = [f.note, f.dynamic_range && f.dynamic_range !== 'SDR' ? f.dynamic_range : '', f.language,
      f.protocol && f.protocol.includes('m3u8') ? 'HLS' : ''].filter(Boolean).join(', ');
    const cells = [radio, f.id, kind, res, f.fps || '', codecs, br, size, note];
    for (const c of cells) {
      const td = document.createElement('td');
      if (c instanceof Node) td.append(c); else td.textContent = c;
      tr.append(td);
    }
    tr.addEventListener('click', () => {
      state.formatId = f.id;
      $$('tr', tbody).forEach(r => {
        r.classList.toggle('selected', r === tr);
        $('input', r).checked = r === tr;
      });
      updateSummary();
    });
    tbody.append(tr);
  }
}

// ---------------------------------------------------------------------------
// Options
// ---------------------------------------------------------------------------
function setMode(mode) {
  state.mode = mode;
  $$('.tab').forEach(t => {
    const on = t.dataset.mode === mode;
    t.classList.toggle('active', on);
    t.setAttribute('aria-selected', on);
  });
  $$('.panel').forEach(p => { p.hidden = p.dataset.panel !== mode; });
  $('#subs-row').classList.toggle('disabled', mode === 'audio');
  updateSummary();
}

function selectedFormat() {
  return state.info?.formats?.find(f => f.id === state.formatId);
}

function updateSummary() {
  const el = $('#choice-summary');
  const info = state.info;
  if (!info) { el.textContent = ''; return; }
  const playlist = $('#playlist-check').checked && info.playlist_available;
  let text = '';
  if (state.mode === 'video') {
    const q = state.maxHeight ? `up to ${state.maxHeight}p` : 'best quality';
    const compat = $('input[name=compat]:checked').value === 'mp4' ? 'MP4 (H.264)' : 'best codecs';
    text = `Video, ${q}, ${compat}`;
    if (state.maxHeight > 1080 && compat.startsWith('MP4')) {
      text += '. Note: H.264 usually tops out at 1080p, pick “Best quality” for more.';
    }
  } else if (state.mode === 'audio') {
    const f = state.audioFormat;
    text = f === 'best' ? 'Audio in its original format' : `Audio as ${f.toUpperCase()}`;
    if (f === 'mp3') {
      const q = $('#mp3-quality').value;
      text += q === '0' ? ' (V0)' : ` (${q} kbps)`;
    }
  } else {
    const f = selectedFormat();
    text = f ? `Format ${f.id}` + (f.kind === 'video' && $('#add-audio').checked ? ' + best audio' : '') : 'Pick a row in the table';
  }
  if (playlist) text = `Whole playlist · ${text}`;
  el.textContent = text;
  $('#download-btn').disabled = state.mode === 'custom' && !state.formatId;
}

function buildRequest() {
  const info = state.info;
  const playlist = $('#playlist-check').checked && info.playlist_available;
  const f = selectedFormat();
  return {
    url: playlist ? info.url : (info.webpage_url || info.url),
    title: info.title,
    thumbnail: info.thumbnail,
    playlist,
    mode: state.mode,
    video: { max_height: state.maxHeight, compat: $('input[name=compat]:checked').value },
    audio: { format: state.audioFormat, quality: $('#mp3-quality').value },
    custom: { format_id: state.formatId, add_audio: !!(f && f.kind === 'video' && $('#add-audio').checked) },
    extras: {
      embed_metadata: $('#opt-metadata').checked,
      embed_thumbnail: $('#opt-thumbnail').checked,
      subtitles: $('#opt-subs').checked,
      sub_langs: $('#opt-sub-langs').value.trim(),
      sponsorblock: $('#opt-sponsor').checked,
      trim_start: playlist ? '' : $('#opt-start').value.trim(),
      trim_end: playlist ? '' : $('#opt-end').value.trim(),
    },
  };
}

async function startDownload() {
  if (!state.info) return;
  const btn = $('#download-btn');
  setBusy(btn, true);
  try {
    await api('/api/download', { method: 'POST', body: buildRequest() });
    toast('Download started');
    await refreshJobs();
    $('#jobs-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) {
    toast(e.message, true);
  } finally {
    setBusy(btn, false);
    updateSummary();
  }
}

// ---------------------------------------------------------------------------
// Jobs
// ---------------------------------------------------------------------------
async function refreshJobs() {
  let jobs;
  try {
    jobs = await api('/api/jobs');
  } catch {
    schedulePoll(5000);
    return;
  }
  renderJobs(jobs);
  const active = jobs.some(j => ['queued', 'downloading', 'processing'].includes(j.status));
  schedulePoll(active ? 800 : 0);
  updateTitle(jobs);
}

function schedulePoll(ms) {
  clearTimeout(state.pollTimer);
  state.pollTimer = ms ? setTimeout(refreshJobs, ms) : null;
}

function updateTitle(jobs) {
  const running = jobs.filter(j => j.status === 'downloading' || j.status === 'processing');
  if (running.length === 1 && running[0].percent != null) {
    document.title = `(${Math.floor(running[0].percent)}%) yt-dlp Web`;
  } else if (running.length > 1) {
    document.title = `(${running.length} downloading) yt-dlp Web`;
  } else {
    document.title = 'yt-dlp Web';
  }
}

function renderJobs(jobs) {
  const list = $('#jobs');
  $('#jobs-empty').hidden = jobs.length > 0;
  const tpl = $('#job-template');
  const existing = new Map($$('.job', list).map(el => [el.dataset.id, el]));

  jobs.forEach((job, i) => {
    let el = existing.get(job.id);
    if (!el) {
      el = tpl.content.firstElementChild.cloneNode(true);
      el.dataset.id = job.id;
      $('.job-thumb', el).addEventListener('error', e => e.target.classList.add('broken'));
    }
    existing.delete(job.id);
    fillJob(el, job);
    if (list.children[i] !== el) list.insertBefore(el, list.children[i] || null);

    const prev = state.knownStatuses[job.id];
    if (prev && prev !== job.status) {
      if (job.status === 'finished') toast(`Finished: ${job.title}`);
      if (job.status === 'error') toast(`Failed: ${job.title}`, true);
    }
    state.knownStatuses[job.id] = job.status;
  });
  for (const el of existing.values()) el.remove();
}

function fillJob(el, job) {
  el.className = `job ${job.status}`;
  const thumb = $('.job-thumb', el);
  if (job.thumbnail && thumb.getAttribute('src') !== job.thumbnail) thumb.src = job.thumbnail;
  $('.job-title', el).textContent = job.title;
  $('.job-title', el).title = job.title;
  $('.job-label', el).textContent = job.label;

  const active = ['queued', 'downloading', 'processing'].includes(job.status);
  const indeterminate = (job.status === 'processing') || (job.status === 'downloading' && job.percent == null);
  el.classList.toggle('indeterminate', indeterminate);
  const pct = job.status === 'finished' ? 100 : (job.percent ?? 0);
  $('.bar-fill', el).style.width = `${pct}%`;

  // Stats line
  const parts = [];
  if (job.item_count) parts.push(`Item ${job.item_index ?? '?'} of ${job.item_count}`);
  parts.push(job.stage);
  if (job.status === 'downloading') {
    if (job.percent != null) parts.push(`${job.percent.toFixed(1)}%`);
    if (job.total_bytes) parts.push(`${formatBytes(job.downloaded_bytes)} of ${formatBytes(job.total_bytes)}`);
    else if (job.downloaded_bytes) parts.push(formatBytes(job.downloaded_bytes));
    if (job.speed) parts.push(`${formatBytes(job.speed)}/s`);
    if (job.eta != null) parts.push(`${formatDuration(job.eta)} left`);
  }
  if (job.status === 'finished' && job.files.length) {
    const total = job.files.reduce((a, f) => a + (f.size || 0), 0);
    parts.push(job.files.length > 1 ? `${job.files.length} files, ${formatBytes(total)}` : formatBytes(total));
  }
  $('.job-stats', el).textContent = parts.filter(Boolean).join(' · ');
  $('.job-error', el).textContent = job.error || '';

  // Warnings
  const w = $('.job-warnings', el);
  w.hidden = !job.warnings.length;
  if (job.warnings.length) {
    $('summary', w).textContent = `${job.warnings.length} warning${job.warnings.length > 1 ? 's' : ''}`;
    const ul = $('ul', w);
    if (ul.children.length !== job.warnings.length) {
      ul.replaceChildren(...job.warnings.map(t => { const li = document.createElement('li'); li.textContent = t; return li; }));
    }
  }

  // Files
  const files = $('.job-files', el);
  const sig = job.files.map(f => f.name).join('|');
  if (files.dataset.sig !== sig) {
    files.dataset.sig = sig;
    files.replaceChildren(...job.files.map(f => {
      const a = document.createElement('a');
      a.href = `/api/jobs/${job.id}/files/${f.index}`;
      a.textContent = `⬇ ${f.name}`;
      a.title = `Save ${f.name} (${formatBytes(f.size)}) through your browser. It is also in the downloads folder.`;
      a.setAttribute('download', f.name);
      return a;
    }));
  }

  // Actions
  const actions = $('.job-actions', el);
  const sigA = job.status;
  if (actions.dataset.sig !== sigA) {
    actions.dataset.sig = sigA;
    actions.replaceChildren();
    const add = (label, fn) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn ghost small';
      b.textContent = label;
      b.addEventListener('click', async () => {
        b.disabled = true;
        try { await fn(); } catch (e) { toast(e.message, true); }
        refreshJobs();
      });
      actions.append(b);
    };
    if (active) add('Cancel', () => api(`/api/jobs/${job.id}/cancel`, { method: 'POST', body: {} }));
    if (job.status === 'error' || job.status === 'cancelled') add('Retry', () => api(`/api/jobs/${job.id}/retry`, { method: 'POST', body: {} }));
    if (!active) add('Remove', () => api(`/api/jobs/${job.id}`, { method: 'DELETE' }));
  }
}

// ---------------------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------------------
function init() {
  $('#url-form').addEventListener('submit', e => { e.preventDefault(); fetchInfo(false); });

  $('#paste-btn').addEventListener('click', async () => {
    try {
      const text = (await navigator.clipboard.readText()).trim();
      if (!text) return toast('The clipboard is empty');
      $('#url').value = text;
      fetchInfo(false);
    } catch {
      toast('Your browser blocked clipboard access. Paste with Ctrl+V / ⌘V instead.', true);
    }
  });

  // Fetch automatically when a link is pasted into the box.
  $('#url').addEventListener('paste', () => setTimeout(() => {
    if (/^https?:\/\//i.test($('#url').value.trim())) fetchInfo(false);
  }, 0));

  $$('.tab').forEach(t => t.addEventListener('click', () => !t.disabled && setMode(t.dataset.mode)));

  $$('#audio-chips .chip').forEach(c => c.addEventListener('click', () => {
    state.audioFormat = c.dataset.value;
    $$('#audio-chips .chip').forEach(x => x.classList.toggle('active', x === c));
    $('#mp3-quality-field').hidden = state.audioFormat !== 'mp3';
    updateSummary();
  }));

  $$('#format-filter .chip').forEach(c => c.addEventListener('click', () => {
    state.formatFilter = c.dataset.value;
    $$('#format-filter .chip').forEach(x => x.classList.toggle('active', x === c));
    renderFormats();
  }));

  $$('input[name=compat]').forEach(r => r.addEventListener('change', updateSummary));
  $('#mp3-quality').addEventListener('change', updateSummary);
  $('#add-audio').addEventListener('change', updateSummary);

  $('#playlist-check').addEventListener('change', e => {
    const info = state.info;
    if (!info) return;
    // A watch?v=…&list=… link was read as a single video; read the playlist now (and vice versa).
    if (e.target.checked && info.type !== 'playlist') fetchInfo(true);
    else if (!e.target.checked && info.type === 'playlist' && /[?&]v=/.test(info.url)) fetchInfo(false);
    else updateSummary();
  });

  $('#download-btn').addEventListener('click', startDownload);

  $('#clear-btn').addEventListener('click', async () => {
    await api('/api/jobs/clear', { method: 'POST', body: {} }).catch(e => toast(e.message, true));
    refreshJobs();
  });
  $('#open-folder-btn').addEventListener('click', () =>
    api('/api/open-folder', { method: 'POST', body: {} }).catch(e => toast(e.message, true)));

  // Drag and drop a link onto the page
  document.addEventListener('dragover', e => { e.preventDefault(); document.body.classList.add('dragging'); });
  document.addEventListener('dragleave', e => { if (!e.relatedTarget) document.body.classList.remove('dragging'); });
  document.addEventListener('drop', e => {
    e.preventDefault();
    document.body.classList.remove('dragging');
    const text = (e.dataTransfer.getData('text/uri-list') || e.dataTransfer.getData('text/plain') || '').split('\n')[0].trim();
    if (/^https?:\/\//i.test(text)) { $('#url').value = text; fetchInfo(false); }
  });

  // Support ?url=… so you can make a bookmarklet that sends the current page here.
  const preset = new URLSearchParams(location.search).get('url');
  if (preset) { $('#url').value = preset; fetchInfo(false); }

  loadStatus();
  refreshJobs();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshJobs(); });
}

init();
