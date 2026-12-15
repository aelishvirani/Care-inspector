#!/bin/sh
# Install (or update) the Care-Inspector Pi services so they start at boot.
#
#   cd ~/Care-inspector && sudo sh collector/systemd/install-pi-services.sh
#   cd ~/Care-inspector && sudo sh collector/systemd/install-pi-services.sh link
#
# Without an argument: three separate services (cloud heartbeat, telemetry,
# physical Start/Stop worker), each opening its own connection per request.
# With "link": one real-time service that does all three over one kept-open
# connection (care-inspector-pi-link). Run again without "link" to go back.
#
# What it does, every step safe to repeat:
#   1. Stops the three services; refuses while a manual `pi_run` is running.
#   2. Copies collector/ from this checkout to /opt/care-inspector (root-owned,
#      read-only to the service), with a venv that uses the system packages.
#   3. Moves the printer list to /etc/care-inspector and the physical journal
#      to /var/lib/care-inspector/physical, because the services cannot read
#      /home. The journal is copied with SQLite's backup API, so unfinished
#      commands and pending acknowledgements are kept. The old file stays.
#   4. Installs the units and lock directory, enables and starts the
#      chosen services and disables the others.
#
# Printer writes still depend only on the flags in pi-cloud.env. Restarting
# a service never restarts the printer and never re-sends a command.
#
# Test-only overrides: CARE_INSPECTOR_INSTALL_ROOT (filesystem prefix),
# CARE_INSPECTOR_SERVICE_USER, SYSTEMCTL.
set -eu

ROOT="${CARE_INSPECTOR_INSTALL_ROOT:-}"
USER_NAME="${CARE_INSPECTOR_SERVICE_USER:-careinspector}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"

SRC=$(cd "$(dirname "$0")/../.." && pwd)
DEST="$ROOT/opt/care-inspector"
CONF="$ROOT/etc/care-inspector"
ENV_FILE="$CONF/pi-cloud.env"
STATE="$ROOT/var/lib/care-inspector"
JOURNAL=/var/lib/care-inspector/physical/journal.sqlite3
TARGETS=/etc/care-inspector/printer-targets.json
UNIT_DIR="$ROOT/etc/systemd/system"
CLASSIC_UNITS="care-inspector-cloud-heartbeat care-inspector-pi-telemetry care-inspector-physical-commands"
LINK_UNITS="care-inspector-pi-link"
ALL_UNITS="$CLASSIC_UNITS $LINK_UNITS"

case "${1:-classic}" in
    classic) UNITS="$CLASSIC_UNITS"; OTHER_UNITS="$LINK_UNITS" ;;
    link)    UNITS="$LINK_UNITS"; OTHER_UNITS="$CLASSIC_UNITS" ;;
    *) echo "Usage: sudo sh $0 [link]" >&2; exit 2 ;;
esac

fail() { echo "ERROR: $*" >&2; exit 1; }
step() { echo "==> $*"; }

[ "$(id -u)" = 0 ] || fail "run with sudo"
[ -f "$SRC/collector/pi_run.py" ] || fail "run from the Care-inspector checkout"
[ -f "$ENV_FILE" ] || fail "$ENV_FILE is missing (copy collector/systemd/pi-cloud.env.example first)"
id "$USER_NAME" >/dev/null 2>&1 || fail "service user $USER_NAME does not exist"

setting() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; }
set_setting() {
    if grep -q "^$1=" "$ENV_FILE"; then
        sed -i "s|^$1=.*|$1=$2|" "$ENV_FILE"
    else
        echo "$1=$2" >> "$ENV_FILE"
    fi
}

step "Stopping Care-Inspector services"
for unit in $ALL_UNITS; do
    "$SYSTEMCTL" stop "$unit.service" 2>/dev/null || true
done
if pgrep -f '^[^ ]*python[0-9.]* -m collector[.]pi_' >/dev/null 2>&1; then
    fail "a Care-Inspector program is still running (press Ctrl+C in every Pi terminal, then try again)"
fi

step "Copying collector to $DEST"
install -d -m 0755 "$DEST"
rm -rf "$DEST/collector.new"
cp -R "$SRC/collector" "$DEST/collector.new"
find "$DEST/collector.new" -name __pycache__ -prune -exec rm -rf {} +
find "$DEST/collector.new" -name '*.bak*' -exec rm -f {} +
chown -R root:root "$DEST/collector.new"
chmod -R u=rwX,go=rX "$DEST/collector.new"
rm -rf "$DEST/collector.old"
if [ -d "$DEST/collector" ]; then mv "$DEST/collector" "$DEST/collector.old"; fi
mv "$DEST/collector.new" "$DEST/collector"
rm -rf "$DEST/collector.old"

