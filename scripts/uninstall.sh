#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Vang, a belt tuner for Klipper: uninstaller.  Undoes what scripts/install.sh did.
#
# Your settings (belt_tuner.conf) and saved readings are kept unless you
# pass --purge.  The project folder itself is yours to delete afterwards.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE="belt-tuner"
PRINTER_DATA="$HOME/printer_data"
KS_DIR="$HOME/KlipperScreen"
KS_CONF=""
ENV_DIR="$HOME/belt-tuner-env"
PURGE=0
RESTART_KS=1
DRY=0

usage() {
    cat <<USAGE
Usage: scripts/uninstall.sh [options]

  --purge                 also delete belt_tuner.conf, saved readings,
                          recordings and log files
  --printer-data DIR      printer data folder (default: $PRINTER_DATA)
  --klipperscreen-dir DIR KlipperScreen folder (default: $KS_DIR)
  --klipperscreen-conf F  KlipperScreen.conf that holds the menu entry
  --no-restart            do not restart KlipperScreen afterwards
  --dry-run               only show what would be done
  -h, --help              this text
USAGE
}

say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'Warning: %s\n' "$*" >&2; }
die()  { printf 'Error: %s\n' "$*" >&2; exit 1; }
run() {
    if [ "$DRY" -eq 1 ]; then
        printf '   would run: %s\n' "$*"
    else
        "$@"
    fi
}
need_value() { [ $# -ge 2 ] || die "$1 needs a value"; }
helper() { PYTHONPATH="$REPO" python3 -m belt_tuner.setup_helpers "$@"; }

while [ $# -gt 0 ]; do
    case "$1" in
        --purge) PURGE=1 ;;
        --printer-data) need_value "$@"; PRINTER_DATA="$2"; shift ;;
        --klipperscreen-dir) need_value "$@"; KS_DIR="$2"; shift ;;
        --klipperscreen-conf) need_value "$@"; KS_CONF="$2"; shift ;;
        --no-restart) RESTART_KS=0 ;;
        --dry-run) DRY=1 ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "unknown option: $1" ;;
    esac
    shift
done

[ "$(id -u)" -ne 0 ] || die "run this as the user that runs Klipper, not as root"
[ "$DRY" -eq 0 ] || say "Dry run: nothing will be changed."

step "System service"
UNIT="/etc/systemd/system/$SERVICE.service"
if [ -e "$UNIT" ]; then
    say "Stopping and removing the $SERVICE service (needs sudo) ..."
    run sudo systemctl disable --now "$SERVICE.service"
    run sudo rm -f "$UNIT"
    run sudo systemctl daemon-reload
else
    say "No $SERVICE service is installed."
fi

step "KlipperScreen, Moonraker and Mainsail"
HAD_PANEL=0
[ ! -L "$KS_DIR/panels/belt_tuner.py" ] || HAD_PANEL=1
ARGS=(--printer-data "$PRINTER_DATA" --ks-dir "$KS_DIR" --repo "$REPO")
[ -z "$KS_CONF" ] || ARGS+=(--ks-conf "$KS_CONF")
[ "$DRY" -eq 0 ] || ARGS+=(--dry-run)
helper revert "${ARGS[@]}"

if [ "$HAD_PANEL" -eq 1 ] && [ "$RESTART_KS" -eq 1 ] \
        && command -v systemctl >/dev/null 2>&1 \
        && systemctl is-active --quiet KlipperScreen 2>/dev/null; then
    if helper printing; then
        warn "a print is running, so KlipperScreen was left alone. Restart it afterwards to clear the menu entry."
    else
        say "Restarting KlipperScreen so the menu entry disappears ..."
        run sudo systemctl restart KlipperScreen
    fi
fi

step "Python environment"
if [ -f "$ENV_DIR/.belt-tuner-env" ]; then
    run rm -rf "$ENV_DIR"
    [ "$DRY" -eq 1 ] || say "Removed $ENV_DIR"
else
    say "Nothing to remove (no environment was created by the installer)."
fi

step "Settings and data"
CONF="$PRINTER_DATA/config/belt_tuner.conf"
DATA="$PRINTER_DATA/belt_tuner"
if [ "$PURGE" -eq 1 ]; then
    run rm -f "$CONF"
    run rm -rf "$DATA"
    run rm -f "$PRINTER_DATA/logs/belt-tuner.log" \
        "$PRINTER_DATA/logs/belt-tuner.log.1" "$PRINTER_DATA/logs/belt-tuner.log.2"
    [ "$DRY" -eq 1 ] || say "Removed settings, saved readings, recordings and logs."
else
    say "Kept (delete by hand, or run again with --purge):"
    for item in "$CONF" "$DATA" "$PRINTER_DATA/logs/belt-tuner.log"; do
        [ ! -e "$item" ] || say "   $item"
    done
fi

say ""
say "Done. The project folder is still at $REPO; delete it when you like."
