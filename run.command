#!/usr/bin/env bash
# Double-click (Mac: run.command) or run `./run.sh` (Linux) to start PrintBridge.
# First run sets up a virtual environment and installs dependencies — that
# takes a minute. Every run after that starts in a couple of seconds.

set -e
cd "$(dirname "$0")"

if [ ! -d "venv" ]; then
  echo "Setting up PrintBridge for the first time..."
  PYTHON_BIN=$(command -v python3 || command -v python)
  if [ -z "$PYTHON_BIN" ]; then
    echo "Python 3 is not installed. Install it from https://python.org and run this again."
    read -p "Press Enter to close..."
    exit 1
  fi
  "$PYTHON_BIN" -m venv venv
fi

source venv/bin/activate
pip install -q -r requirements.txt
python scripts/get_7zip.py || echo "7-Zip could not be downloaded; only .zip driver packages will work."

echo ""
echo "Starting PrintBridge..."
echo "On this machine:      http://127.0.0.1:8000/"
echo "From other devices:   http://$(hostname -I 2>/dev/null | awk '{print $1}' || ipconfig getifaddr en0 2>/dev/null || echo '<this-machine-ip>'):8000/"
echo "Press Ctrl+C to stop the server."
echo ""

# Open the browser a couple seconds after launch, once the server is up.
( sleep 2 && ( open http://127.0.0.1:8000/ 2>/dev/null || xdg-open http://127.0.0.1:8000/ 2>/dev/null || true ) ) &

uvicorn app.main:app --host 0.0.0.0 --port 8000
