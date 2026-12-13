#!/usr/bin/env bash
# Start yt-dlp Web on macOS or Linux. The first run creates a virtual
# environment in .venv and installs the Python packages.
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "Python 3 was not found. Install it first (macOS: brew install python)." >&2
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "Creating virtual environment..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip >/dev/null
fi

# Install or update packages when requirements.txt changes.
if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  echo "Installing packages..."
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/.installed
fi

command -v ffmpeg >/dev/null 2>&1 || echo "Note: ffmpeg not found. Install it for HD video and MP3 (macOS: brew install ffmpeg)."
command -v deno >/dev/null 2>&1 || command -v node >/dev/null 2>&1 || \
  echo "Note: no JavaScript runtime found. YouTube needs one (macOS: brew install deno)."

exec .venv/bin/python app.py "$@"
