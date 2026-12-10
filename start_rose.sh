#!/bin/bash
# Starts Rose's server and opens her page once per boot.
ROSE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROSE_DIR"
ROSE_PORT="${ROSE_PORT:-8765}"
ROSE_URL="http://127.0.0.1:$ROSE_PORT"

./venv/bin/python -u app.py &
PID=$!

for i in $(seq 1 40); do
  curl -s -o /dev/null "$ROSE_URL" && break
  sleep 1
done

BOOT=$(sysctl -n kern.boottime | awk '{print $4}' | tr -d ,)
if [ "$(cat /tmp/rose_boot 2>/dev/null)" != "$BOOT" ]; then
  open "$ROSE_URL"
  echo "$BOOT" > /tmp/rose_boot
fi

wait $PID
