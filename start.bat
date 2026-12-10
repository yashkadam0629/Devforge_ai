@echo off
REM DevForge AI - one-click start for Windows. Double-click this file, or run it from this folder.
cd /d "%~dp0"

where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>nul
if errorlevel 1 (
  echo DevForge AI needs Python 3.11 or newer. Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^) and run this again.
  pause
  exit /b 1
)

if not exist .venv (
  echo Creating virtual environment...
  %PY% -m venv .venv || (echo Could not create the virtual environment. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat

if not exist .venv\installed.ok (
  echo Installing dependencies ^(first run only, a few minutes^)...
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt || (echo Installing dependencies failed - see the messages above. & pause & exit /b 1)
  echo ok> .venv\installed.ok
)

python scripts\setup.py || (pause & exit /b 1)

echo.
echo Starting DevForge AI on http://127.0.0.1:8000  ^(keep this window open; press Ctrl+C to stop^)
start "" http://127.0.0.1:8000
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
