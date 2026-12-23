#!/usr/bin/env bash
# TeleBotDrive - one-command quick start for Linux.
# Sets up a venv + dependencies, creates .env, asks for the bot token,
# diagnoses the installation, then starts the server and mounts the drive
# (rclone + FUSE preferred, davfs2 fallback). Safe to run more than once.
#
# Usage:
#   bash scripts/quickstart_linux.sh [--no-mount]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

NO_MOUNT="no"
for arg in "$@"; do
  case "$arg" in
    --no-mount) NO_MOUNT="yes" ;;
    *) echo "unknown option: $arg" >&2; exit 1 ;;
  esac
done

say()  { printf '%s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

DATA_DIR="${TELEBOTDRIVE_DATA_DIR:-$HOME/.telebotdrive}"
if [ -f "$REPO_ROOT/.env" ]; then
  v="$(grep -E '^\s*TELEBOTDRIVE_DATA_DIR\s*=' "$REPO_ROOT/.env" | head -n1 | cut -d= -f2- | tr -d '"'"'"'' || true)"
  [ -n "$v" ] && DATA_DIR="$v"
fi
mkdir -p "$DATA_DIR"

say "============================================================"
say " TeleBotDrive quick start (Linux)"
say " repo: $REPO_ROOT"
say "============================================================"

# --- 1/7 python 3.9+ ---------------------------------------------------------
PYCMD=""
if command -v python3 >/dev/null 2>&1; then
  if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PYCMD=python3
  fi
fi
if [ -z "$PYCMD" ] && command -v python >/dev/null 2>&1; then
  if python -c 'import sys; sys.version_info >= (3, 9) and sys.exit(0) or sys.exit(1)' 2>/dev/null; then
    PYCMD=python
  fi
fi
if [ -z "$PYCMD" ]; then
  say "[FIX] Python 3.9+ not found. Install it first, e.g.:"
  say "  apt: sudo apt-get install -y python3 python3-venv python3-pip"
  say "  dnf: sudo dnf install -y python3"
  say "  pacman: sudo pacman -S python"
  exit 1
fi
say "[1/7] Python found: $PYCMD ($($PYCMD --version 2>&1))"

# --- 2/7 venv + deps ---------------------------------------------------------
if [ ! -x "$REPO_ROOT/.venv/bin/python" ]; then
  say "[2/7] Creating virtual environment .venv ..."
  "$PYCMD" -m venv .venv || fail "venv creation failed (install python3-venv on Debian/Ubuntu)"
fi
VPY="$REPO_ROOT/.venv/bin/python"
say "[2/7] Installing dependencies (this can take a minute) ..."
"$VPY" -m pip install --upgrade pip --quiet
"$VPY" -m pip install -r requirements.txt -e . --quiet \
  || fail "dependency installation failed - check your internet connection"

# --- 3/7 .env + bot token ----------------------------------------------------
if [ ! -f "$REPO_ROOT/.env" ]; then
  cp .env.example .env
  say "[3/7] Created .env from .env.example"
else
  say "[3/7] Using existing .env"
fi
chmod 600 "$REPO_ROOT/.env"
if ! grep -qE '^TELEGRAM_BOT_TOKEN=[^# ]' "$REPO_ROOT/.env" || \
   grep -q '^TELEGRAM_BOT_TOKEN=123456789:AAxxx' "$REPO_ROOT/.env"; then
  say ""
  say "      Get a bot token from @BotFather in Telegram: /newbot"
  printf "      Bot token> "
  read -r TOKEN_IN
  if [ -z "$TOKEN_IN" ]; then fail "no token entered"; fi
  case "$TOKEN_IN" in
    *:*) : ;;
    *) fail "that does not look like a bot token (it must contain ':')" ;;
  esac
  if grep -q '^TELEGRAM_BOT_TOKEN=' "$REPO_ROOT/.env"; then
    sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=$TOKEN_IN|" "$REPO_ROOT/.env"
  else
    printf 'TELEGRAM_BOT_TOKEN=%s\n' "$TOKEN_IN" >> "$REPO_ROOT/.env"
  fi
  say "      Token saved into .env (gitignored - never commit it)."
fi

# --- 4/7 doctor --------------------------------------------------------------
say ""
say "[4/7] Diagnosing the installation ..."
# the doctor exit code is intentionally ignored here: a fresh machine
# legitimately reports rclone/FUSE as missing - start-teledrive.sh (step 5)
# tells the user the exact install commands if they are needed
"$VPY" -m telebotdrive doctor || true
say ""

# --- 5/7 start (+ mount) -----------------------------------------------------
if [ "$NO_MOUNT" = "yes" ]; then
  say "[5/7] Starting the server (no mount, as requested) ..."
  bash "$SCRIPT_DIR/start-teledrive.sh" --no-mount \
    || fail "start-teledrive.sh reported a problem - see the messages above"
else
  say "[5/7] Starting the server and mounting the drive ..."
  bash "$SCRIPT_DIR/start-teledrive.sh" \
    || fail "start-teledrive.sh reported a problem - see the messages above"
fi

# --- 6/7 channel binding guidance -------------------------------------------
# run check exactly once; show its output when it fails (e.g. bad token)
if CHECK_OUT="$("$VPY" -m telebotdrive check 2>&1)"; then
  if printf '%s\n' "$CHECK_OUT" | grep -qi "not set"; then
    say "[6/7] Storage channel: not bound yet."
    say "      1. Create a PRIVATE channel in Telegram (e.g. \"My Drive\")."
    say "      2. Add this bot as an ADMINISTRATOR (post/edit/delete/pin)."
    say "      3. Forward any message from that channel to the bot, or /bind."
    say "      The server is already running - after /bind, drive writes"
    say "      are stored automatically."
  else
    say "[6/7] Storage channel OK."
  fi
else
  say "[FIX] 'telebotdrive check' failed - output:"
  printf '%s\n' "$CHECK_OUT"
fi

# --- 7/7 summary --------------------------------------------------------------
say ""
say "[7/7] Done."
say "      Start again later : scripts/start-teledrive.sh"
say "      Stop              : scripts/stop-teledrive.sh"
say "      Auto-start login  : scripts/install-systemd.sh   (systemd --user)"
