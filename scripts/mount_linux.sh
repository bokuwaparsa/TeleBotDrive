#!/usr/bin/env bash
# TeleBotDrive mount helper for Linux (macOS works via rclone only).
#
# Usage:
#   ./mount_linux.sh                    # mount ~/TeleBotDrive (rclone if
#                                       # available, else davfs2)
#   ./mount_linux.sh --rclone           # force rclone + FUSE
#   ./mount_linux.sh --davfs2           # force davfs2
#   ./mount_linux.sh /mnt/tbd           # custom mountpoint
#   ./mount_linux.sh --unmount          # unmount (default or last mountpoint)
#   ./mount_linux.sh --install-service  # install a systemd --user unit that
#                                       # starts the server at login
#   ./mount_linux.sh --remove-service   # remove the systemd --user unit
#   ./mount_linux.sh --token-only       # print the session token
#
# Settings resolution: parameters > environment (TELEBOTDRIVE_*) >
# .env files (repo .env, then ~/.telebotdrive/.env) > defaults
# (127.0.0.1:8764, ~/TeleBotDrive, ~/.telebotdrive/session-token).
# Nothing is machine-specific and the token is never printed.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DATA_DIR="${TELEBOTDRIVE_DATA_DIR:-$HOME/.telebotdrive}"
TOKEN_FILE="$DATA_DIR/session-token"
DAV_USER="telebotdrive"
DEFAULT_PORT=8764

ENV_FILES=("$REPO_ROOT/.env" "$DATA_DIR/.env")

# --- read a KEY=VALUE from the .env files (first hit wins) -------------------
env_value() {
  local key="$1"
  local f
  for f in "${ENV_FILES[@]}"; do
    if [ -f "$f" ]; then
      local line
      line="$(grep -E "^\s*${key}\s*=" "$f" | head -n1 | cut -d= -f2- || true)"
      if [ -n "$line" ]; then
        line="${line%\"}"; line="${line#\"}"; line="${line%\'}"; line="${line#\'}"
        printf '%s' "$line"
        return 0
      fi
    fi
  done
  printf ''
}

# --- settings ----------------------------------------------------------------
HOST="${TELEBOTDRIVE_WEBDAV_HOST:-$(env_value TELEBOTDRIVE_WEBDAV_HOST)}"
HOST="${HOST:-127.0.0.1}"
# canonical name first; TELEBOTDRIVE_PORT accepted as legacy alias
PORT="${TELEBOTDRIVE_WEBDAV_PORT:-${TELEBOTDRIVE_PORT:-$(env_value TELEBOTDRIVE_WEBDAV_PORT)}}"
PORT="${PORT:-$DEFAULT_PORT}"
URL="${TELEBOTDRIVE_URL:-http://${HOST}:${PORT}/dav}"
MOUNTPOINT="${TELEBOTDRIVE_MOUNTPOINT:-$HOME/TeleBotDrive}"
LAST_MP_FILE="$DATA_DIR/last-mountpoint"

METHOD="auto"
ACTION="mount"
CUSTOM_MP=""
ASK_SUDO="yes"

for arg in "$@"; do
  case "$arg" in
    --rclone)           METHOD="rclone" ;;
    --davfs2)           METHOD="davfs2" ;;
    --unmount)          ACTION="unmount" ;;
    --install-service)  ACTION="install-service" ;;
    --remove-service)   ACTION="remove-service" ;;
    --token-only)       ACTION="token" ;;
    --no-sudo-ask)      ASK_SUDO="no" ;;
    -h|--help)          grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*)                 echo "unknown option: $arg" >&2; exit 1 ;;
    *)                  CUSTOM_MP="$arg" ;;
  esac
done

if [ -n "$CUSTOM_MP" ]; then
  MOUNTPOINT="$CUSTOM_MP"
elif [ "$ACTION" = "unmount" ] && [ -f "$LAST_MP_FILE" ]; then
  MOUNTPOINT="$(tr -d '[:space:]' < "$LAST_MP_FILE")"
fi

