#!/bin/bash
# Installs the AmbiHub live streamer as its own macOS login service, apart from
# the dashboard, so a dashboard restart never cuts a stream. It waits quietly
# until a stream is started on the Live page.
#   Install / update:  bash scripts/install_live.sh   (interrupts a running stream for about a minute)
#   Remove:            bash scripts/install_live.sh --remove
set -euo pipefail

LABEL="com.ambihub.live"
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
SUPPORT="$HOME/Library/Application Support/AmbiHub"
LOGDIR="$HOME/Library/Logs/AmbiHub"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
RUNNER="$SUPPORT/live.sh"

if [ "${1:-}" = "--remove" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "AmbiHub live service removed."
  exit 0
fi

mkdir -p "$SUPPORT" "$LOGDIR" "$HOME/Library/LaunchAgents"
cat > "$RUNNER" <<EOF
#!/bin/bash
# Written by $PROJECT/scripts/install_live.sh. Edit that, not this.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
PROJECT="$PROJECT"
for i in \$(seq 1 120); do
  [ -x "\$PROJECT/.venv/bin/python" ] && break
  sleep 5
done
[ -x "\$PROJECT/.venv/bin/python" ] || { echo "\$(date) project drive not mounted"; exit 1; }
cd "\$PROJECT"
exec "\$PROJECT/.venv/bin/python" dashboard/live_stream.py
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
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ExitTimeOut</key><integer>25</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$LOGDIR/live.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/live.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
for i in $(seq 1 30); do launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || break; sleep 1; done
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "AmbiHub live service installed ($LABEL). Log: $LOGDIR/live.log"
