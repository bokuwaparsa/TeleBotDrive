#!/usr/bin/env bash
# TeleBotDrive - optional auto-start at login (systemd --user unit).
#
#   install-systemd.sh             install + enable + start the unit
#   install-systemd.sh --uninstall stop + disable + remove the unit
#   install-systemd.sh --status    show unit status
#
# After installing, keep the server alive after logout with:
#   loginctl enable-linger $USER

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

case "${1:---install}" in
  --install)
    "$SCRIPT_DIR/mount_linux.sh" --install-service
    ;;
  --uninstall|--remove)
    "$SCRIPT_DIR/mount_linux.sh" --remove-service
    ;;
  --status)
    systemctl --user status telebotdrive.service --no-pager || true
    ;;
  *)
    grep '^#' "$0" | sed 's/^# \{0,1\}//'
    ;;
esac
