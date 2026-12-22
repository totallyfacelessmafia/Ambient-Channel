#!/bin/bash
# Installs AmbiHub as a macOS login service (launchd), so it starts on its own
# after a reboot and is restarted if it crashes or quits.
#   Install / update:  bash scripts/install_autostart.sh
#   Remove:            bash scripts/install_autostart.sh --remove
#
# Why: in Nov 2026 the Mac rebooted, AmbiHub (started by hand) never came
# back, and ten uploads were missed with no warning.
#
# The runner lives on the internal disk because the project is on an external
# drive that may mount after login: it waits for the drive, then starts the
# app under caffeinate so the Mac does not idle-sleep mid-render.
set -euo pipefail

LABEL="com.ambihub.dashboard"
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
SUPPORT="$HOME/Library/Application Support/AmbiHub"
LOGDIR="$HOME/Library/Logs/AmbiHub"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
RUNNER="$SUPPORT/run.sh"
PORT="${PORT:-5057}"

if [ "${1:-}" = "--remove" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "AmbiHub auto-start removed. Start it by hand with AmbiHub.command."
  exit 0
fi

mkdir -p "$SUPPORT" "$LOGDIR" "$HOME/Library/LaunchAgents"

cat > "$RUNNER" <<EOF
#!/bin/bash
# Written by $PROJECT/scripts/install_autostart.sh. Edit that, not this.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PORT="$PORT"
PROJECT="$PROJECT"
# Wait for the external drive (up to 10 minutes), then let launchd retry.
for i in \$(seq 1 120); do
  [ -x "\$PROJECT/.venv/bin/python" ] && break
  sleep 5
done
[ -x "\$PROJECT/.venv/bin/python" ] || { echo "\$(date) project drive not mounted"; exit 1; }
# Already running (for example started with AmbiHub.command): wait, do not start twice.
while lsof -nP -iTCP:"\$PORT" -sTCP:LISTEN >/dev/null 2>&1; do sleep 60; done
cd "\$PROJECT"
echo "\$(date) starting AmbiHub on port \$PORT"
exec /usr/bin/caffeinate -i "\$PROJECT/.venv/bin/python" dashboard/app.py
EOF
chmod +x "$RUNNER"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$RUNNER</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$LOGDIR/ambihub.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/ambihub.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "AmbiHub auto-start installed ($LABEL). Log: $LOGDIR/ambihub.log"
