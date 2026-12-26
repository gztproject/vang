#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Vang, a belt tuner for Klipper: installer.
#
# Run it as the user that runs Klipper (not with sudo); it asks for sudo
# itself for the one thing that needs it, the system service.  It is safe
# to run again, and scripts/uninstall.sh undoes everything it did.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE="belt-tuner"
PRINTER_DATA="$HOME/printer_data"
KS_DIR="$HOME/KlipperScreen"
KS_CONF=""
ENV_DIR="$HOME/belt-tuner-env"
KLIPPY_ENV="$HOME/klippy-env"
PYTHON=""
LINK_HOST=""
OWN_ENV=1
DO_SERVICE=1
DO_KS=1
DO_MAINSAIL=1
RESTART_KS=1
EMBED=0
DRY=0

usage() {
    cat <<USAGE
Usage: scripts/install.sh [options]

  --host NAME             name or address of the printer as you type it in
                          your browser, used for the link in Mainsail
                          (default: this machine's .local name, else its IP)
  --embed                 open the tuner inside Mainsail instead of in a new
                          tab (needs Mainsail 2.20 or newer)
  --use-klippy-env        run with Klipper's Python environment instead of
                          creating $ENV_DIR
  --python PATH           run with this Python (it must have NumPy)
  --printer-data DIR      printer data folder (default: $PRINTER_DATA)
  --klipperscreen-dir DIR KlipperScreen folder (default: $KS_DIR)
  --klipperscreen-conf F  KlipperScreen.conf to add the menu entry to
                          (default: the one KlipperScreen loads)
  --no-klipperscreen      do not add the KlipperScreen panel
  --no-mainsail           do not add the link to Mainsail's sidebar
  --no-service            do not install the system service (no sudo needed)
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
has_numpy() { [ -x "$1" ] && "$1" -c 'import numpy' >/dev/null 2>&1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --host) need_value "$@"; LINK_HOST="$2"; shift ;;
        --embed) EMBED=1 ;;
        --use-klippy-env) OWN_ENV=0 ;;
        --python) need_value "$@"; PYTHON="$2"; shift ;;
        --printer-data) need_value "$@"; PRINTER_DATA="$2"; shift ;;
        --klipperscreen-dir) need_value "$@"; KS_DIR="$2"; shift ;;
        --klipperscreen-conf) need_value "$@"; KS_CONF="$2"; shift ;;
        --no-klipperscreen) DO_KS=0 ;;
        --no-mainsail) DO_MAINSAIL=0 ;;
        --no-service) DO_SERVICE=0 ;;
        --no-restart) RESTART_KS=0 ;;
        --dry-run) DRY=1 ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "unknown option: $1" ;;
    esac
    shift
done

[ "$(id -u)" -ne 0 ] || die "run this as the user that runs Klipper, not as root"
command -v python3 >/dev/null 2>&1 || die "python3 was not found"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' \
    || die "Python 3.8 or newer is needed"
[ -d "$PRINTER_DATA/config" ] \
    || die "$PRINTER_DATA/config not found; pass --printer-data DIR"
[ "$DRY" -eq 0 ] || say "Dry run: nothing will be changed."

# ----------------------------------------------------------------------
step "Python environment"
CREATED_ENV=0
WOULD_CREATE=0
if [ -n "$PYTHON" ]; then
    has_numpy "$PYTHON" || die "$PYTHON cannot import NumPy"
elif has_numpy "$ENV_DIR/bin/python"; then
    PYTHON="$ENV_DIR/bin/python"
elif [ "$OWN_ENV" -eq 1 ] && [ ! -e "$ENV_DIR" ] && [ "$DRY" -eq 1 ]; then
    WOULD_CREATE=1          # reported below; a dry run creates nothing
elif [ "$OWN_ENV" -eq 1 ] && [ ! -e "$ENV_DIR" ]; then
    say "Creating $ENV_DIR and installing NumPy into it ..."
    if python3 -m venv "$ENV_DIR" >/dev/null 2>&1; then
        CREATED_ENV=1
        touch "$ENV_DIR/.belt-tuner-env"
        # Ready-made packages only: never start a long compile on the printer.
        if "$ENV_DIR/bin/python" -m pip install --quiet --no-cache-dir \
                --only-binary=:all: -r "$REPO/requirements.txt"; then
            PYTHON="$ENV_DIR/bin/python"
        fi
    fi
    if [ -z "$PYTHON" ]; then
        warn "could not set up $ENV_DIR (no network, no python3-venv, or no ready-made NumPy for this system)"
        if [ "$CREATED_ENV" -eq 1 ]; then rm -rf "$ENV_DIR"; fi
    fi
fi
if [ -z "$PYTHON" ]; then
    for candidate in "$KLIPPY_ENV/bin/python" "$(command -v python3)"; do
        if has_numpy "$candidate"; then
            PYTHON="$candidate"
            break
        fi
    done
fi
if [ "$WOULD_CREATE" -eq 1 ]; then
    # Say what a real run tries first, not only what it would fall back to.
    say "   would create $ENV_DIR and download NumPy into it (about 80 MB, needs internet)"
    if [ -n "$PYTHON" ]; then
        say "   if that cannot be done, would use $PYTHON instead"
        say "   (to use that one straight away and download nothing: --use-klippy-env or --python PATH)"
    fi
    PYTHON="$ENV_DIR/bin/python"
