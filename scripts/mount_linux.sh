#!/usr/bin/env bash
# TeleBotDrive mount helper for Linux (and macOS via rclone).
#
# Usage:
#   ./mount_linux.sh                      # mount ~/TeleBotDrive via davfs2
#   ./mount_linux.sh /mnt/tbd             # custom mountpoint
#   ./mount_linux.sh --rclone             # use rclone + FUSE instead
#   ./mount_linux.sh --unmount            # unmount
#   ./mount_linux.sh --token-only         # print the session token
#
# Env overrides:
#   TELEBOTDRIVE_URL      (default http://127.0.0.1:8764/dav)
#   TELEBOTDRIVE_PORT     (default 8764)
#   TELEBOTDRIVE_WEBDAV_TOKEN (else read from ~/.telebotdrive/session-token)
#   TELEBOTDRIVE_MOUNTPOINT   (default ~/TeleBotDrive)

set -euo pipefail

PORT="${TELEBOTDRIVE_PORT:-8764}"
URL="${TELEBOTDRIVE_URL:-http://127.0.0.1:${PORT}/dav}"
MOUNTPOINT="${TELEBOTDRIVE_MOUNTPOINT:-$HOME/TeleBotDrive}"
TOKEN_FILE="$HOME/.telebotdrive/session-token"
DAV_USER="telebotdrive"
METHOD="davfs2"
ACTION="mount"
CUSTOM_MP=""

for arg in "$@"; do
  case "$arg" in
    --rclone)    METHOD="rclone" ;;
    --davfs2)    METHOD="davfs2" ;;
    --unmount)   ACTION="unmount" ;;
    --token-only) ACTION="token" ;;
    -h|--help)
      grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)           CUSTOM_MP="$arg" ;;
  esac
done

if [ -n "$CUSTOM_MP" ]; then
  MOUNTPOINT="$CUSTOM_MP"
fi

token() {
  if [ -n "${TELEBOTDRIVE_WEBDAV_TOKEN:-}" ]; then
    printf '%s' "$TELEBOTDRIVE_WEBDAV_TOKEN"
  elif [ -f "$TOKEN_FILE" ]; then
    tr -d '[:space:]' < "$TOKEN_FILE"
  else
    echo "ERROR: no session token (run 'telebotdrive token' or set TELEBOTDRIVE_WEBDAV_TOKEN)" >&2
    exit 1
  fi
}

install_davfs2() {
  if command -v mount.davfs >/dev/null 2>&1; then return; fi
  echo "Installing davfs2 ..."
  if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y davfs2
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y davfs2
  elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -S --noconfirm davfs2
  else
    echo "ERROR: please install davfs2 manually" >&2; exit 1
  fi
}

mount_davfs2() {
  install_davfs2
  TOKEN="$(token)"
  mkdir -p "$HOME/.davfs2"
  chmod 700 "$HOME/.davfs2" 2>/dev/null || true
  touch "$HOME/.davfs2/secrets"
  chmod 600 "$HOME/.davfs2/secrets"
  if ! grep -qs "^${URL} " "$HOME/.davfs2/secrets"; then
    echo "${URL} ${DAV_USER} ${TOKEN}" >> "$HOME/.davfs2/secrets"
    echo "added credentials to ~/.davfs2/secrets"
  fi
  # relax locking (server implements LOCK, but davfs2 is faster without)
  touch "$HOME/.davfs2/davfs2.conf"
  grep -qs "use_locks" "$HOME/.davfs2/davfs2.conf" || \
    echo "use_locks 0" >> "$HOME/.davfs2/davfs2.conf"
  grep -qs "table_size" "$HOME/.davfs2/davfs2.conf" || \
    echo "table_size 4096" >> "$HOME/.davfs2/davfs2.conf"

  sudo mkdir -p "$MOUNTPOINT"
  echo "Mounting $URL -> $MOUNTPOINT (davfs2)"
  sudo mount -t davfs "$URL" "$MOUNTPOINT"
  sudo chown -R "$(id -u):$(id -g)" "$MOUNTPOINT" 2>/dev/null || true
  echo "Mounted. Open $MOUNTPOINT"
}

mount_rclone() {
  command -v rclone >/dev/null 2>&1 || {
    echo "ERROR: install rclone (https://rclone.org/install/)" >&2; exit 1; }
  TOKEN="$(token)"
  echo "Creating rclone remote 'telebotdrive' -> $URL"
  rclone config create telebotdrive webdav url "$URL" vendor other \
    user "$DAV_USER" pass "$(rclone obscure "$TOKEN")" >/dev/null 2>&1 || true
  mkdir -p "$MOUNTPOINT"
  echo "Mounting (FUSE) $URL -> $MOUNTPOINT"
  rclone mount telebotdrive: "$MOUNTPOINT" \
    --vfs-cache-mode writes --dir-cache-time 5s --daemon
  echo "Mounted. Open $MOUNTPOINT"
}

unmount() {
  echo "Unmounting $MOUNTPOINT ..."
  if mountpoint -q "$MOUNTPOINT" 2>/dev/null; then
    sudo umount "$MOUNTPOINT" || sudo umount -l "$MOUNTPOINT"
  else
    fusermount -u "$MOUNTPOINT" 2>/dev/null || fusermount3 -u "$MOUNTPOINT" 2>/dev/null || \
      sudo umount -l "$MOUNTPOINT" 2>/dev/null || true
  fi
  echo "Done."
}

case "$ACTION" in
  token)   token; echo ;;
  mount)
    [ "$METHOD" = "rclone" ] && mount_rclone || mount_davfs2 ;;
  unmount) unmount ;;
esac
