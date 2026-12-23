#!/usr/bin/env bash
# TeleBotDrive - start the server and mount the drive (Linux/macOS).
# Daily-use entry point, also used by auto-start. Safe to run repeatedly:
# if the server and the mount are already up, it just reports status.
#
# Usage:
#   scripts/start-teledrive.sh [--no-mount]
#
# Settings are read from <repo>/.env (host, port, proxy, data dir).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

NO_MOUNT="no"
for arg in "$@"; do
  case "$arg" in
    --no-mount) NO_MOUNT="yes" ;;
    -h|--help)  grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 1 ;;
  esac
done

say()  { printf '%s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

HOST="$(grep -E '^\s*TELEBOTDRIVE_WEBDAV_HOST\s*=' "$REPO_ROOT/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
HOST="${HOST:-127.0.0.1}"
PORT="$(grep -E '^\s*TELEBOTDRIVE_WEBDAV_PORT\s*=' "$REPO_ROOT/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
PORT="${PORT:-8764}"
PROXY="$(grep -E '^\s*TELEBOTDRIVE_PROXY\s*=' "$REPO_ROOT/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
PROXY="${PROXY// /}"
DATA_DIR="$(grep -E '^\s*TELEBOTDRIVE_DATA_DIR\s*=' "$REPO_ROOT/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
DATA_DIR="${DATA_DIR:-$HOME/.telebotdrive}"
MOUNTPOINT="$(grep -E '^\s*TELEBOTDRIVE_MOUNTPOINT\s*=' "$REPO_ROOT/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
MOUNTPOINT="${MOUNTPOINT:-$HOME/TeleBotDrive}"
mkdir -p "$DATA_DIR"

VPY="$REPO_ROOT/.venv/bin/python"
[ -x "$VPY" ] || VPY="$(command -v python3)"

# --- 0/5 wait for the VPN proxy when one is configured ------------------------
if [ -n "$PROXY" ]; then
  PROXY_HOST="$(printf '%s' "$PROXY" | sed -E 's|^https?://||; s|:[0-9]+.*$||; s|/$||')"
  PROXY_PORT="$(printf '%s' "$PROXY" | sed -nE 's|^.*:([0-9]+)(/.*)?$|\1|p')"
  PROXY_HOST="${PROXY_HOST:-127.0.0.1}"
  if [ -n "$PROXY_PORT" ]; then
    say "Waiting for the VPN/proxy on port $PROXY_PORT (set in TELEBOTDRIVE_PROXY) ..."
    TRIES=0
    until (exec 3<>"/dev/tcp/${PROXY_HOST}/${PROXY_PORT}") 2>/dev/null; do
      TRIES=$((TRIES + 1))
      if [ "$TRIES" -ge 90 ]; then
        fail "the proxy on port $PROXY_PORT is not running - start your VPN first, then retry"
      fi
      sleep 1
    done
    exec 3>&- 3<&- 2>/dev/null || true
    say "      proxy is up."
  fi
fi

# --- 1/5 server already running? ---------------------------------------------
if (exec 3<>"/dev/tcp/${HOST}/${PORT}") 2>/dev/null; then
  exec 3>&- 3<&- 2>/dev/null || true
  say "TeleBotDrive server already running on port $PORT."
else
  say "Starting TeleBotDrive server (background, log: $DATA_DIR/serve.out) ..."
  nohup "$VPY" -m telebotdrive serve >> "$DATA_DIR/serve.out" 2>&1 &
  echo $! > "$DATA_DIR/serve.pid"
  TRIES=0
  until (exec 3<>"/dev/tcp/${HOST}/${PORT}") 2>/dev/null; do
    TRIES=$((TRIES + 1))
    if [ "$TRIES" -ge 60 ]; then
      fail "server did not start within 60 s - see $DATA_DIR/serve.out and $DATA_DIR/debug.log"
    fi
    sleep 1
  done
  exec 3>&- 3<&- 2>/dev/null || true
  say "      server is up on port $PORT."
fi

if [ "$NO_MOUNT" = "yes" ]; then
  say "Server-only mode: drive not mounted (--no-mount)."
  say "Mount later with:  scripts/mount_linux.sh"
  exit 0
fi

# --- 2/5 mount tool present? ---------------------------------------------------
if command -v rclone >/dev/null 2>&1 && [ -e /dev/fuse ]; then
  say "[2/5] rclone + FUSE found."
else
  if ! command -v rclone >/dev/null 2>&1; then
    say "[FIX] rclone is not installed. Install it first:"
    say "  apt: sudo apt-get install -y rclone fuse3"
    say "  dnf: sudo dnf install -y rclone fuse3"
    say "  or:  curl https://rclone.org/install.sh | sudo bash"
    exit 1
  fi
  if [ ! -e /dev/fuse ]; then
    say "[FIX] /dev/fuse is missing (FUSE not available in this environment)."
    say "      Install fuse3 (apt/dnf/pacman) or run inside a normal machine/VM."
    exit 1
  fi
fi

# --- 3/5 session token ----------------------------------------------------------
TOKEN_FILE="$DATA_DIR/session-token"
if [ ! -s "$TOKEN_FILE" ]; then
  "$VPY" -m telebotdrive token >/dev/null 2>&1 || true
fi
[ -s "$TOKEN_FILE" ] || fail "no session token - run: $VPY -m telebotdrive token"
TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"

# --- 4/5 mount -------------------------------------------------------------------
if mountpoint -q "$MOUNTPOINT" 2>/dev/null; then
  say "TeleBotDrive is already mounted at $MOUNTPOINT."
else
  say "[4/5] Mounting $MOUNTPOINT via rclone+FUSE (log: $DATA_DIR/rclone.log) ..."
  rclone config create telebotdrive webdav \
    url "http://${HOST}:${PORT}/dav" vendor other user telebotdrive \
    pass "$(rclone obscure "$TOKEN")" >/dev/null \
    || fail "rclone config create failed"
  mkdir -p "$MOUNTPOINT"
  rclone mount telebotdrive: "$MOUNTPOINT" \
    --vfs-cache-mode writes --dir-cache-time 5s \
    --log-file "$DATA_DIR/rclone.log" --log-level INFO --daemon \
    || fail "rclone mount failed - see $DATA_DIR/rclone.log"
  TRIES=0
  until mountpoint -q "$MOUNTPOINT" 2>/dev/null; do
    TRIES=$((TRIES + 1))
    if [ "$TRIES" -ge 30 ]; then
      fail "mount did not appear within ~30 s - see $DATA_DIR/rclone.log"
    fi
    sleep 0.5
  done
fi

# --- 5/5 verify -------------------------------------------------------------------
if printf 'tbd' > "$MOUNTPOINT/.tbd-mount-test" 2>/dev/null \
   && [ "$(cat "$MOUNTPOINT/.tbd-mount-test")" = "tbd" ]; then
  rm -f "$MOUNTPOINT/.tbd-mount-test"
  # remember the mountpoint so stop-teledrive.sh / mount_linux.sh
  # --unmount target the right folder (guide 2.5)
  printf '%s\n' "$MOUNTPOINT" > "$DATA_DIR/last-mountpoint"
  say "TeleDrive is ready at $MOUNTPOINT."
  say "Stop it with:  scripts/stop-teledrive.sh"
else
  rm -f "$MOUNTPOINT/.tbd-mount-test"
  fail "mountpoint $MOUNTPOINT did not pass the write/read test - see $DATA_DIR/rclone.log"
fi
