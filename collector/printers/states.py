"""Printer-neutral vocabulary every driver reports in.

A driver translates its manufacturer's codes into these values; alerts,
the dashboard and configuration only ever see these, never vendor codes.
Adding a new printer means writing a driver that fills them in, nothing
else. backend/app/printer_states.py holds the same values (checked by a
test).

Measurement fields (see PrinterDriver.read_measurement):

  status            one of STATUSES, or unknown_<code> for a code the
                    driver does not recognise (never guessed).
  warning_active    True if the printer reports a warning, False if it
                    reports none, None/absent if the printer cannot say.
  remote_control    True if the printer accepts remote commands, False if
                    it is switched to local/offline on its own panel,
                    None/absent if unknown.
  ink_level_percent / makeup_level_percent
                    0-100 for printers that report percentages.
  ink_remaining_label / makeup_remaining_label
                    for printers that report levels: "empty", "full",
                    "level_<n>" or "unknown_<code>".
"""

STOPPED = "stopped"
STARTING = "starting"
READY = "ready"
PRINTING = "printing"
STOPPING = "stopping"
WARNING = "warning"
FAULT = "fault"
# The printer itself reports it is offline (not: no data received).
OFFLINE = "offline"

STATUSES = frozenset({
    STOPPED, STARTING, READY, PRINTING, STOPPING, WARNING, FAULT, OFFLINE,
})

# The jet is running: only then are ink pressure limits meaningful.
JET_RUNNING = frozenset({READY, PRINTING})

UNKNOWN_PREFIX = "unknown_"

RESERVOIR_EMPTY = "empty"
RESERVOIR_FULL = "full"


def unknown_status(code: int) -> str:
    return f"{UNKNOWN_PREFIX}0x{code:04X}"