say()  { printf '%s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

token() {
  if [ -n "${TELEBOTDRIVE_WEBDAV_TOKEN:-}" ]; then
    printf '%s' "$TELEBOTDRIVE_WEBDAV_TOKEN"
  elif [ -f "$TOKEN_FILE" ]; then
    tr -d '[:space:]' < "$TOKEN_FILE"
  else
    fail "no session token (run 'telebotdrive token' or start the server once)"
  fi
}

wait_for_port() {
  local tries="${1:-60}"
  say "Waiting for the TeleBotDrive server at ${HOST}:${PORT} ..."
  for _ in $(seq 1 "$tries"); do
    if (exec 3<>"/dev/tcp/${HOST}/${PORT}") 2>/dev/null; then
      exec 3>&- 3<&- || true
      return 0
    fi
    sleep 1
  done
  return 1
}

sudo_run() {
  if [ "$(id -u)" = "0" ]; then "$@"; return 0; fi
  if command -v sudo >/dev/null 2>&1; then
    if [ "$ASK_SUDO" = "yes" ]; then
      say "The next step needs sudo for: $*"
    fi
    sudo "$@"
  else
    fail "sudo not found; cannot run: $*"
  fi
}

# ---------------------------------------------------------------- systemd ----
SERVICE_FILE="$HOME/.config/systemd/user/telebotdrive.service"

install_service() {
  mkdir -p "$HOME/.config/systemd/user"
  # Option B (guide 2.6): the unit runs start-teledrive.sh, so login
  # auto-start creates the MOUNT too, matching the Windows autostart.
  # It is a launcher (oneshot + RemainAfterExit): the server runs
  # detached and rclone stays as a daemon, both inside the unit's cgroup,
  # so 'systemctl --user stop' stops them again. Restart=on-failure makes
  # login start retry when the network/VPN is not up yet.
  # A user unit needs an explicit PATH that finds rclone.
  cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=TeleBotDrive server + drive mount (Telegram-backed virtual drive)
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
Environment=PATH=/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin:$HOME/.cargo/bin
WorkingDirectory=$REPO_ROOT
ExecStart=/bin/bash $REPO_ROOT/scripts/start-teledrive.sh
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now telebotdrive.service
  say "Installed and started systemd --user service: telebotdrive.service"
  say "It starts the server AND mounts the drive at login (start-teledrive.sh)."
  say "Keep it running after logout with:  loginctl enable-linger \$USER"
  say "Unit status:   systemctl --user status telebotdrive"
  say "Server logs:   ~/.telebotdrive/serve.out + debug.log"
  say "Stop it with:  systemctl --user stop telebotdrive  (or scripts/stop-teledrive.sh)"
  say "Remove it:     ./mount_linux.sh --remove-service"
}

remove_service() {
  systemctl --user disable --now telebotdrive.service 2>/dev/null || true
  rm -f "$SERVICE_FILE"
  systemctl --user daemon-reload
  say "Removed telebotdrive.service"
}

# ---------------------------------------------------------------- mount ------
install_rclone() {
  command -v rclone >/dev/null 2>&1 && return 0
  say "rclone not found. Install rclone + fuse3 (needs sudo)?"
  if [ "${CI:-}" != "" ] || [ "$ASK_SUDO" != "yes" ]; then
    say "Run manually:"
    say "  apt: sudo apt-get install -y rclone fuse3"
    say "  dnf: sudo dnf install -y rclone fuse3"
    say "  or:  curl https://rclone.org/install.sh | sudo bash"
    return 1
  fi
  read -r -p "Install now? [y/N] " ans
  case "$ans" in
    y|Y)
      if command -v apt-get >/dev/null 2>&1; then
        sudo_run apt-get update -qq && sudo_run apt-get install -y rclone fuse3
      elif command -v dnf >/dev/null 2>&1; then
        sudo_run dnf install -y rclone fuse3
      elif command -v pacman >/dev/null 2>&1; then
        sudo_run pacman -S --noconfirm rclone fuse3
      else
        curl https://rclone.org/install.sh | sudo bash || return 1
      fi ;;
    *) return 1 ;;
  esac
}

mount_rclone() {
  install_rclone || fail "rclone is required for --rclone (or use --davfs2)"
  TOKEN="$(token)"
  say "Creating/updating rclone remote 'telebotdrive' -> $URL (token not printed)"
  rclone config create telebotdrive webdav url "$URL" vendor other \
    user "$DAV_USER" pass "$(rclone obscure "$TOKEN")" >/dev/null \
    || fail "rclone config create failed"
  mkdir -p "$MOUNTPOINT"
  say "Mounting (FUSE): $URL -> $MOUNTPOINT"
  rclone mount telebotdrive: "$MOUNTPOINT" \
    --vfs-cache-mode writes --dir-cache-time 5s \
    --log-file "$DATA_DIR/rclone.log" --log-level INFO --daemon \
    || fail "rclone mount failed - see $DATA_DIR/rclone.log"
  # FUSE mount can take a moment on slow machines - poll before the test
  TRIES=0
  until mountpoint -q "$MOUNTPOINT" 2>/dev/null; do
    TRIES=$((TRIES + 1))
    if [ "$TRIES" -ge 30 ]; then
      fail "mount did not appear within ~15 s - see $DATA_DIR/rclone.log"
    fi
    sleep 0.5
  done
  verify_mount
  printf '%s\n' "$MOUNTPOINT" > "$LAST_MP_FILE"
}