elif [ -z "$PYTHON" ]; then
    die "no Python with NumPy was found. Install it with:  sudo apt install python3-numpy   and run this script again"
fi
if [ "$DRY" -eq 1 ]; then
    say "Would run the service with $PYTHON"
else
    say "Using $PYTHON"
fi

# ----------------------------------------------------------------------
step "Configuration"
CONF="$PRINTER_DATA/config/belt_tuner.conf"
if [ -e "$CONF" ]; then
    say "Keeping your existing $CONF"
else
    run cp "$REPO/config/belt_tuner.conf" "$CONF"
    [ "$DRY" -eq 1 ] || say "Wrote $CONF (every option is commented out, so the defaults apply)"
fi
PORT="$(helper port --printer-data "$PRINTER_DATA")"

if [ -z "$LINK_HOST" ]; then
    if command -v systemctl >/dev/null 2>&1 \
            && systemctl is-active --quiet avahi-daemon 2>/dev/null; then
        LINK_HOST="$(hostname).local"
    else
        LINK_HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
    fi
    [ -n "$LINK_HOST" ] || LINK_HOST="$(hostname)"
fi
URL="http://$LINK_HOST:$PORT/"

# ----------------------------------------------------------------------
if [ "$DO_SERVICE" -eq 1 ]; then
    step "System service (needs sudo)"
    command -v systemctl >/dev/null 2>&1 \
        || die "systemd was not found; use --no-service and start the tuner yourself"
    if [ "$DRY" -eq 1 ]; then
        UNIT_TMP="<generated unit file>"       # a dry run writes nothing
    else
        UNIT_TMP="$(mktemp)"
        trap 'rm -f "$UNIT_TMP"' EXIT
        helper unit --user "$(id -un)" --repo "$REPO" --python "$PYTHON" \
            --printer-data "$PRINTER_DATA" > "$UNIT_TMP"
    fi
    run sudo install -m 644 "$UNIT_TMP" "/etc/systemd/system/$SERVICE.service"
    run sudo systemctl daemon-reload
    run sudo systemctl enable "$SERVICE.service"
    run sudo systemctl restart "$SERVICE.service"
fi

# ----------------------------------------------------------------------
step "KlipperScreen, Moonraker and Mainsail"
ARGS=(--printer-data "$PRINTER_DATA" --ks-dir "$KS_DIR" --repo "$REPO" --url "$URL")
[ -z "$KS_CONF" ] || ARGS+=(--ks-conf "$KS_CONF")
[ "$EMBED" -eq 0 ] || ARGS+=(--embed)
[ "$DO_KS" -eq 1 ] || ARGS+=(--no-klipperscreen)
[ "$DO_MAINSAIL" -eq 1 ] || ARGS+=(--no-mainsail)
[ "$DO_SERVICE" -eq 1 ] || ARGS+=(--no-moonraker)
[ "$DRY" -eq 0 ] || ARGS+=(--dry-run)
helper apply "${ARGS[@]}"

# A dry run has not made the panel link, so it goes by the folder instead:
# it must list the restart that a real run would do.
PANEL_THERE=0
if [ -e "$KS_DIR/panels/belt_tuner.py" ]; then
    PANEL_THERE=1
elif [ "$DRY" -eq 1 ] && [ -d "$KS_DIR/panels" ]; then
    PANEL_THERE=1
fi
if [ "$DO_KS" -eq 1 ] && [ "$RESTART_KS" -eq 1 ] && [ "$PANEL_THERE" -eq 1 ] \
        && command -v systemctl >/dev/null 2>&1 \
        && systemctl is-active --quiet KlipperScreen 2>/dev/null; then
    if helper printing; then
        warn "a print is running, so KlipperScreen is left alone. Restart it afterwards to see the new menu entry."
    else
        [ "$DRY" -eq 1 ] || say "Restarting KlipperScreen so the new menu entry shows up ..."
        run sudo systemctl restart KlipperScreen
        [ "$DRY" -eq 0 ] || say "   (the touchscreen restarts so that the new menu entry shows up; skip with --no-restart)"
    fi
fi

# ----------------------------------------------------------------------
step "Result"
if [ "$DRY" -eq 1 ]; then
    say "Dry run finished. Run again without --dry-run to install."
    exit 0
fi
if [ "$DO_SERVICE" -eq 1 ]; then
    if VERSION="$(helper wait --port "$PORT" --timeout 20)"; then
        say "Vang $VERSION is running."
    else
        warn "the service did not answer on port $PORT. Look at:  sudo journalctl -u $SERVICE -n 40"
    fi
else
    say "Service not installed. Start the tuner yourself with:"
    say "   cd $REPO && $PYTHON -m belt_tuner serve --data-path $PRINTER_DATA"
fi
say ""
say "Open it in a browser:   $URL"
[ "$DO_MAINSAIL" -eq 0 ] || say "In Mainsail:            reload the page, then \"Belt Tuner\" in the sidebar"
[ "$DO_KS" -eq 0 ] || say "On KlipperScreen:       More, then Belt Tuner"
say ""
say "Nothing moves and the accelerometer stays off until you start a"
say "session on one of those screens. To remove everything again run:"
say "   $REPO/scripts/uninstall.sh"
