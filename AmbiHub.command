#!/bin/bash
# AmbiHub launcher for macOS. Double-click this file in Finder.
#
# Starts the dashboard and its autopilot scheduler, then opens it in your
# browser. Leave the window open: the schedule only runs while this does.
# Closing the window (or Ctrl+C) stops AmbiHub.
#
# Port 5057, because macOS keeps port 5000 for AirPlay Receiver.
# caffeinate keeps the Mac from going to sleep on its own while AmbiHub is
# running, so scheduled videos are made on time. Closing the lid still sleeps.

cd "$(dirname "$0")" || exit 1
PORT="${PORT:-5057}"
URL="http://localhost:$PORT"

if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "AmbiHub is already running at $URL"
  open "$URL"
  exit 0
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "The Python environment (.venv) is missing. Set it up first: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  read -r -p "Press Return to close."
  exit 1
fi

echo "Starting AmbiHub at $URL  (close this window to stop it)"
(sleep 3 && open "$URL") &
export PORT
exec caffeinate -i .venv/bin/python dashboard/app.py