mount_davfs2() {
  if ! command -v mount.davfs >/dev/null 2>&1; then
    say "davfs2 not found. Install it? (needs sudo)"
    if [ "$ASK_SUDO" != "yes" ]; then
      fail "install davfs2 manually (apt/dnf/pacman)"
    fi
    read -r -p "Install davfs2 now? [y/N] " ans
    case "$ans" in
      y|Y)
        if command -v apt-get >/dev/null 2>&1; then
          sudo_run apt-get update -qq && sudo_run DEBIAN_FRONTEND=noninteractive apt-get install -y davfs2
        elif command -v dnf >/dev/null 2>&1; then
          sudo_run dnf install -y davfs2
        elif command -v pacman >/dev/null 2>&1; then
          sudo_run pacman -S --noconfirm davfs2
        else
          fail "please install davfs2 manually"
        fi ;;
      *) fail "davfs2 is required for --davfs2" ;;
    esac
  fi
  TOKEN="$(token)"
  mkdir -p "$HOME/.davfs2"
  chmod 700 "$HOME/.davfs2" 2>/dev/null || true
  touch "$HOME/.davfs2/secrets"
  chmod 600 "$HOME/.davfs2/secrets"
  # update the credentials line when the token changed (old passwords break
  # mounts after a token rotation)
  if grep -qs "^${URL} " "$HOME/.davfs2/secrets"; then
    sed -i "s|^${URL} .*|${URL} ${DAV_USER} ${TOKEN}|" "$HOME/.davfs2/secrets"
    say "updated credentials in ~/.davfs2/secrets"
  else
    echo "${URL} ${DAV_USER} ${TOKEN}" >> "$HOME/.davfs2/secrets"
    say "added credentials to ~/.davfs2/secrets"
  fi
  touch "$HOME/.davfs2/davfs2.conf"
  grep -qs "use_locks" "$HOME/.davfs2/davfs2.conf" || \
    echo "use_locks 0" >> "$HOME/.davfs2/davfs2.conf"
  grep -qs "table_size" "$HOME/.davfs2/davfs2.conf" || \
    echo "table_size 4096" >> "$HOME/.davfs2/davfs2.conf"

  sudo_run mkdir -p "$MOUNTPOINT"
  say "Mounting (davfs2): $URL -> $MOUNTPOINT"
  sudo_run mount -t davfs "$URL" "$MOUNTPOINT" \
    || fail "mount failed - check ~/.davfs2/secrets and the server"
  sudo_run chown -R "$(id -u):$(id -g)" "$MOUNTPOINT" 2>/dev/null || true
  verify_mount
  printf '%s\n' "$MOUNTPOINT" > "$LAST_MP_FILE"
}

verify_mount() {
  # write/read/delete test so failures are caught immediately
  if ! touch "$MOUNTPOINT/.tbd-mount-test" 2>/dev/null; then
    fail "mountpoint $MOUNTPOINT is not writable - check the logs"
  fi
  if printf 'ok' > "$MOUNTPOINT/.tbd-mount-test" && \
     [ "$(cat "$MOUNTPOINT/.tbd-mount-test")" = "ok" ]; then
    rm -f "$MOUNTPOINT/.tbd-mount-test"
    say "Mounted and verified. Open $MOUNTPOINT"
  else
    rm -f "$MOUNTPOINT/.tbd-mount-test"
    fail "mountpoint $MOUNTPOINT did not pass the write/read test"
  fi
}

unmount() {
  say "Unmounting $MOUNTPOINT ..."
  if command -v mountpoint >/dev/null 2>&1 && mountpoint -q "$MOUNTPOINT" 2>/dev/null; then
    sudo_run umount "$MOUNTPOINT" || sudo_run umount -l "$MOUNTPOINT"
  else
    fusermount -u "$MOUNTPOINT" 2>/dev/null \
      || fusermount3 -u "$MOUNTPOINT" 2>/dev/null \
      || sudo_run umount -l "$MOUNTPOINT" 2>/dev/null \
      || say "(nothing was mounted at $MOUNTPOINT)"
  fi
  say "Done."
}

# ------------------------------------------------------------------ main -----
case "$ACTION" in
  token)           token; echo ;;
  install-service) install_service ;;
  remove-service)  remove_service ;;
  unmount)         unmount ;;
  mount)
    wait_for_port 60 || fail "server not reachable on ${HOST}:${PORT} - start it with 'telebotdrive serve' (log: $DATA_DIR/debug.log)"
    if [ "$METHOD" = "auto" ]; then
      if command -v rclone >/dev/null 2>&1 && [ -e /dev/fuse ]; then
        METHOD="rclone"
      else
        METHOD="davfs2"
      fi
      say "Selected mount method: $METHOD"
    fi
    if [ "$METHOD" = "rclone" ]; then mount_rclone; else mount_davfs2; fi ;;
esac
