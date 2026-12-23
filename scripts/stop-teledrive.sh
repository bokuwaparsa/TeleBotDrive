#!/usr/bin/env bash
# TeleBotDrive - stop the drive mount and the server (Linux/macOS).
# Stops ONLY the rclone process mounting the telebotdrive remote and the
# 'telebotdrive serve' process - never unrelated tasks.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

DATA_DIR="${TELEBOTDRIVE_DATA_DIR:-$HOME/.telebotdrive}"
if [ -f "$REPO_ROOT/.env" ]; then
  v="$(grep -E '^\s*TELEBOTDRIVE_DATA_DIR\s*=' "$REPO_ROOT/.env" | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
  [ -n "$v" ] && DATA_DIR="$v"
fi
DATA_DIR="${DATA_DIR/#\~/$HOME}"

MOUNTPOINT="$HOME/TeleBotDrive"
if [ -f "$DATA_DIR/last-mountpoint" ]; then
  MOUNTPOINT="$(tr -d '[:space:]' < "$DATA_DIR/last-mountpoint")"
fi
[ -f "$REPO_ROOT/.env" ] && {
  v="$(grep -E '^\s*TELEBOTDRIVE_MOUNTPOINT\s*=' "$REPO_ROOT/.env" | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
  [ -n "$v" ] && MOUNTPOINT="${v/#\~/$HOME}"
}

say()  { printf '%s\n' "$*"; }

say "Stopping the TeleBotDrive mount at $MOUNTPOINT ..."
pkill -f "rclone mount telebotdrive:" 2>/dev/null || true
if command -v fusermount3 >/dev/null 2>&1; then
  fusermount3 -u "$MOUNTPOINT" 2>/dev/null || true
elif command -v fusermount >/dev/null 2>&1; then
  fusermount -u "$MOUNTPOINT" 2>/dev/null || true
else
  sudo umount "$MOUNTPOINT" 2>/dev/null || sudo umount -l "$MOUNTPOINT" 2>/dev/null || true
fi

say "Stopping the TeleBotDrive server ..."
# kill the python server started by start-teledrive.sh / systemd:
# match on the module invocation, never on all python processes
pkill -f "python.* -m telebotdrive serve" 2>/dev/null || true
pkill -f "python3 -m telebotdrive serve" 2>/dev/null || true
if [ -f "$DATA_DIR/serve.pid" ]; then
  kill "$(cat "$DATA_DIR/serve.pid")" 2>/dev/null || true
  rm -f "$DATA_DIR/serve.pid"
fi

sleep 2
if mountpoint -q "$MOUNTPOINT" 2>/dev/null; then
  say "Note: $MOUNTPOINT is still mounted - it may take a moment to detach."
else
  say "Mount removed."
fi
say "TeleBotDrive stopped."
