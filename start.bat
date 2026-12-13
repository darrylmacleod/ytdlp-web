@echo off
rem Start yt-dlp Web on Windows. The first run creates a virtual environment
rem in .venv and installs the Python packages.
cd /d "%~dp0"

where py >nul 2>nul && (set PY=py -3) || (set PY=python)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  %PY% -m venv .venv || (echo Python 3 was not found. Install it from python.org first. & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (pause & exit /b 1)
)

where ffmpeg >nul 2>nul || echo Note: ffmpeg not found. Install it for HD video and MP3:  winget install Gyan.FFmpeg
where deno >nul 2>nul || where node >nul 2>nul || echo Note: no JavaScript runtime found. YouTube needs one:  winget install DenoLand.Deno

".venv\Scripts\python.exe" app.py
pause
