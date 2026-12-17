"""Printer settings (IP/port) for the link, and when they change.

CARE_INSPECTOR_PRINTER_CONFIG_SOURCE decides where they come from:

  cloud        set on the dashboard (Configuration page); delivered over the
               link itself, so this also works over NB-IoT, where the Pi has
               no other internet access.
  local        CARE_INSPECTOR_PRINTER_TARGETS file; an edit is noticed by
               its modification time.
  direct-link  the printer cabled straight to the Pi (unchanged).

A change never interrupts a running command: the link switches the printer
reader only between commands, and each command reads the settings once,
when it starts.
"""

from __future__ import annotations

import logging
import os
import threading

from .pi_printer_discovery import parse_targets

LOG = logging.getLogger(__name__)


class TargetSource:

    def __init__(self, backend_url, environ, *, get_target=None, stat=os.stat):
        from .pi_telemetry_service import get_single_target

        self.backend_url = backend_url
        self.environ = environ
        self.mode = environ.get(
            "CARE_INSPECTOR_PRINTER_CONFIG_SOURCE", "local",
        ).strip()
        self._get_single_target = get_target or get_single_target
        self._stat = stat
        self._lock = threading.Lock()
        self._changed = False

        # cloud: version and printers last delivered over the link.
        self.version = 0 if self.cloud else None
        self._printers = ()

        # local: file modification time when the settings were last read.
        self._file_mtime = None

    @property
    def cloud(self):
        return self.mode == "cloud"

    # --- reading ---------------------------------------------------------

    def get_target(self, backend_url=None, environ=None):
        """The one printer to use (same signature as get_single_target)."""
        if self.cloud:
            with self._lock:
                printers = self._printers
            if len(printers) != 1:
                raise ValueError("No printer settings received from the dashboard")
            return printers[0]

        if self.mode == "local" and self._file_mtime is None:
            self._file_mtime = self._mtime()  # baseline for take_change
        return self._get_single_target(self.backend_url, self.environ)

    # --- changes ---------------------------------------------------------

    def apply(self, delivered):
        """Settings delivered over the link (cloud mode only)."""
        if not self.cloud or delivered is None:
            return
        version = delivered["version"]
        try:
            printers = tuple(parse_targets({"printers": delivered["printers"]}))
        except (ValueError, TypeError) as exc:
            # Keep the printer in use; remember the version so the server
            # does not resend the same unusable settings on every exchange.
            LOG.error("Printer settings version %d not usable: %s",
                      version, exc)
            self.version = version
            return

        with self._lock:
            self._printers = printers
            self.version = version
            self._changed = True

        LOG.warning(
            "Printer settings version %d received: %s", version,
            ", ".join(f"{t.host}:{t.port}" for t in printers) or "no printer",
        )

    def take_change(self):
        """True once after the settings changed (call between commands)."""
        if self.mode == "local" and self._file_mtime is not None:
            mtime = self._mtime()
            if mtime != self._file_mtime:
                self._file_mtime = mtime
                LOG.warning("Printer settings file changed")
                return True

        with self._lock:
            changed, self._changed = self._changed, False
        return changed

    def _mtime(self):
        filename = self.environ.get("CARE_INSPECTOR_PRINTER_TARGETS", "").strip()
        if not filename:
            return None
        try:
            return self._stat(filename).st_mtime_ns
        except OSError:
            return None
