"""Printer-neutral vocabulary (same values as collector/printers/states.py).

Drivers translate manufacturer codes into these; alerts and the dashboard
only use these, so a new printer model needs no change here.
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


def normalized_status(value) -> str:
    """Lower-case status; missing -> 'unknown'."""
    text = str(value or "").strip().lower()
    return text or "unknown"


def is_known_status(status: str) -> bool:
    return status in STATUSES