if [ ! -x "$DEST/.venv/bin/python" ]; then
    step "Creating $DEST/.venv (uses the system Python packages)"
    python3 -m venv --system-site-packages --without-pip "$DEST/.venv"
fi
(cd "$DEST" && PYTHONDONTWRITEBYTECODE=1 "$DEST/.venv/bin/python" -c "import cryptography, pymodbus, serial, collector.pi_run") \
    || fail "Python packages missing for $DEST/.venv (cryptography, pymodbus, pyserial)"

step "Preparing $STATE"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 0700 "$STATE" "$STATE/physical"
install -d -m 0755 "$CONF"
chown "root:$USER_NAME" "$ENV_FILE"
chmod 0640 "$ENV_FILE"
cp -p "$ENV_FILE" "$ENV_FILE.bak-$(date +%Y%m%d%H%M%S)"

old_journal=$(setting CARE_INSPECTOR_PHYSICAL_JOURNAL)
if [ "$old_journal" != "$JOURNAL" ]; then
    if [ -n "$old_journal" ] && [ -f "$ROOT$old_journal" ] && [ ! -e "$ROOT$JOURNAL" ]; then
        step "Copying physical journal $old_journal -> $JOURNAL"
        python3 - "$ROOT$old_journal" "$ROOT$JOURNAL" <<'PY'
import sqlite3, sys
source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
source.backup(target)
if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
    raise SystemExit("journal copy failed its integrity check")
target.close()
source.close()
PY
        chown "$USER_NAME:$USER_NAME" "$ROOT$JOURNAL"
        chmod 0600 "$ROOT$JOURNAL"
    elif [ -n "$old_journal" ] && [ -f "$ROOT$old_journal" ]; then
        echo "    $JOURNAL already exists; leaving $old_journal unused"
    fi
    set_setting CARE_INSPECTOR_PHYSICAL_JOURNAL "$JOURNAL"
fi

old_targets=$(setting CARE_INSPECTOR_PRINTER_TARGETS)
if [ -n "$old_targets" ] && [ "$old_targets" != "$TARGETS" ]; then
    case "$old_targets" in
        /*) old_path="$ROOT$old_targets" ;;
        *)  old_path="$SRC/$old_targets" ;;
    esac
    if [ ! -e "$ROOT$TARGETS" ]; then
        [ -f "$old_path" ] || fail "printer list $old_targets not found"
        step "Copying printer list $old_targets -> $TARGETS"
        install -o root -g "$USER_NAME" -m 0640 "$old_path" "$ROOT$TARGETS"
    else
        echo "    $TARGETS already exists; leaving $old_targets unused"
    fi
    set_setting CARE_INSPECTOR_PRINTER_TARGETS "$TARGETS"
fi

step "Installing systemd units"
install -d -m 0755 "$UNIT_DIR" "$ROOT/etc/tmpfiles.d"
for unit in $ALL_UNITS; do
    install -m 0644 "$SRC/collector/systemd/$unit.service" "$UNIT_DIR/$unit.service"
done
install -m 0644 "$SRC/collector/systemd/care-inspector.tmpfiles.conf" \
    "$ROOT/etc/tmpfiles.d/care-inspector.conf"

if [ -z "$ROOT" ]; then
    systemd-tmpfiles --create /etc/tmpfiles.d/care-inspector.conf
    step "Read-only deployment preflight"
    (cd "$DEST" && PYTHONDONTWRITEBYTECODE=1 "$DEST/.venv/bin/python" \
        -m collector.pi_deployment_preflight --installed) \
        || fail "fix the preflight problems above, then run this script again"
fi
"$SYSTEMCTL" daemon-reload

step "Enabling and starting: $UNITS"
for unit in $OTHER_UNITS; do
    "$SYSTEMCTL" disable "$unit.service" 2>/dev/null || true
done
for unit in $UNITS; do
    "$SYSTEMCTL" enable --now "$unit.service"
done

echo
echo "Installed. Printer writes: ENABLE_PHYSICAL_COMMANDS=$(setting CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS)"
echo "Check:  systemctl status 'care-inspector-*' --no-pager"
if [ "$UNITS" = "$LINK_UNITS" ]; then
    echo "Logs:   journalctl -u care-inspector-pi-link -f"
else
    echo "Logs:   journalctl -u care-inspector-physical-commands -f"
fi
