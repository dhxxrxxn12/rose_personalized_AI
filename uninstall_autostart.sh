#!/bin/bash
# Stops Rose from starting automatically.
LABEL="com.rose.assistant"
WORKER_LABEL="com.rose.worker"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootout "gui/$(id -u)/$WORKER_LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
rm -f "$HOME/Library/LaunchAgents/$WORKER_LABEL.plist"
echo "Rose and the background worker will no longer start automatically."
