#!/bin/bash
# Makes Rose start automatically when you log in to your Mac.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.rose.assistant"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
WORKER_LABEL="com.rose.worker"
WORKER_PLIST="$HOME/Library/LaunchAgents/$WORKER_LABEL.plist"

if [ ! -x "$DIR/venv/bin/python" ] || [ ! -f "$DIR/app.py" ] || [ ! -f "$DIR/worker.py" ] || [ ! -f "$DIR/start_rose.sh" ]; then
  echo "Run this from your jarvis-ai folder (it needs venv, app.py, worker.py and start_rose.sh)."
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DIR/start_rose.sh</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$DIR/rose.log</string>
  <key>StandardErrorPath</key><string>$DIR/rose.log</string>
</dict>
</plist>
PLISTEOF

cat > "$WORKER_PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$WORKER_LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$DIR/venv/bin/python</string><string>-u</string><string>$DIR/worker.py</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$DIR/worker.log</string>
  <key>StandardErrorPath</key><string>$DIR/worker.log</string>
</dict>
</plist>
PLISTEOF

# Rose uses port 8765, so AirPlay sharing on 5000 can no longer intercept her.
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootout "gui/$(id -u)/$WORKER_LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl bootstrap "gui/$(id -u)" "$WORKER_PLIST"
echo "Done. Rose and the background worker now start whenever you log in. Logs: $DIR/rose.log and $DIR/worker.log"
