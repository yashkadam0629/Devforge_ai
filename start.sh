#!/usr/bin/env sh
# DevForge AI - one-command start for macOS/Linux:  sh start.sh
set -e
cd "$(dirname "$0")"
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || { echo "DevForge AI needs Python 3.11+"; exit 1; }
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
[ -f .venv/installed.ok ] || { pip install -r requirements.txt && touch .venv/installed.ok; }
python scripts/setup.py
echo "Starting DevForge AI on http://127.0.0.1:8000 (Ctrl+C to stop)"
exec python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
