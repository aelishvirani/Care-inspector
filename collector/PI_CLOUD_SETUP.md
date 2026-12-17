# Raspberry Pi signed cloud heartbeat — deployment draft

Status: macOS unit tests only; not yet installed or tested on real Raspberry Pi hardware.

## Preconditions

- Technician explicitly registered this Pi through Care-Inspector → Raspberry Pi → Connect
- The Pi retains the exact Ed25519 key used during BLE registration
- `/var/lib/care-inspector/pi-ed25519.key` exists and is accessible only to the dedicated service account (0600)
- The Pi has outbound access to the MFG backend over HTTPS with a valid certificate
- The Linux image has Python 3 and `cryptography` installed

**Do not use the developer laptop's localhost URL on a remote Pi.**

## Prepare the Pi

Install the source to `/opt/care-inspector` and configure the service account (`careinspector`) with key-file read permissions. Verify with MFG IT before production installation.

Create `/etc/care-inspector/pi-cloud.env` (root-owned, 0640, readable by the service account):

```ini
CARE_INSPECTOR_BACKEND_URL=https://care.example.org
CARE_INSPECTOR_PI_HEARTBEAT_SECONDS=60
```

Replace the example domain with MFG's actual HTTPS deployment URL. No secret/token is needed in this file; the private key stays on the Pi.

Review `collector/systemd/care-inspector-cloud-heartbeat.service`, then install it to `/etc/systemd/system/`.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now care-inspector-cloud-heartbeat.service
sudo systemctl status care-inspector-cloud-heartbeat.service
```

The service begins at boot, makes a fresh key-signed authentication request each minute, and backs off after transient network failures.

## Backend

A successful proof updates `pi_heartbeats.last_authenticated_at`. A Technician/Admin can inspect signed check-in timestamps through `GET /api/pi-auth/devices`.

This is **proof of a recent signed check-in, not a continuously open socket, telemetry session, or printer connection**. It does not yet register discovered printer inventory, receive remote configuration, or authorize commands.

**Never install the service on a production Pi until the BLE registration and cloud pairing flow has been tested on that actual device and its private key can be securely retained.**

## Automatic startup (cloud, telemetry, physical worker)

Fill in `/etc/care-inspector/pi-cloud.env` (from `collector/systemd/pi-cloud.env.example`), stop every manual `pi_run` with Ctrl+C, then from the checkout:

```bash
cd ~/Care-inspector && sudo sh collector/systemd/install-pi-services.sh
```

The script copies `collector/` to `/opt/care-inspector` (root-owned, venv using the system packages), moves the printer list to `/etc/care-inspector/printer-targets.json` and the physical journal to `/var/lib/care-inspector/physical/journal.sqlite3` (SQLite backup copy; the old file is left in place), runs the read-only preflight, then enables and starts the three units. Re-run it after every `git pull` to deploy the new code. Do not run `pi_run` by hand while the services are running.

Printer writes still follow only `CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS` and `CARE_INSPECTOR_PHYSICAL_COMMISSIONED`; after changing the file, `sudo systemctl restart care-inspector-physical-commands`. A restart never restarts the printer or re-sends a command.

## Real-time link (one connection instead of three services)

The three services above each open a new modem TCP + TLS connection for
every request (about 13 s each over NB-IoT, two per action). The link keeps
one connection open and sends everything over it:

    cd ~/Care-inspector && sudo sh collector/systemd/install-pi-services.sh link

- One signed exchange every `CARE_INSPECTOR_LINK_INTERVAL_SECONDS` (default
  8, range 3-20) carries the latest reading and finished Start/Stop results.
- The server holds each exchange open until a command is queued, so a
  dashboard click reaches the Pi in about one network round trip.
- Every exchange is signed with the registered Pi key over a single-use
  server nonce; the reply hands out the next nonce (no extra round trip).
- Start/Stop still runs through the same worker, journal, commissioning
  gates and readback. A command is never executed twice and a write is
  never re-sent.
- Mobile data: roughly 15-20 MB a day at 8 s, about half at 20 s.

### Printer IP/port from the dashboard (no restart)

`CARE_INSPECTOR_PRINTER_CONFIG_SOURCE=cloud` is the default. Until the
printer is saved on the dashboard, the Pi reads the
`CARE_INSPECTOR_PRINTER_TARGETS` file, so a new Pi shows its printer right
after installation.

To change the IP/port later: Dashboard, Configuration, select the printer,
panel "Printer connection (Raspberry Pi)", enter IP and port, save. The
change reaches the Pi with its next exchange; the Pi switches between
commands, never during one (log: "Printer settings version N received").
From then on the dashboard settings are used and the file is ignored. The
settings travel inside the signed link, so this works over NB-IoT.

With `local`, only the file is used; edits to it are picked up without a
restart.

Logs: `journalctl -u care-inspector-pi-link -f`.
Back to the three separate services:
`sudo sh collector/systemd/install-pi-services.sh` (no argument).

## Custom commands (Configuration page: name + hex)

Admins and Technicians can add a command per printer as a name and the hex
of a Modbus register write, then run it with "Execute" next to the
"Commands..." dropdown. The Pi adds the Modbus TCP header itself.

    06 AAAA VVVV               write value VVVV to holding register AAAA
    10 AAAA NNNN BB VVVV...    write NNNN (1-16) registers, BB = 2 x NNNN

Example: `06 24 94 00 01` writes 1 to register 0x2494 (UX remote stop).
Register numbers and values come from the printer's Modbus manual.

The Pi writes only to registers listed in its env file, set once per
printer (empty = no custom command runs):

    CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS=0x2494,0x2490-0x24A0

A custom command uses the same path as Start/Stop: Admin/Technician only,
CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS=1, printer identity check, journal
(never sent twice, never retried) and an audit entry. It works while the
printer shows a fault (to clear errors). The dashboard reports "sent, the
printer accepted it"; its effect is not read back.

## Alerts and printer states (any printer model)

Every driver translates its manufacturer's codes into one shared
vocabulary (`collector/printers/states.py`, mirrored in
`backend/app/printer_states.py`). Alerts only look at that vocabulary, so a
new printer model needs a new driver and nothing else.

| Alert | When |
|---|---|
| `printer_fault` | status `fault` (Hitachi UX: operation register 0x4B) |
| `printer_warning` | status `warning`, or the printer reports a warning (Hitachi UX: register 0x0003 not 0x30) |
| `printer_state_unknown` | a code the driver does not know, e.g. `unknown_0x0034`; never shown as healthy |
| `printer_remote_off` | the printer's own Online switch is off; remote commands are refused |
| `pressure_low` / `pressure_high` | only while the jet runs (`ready`, `printing`), using the configured limits |
| `temperature_low` / `temperature_high` | configured limits |
| `ink_low` / `makeup_low` | printers reporting % (configured threshold) |
| `ink_empty` / `makeup_empty` | % reaches 0, or a level printer reports `empty` (Hitachi UX: 0x0E) |
| `offline` | no reading within the offline timeout; for Raspberry Pi printers at least 45 s is applied, since the link reports about every 13 s |

The Pi sends `warning_active` and `remote_control` only to a backend that
announces the `printer_signals` feature, so the MacBook and the Pi can be
updated in either order.
