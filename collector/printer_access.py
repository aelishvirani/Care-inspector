"""Exclusive local Modbus access to the configured printer.

Telemetry and the physical command worker run as separate processes. The
printer has shown intermittent TCP availability, and a remote-operation write
must never interleave with a telemetry session. Both therefore hold this
advisory file lock for the whole connect..disconnect Modbus session.

The lock never wraps cloud (SIM7028) traffic: Modbus is always closed before
HTTPS transmission, as the telemetry service already does.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path


def default_printer_lock_path() -> Path:
    # /run/lock is tmpfs on Raspberry Pi OS and shared with the modem lock.
    # Development machines without it (macOS) fall back to the temp dir.
    if Path("/run/lock").is_dir():
        return Path("/run/lock/care-inspector/printer.lock")
    return Path(tempfile.gettempdir()) / "care-inspector-printer.lock"


def printer_lock_path(environ=None) -> Path:
    env = os.environ if environ is None else environ
    configured = env.get("CARE_INSPECTOR_PRINTER_LOCK", "").strip()
    if configured:
        return Path(configured)
    # Same directory as an explicitly configured, already working modem lock.
    modem = env.get("CARE_INSPECTOR_MODEM_LOCK", "").strip()
    if modem:
        return Path(modem).expanduser().parent / "care-inspector-printer.lock"
    return default_printer_lock_path()


def _acquire(handle, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError("Printer Modbus access is busy")
            time.sleep(0.25)


@contextmanager
def printer_access_sync(environ=None, timeout: float = 180):
    if timeout < 0:
        raise ValueError("Invalid lock timeout")
    path = printer_lock_path(environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        _acquire(handle, timeout)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@asynccontextmanager
async def printer_access(environ=None, timeout: float = 180):
    """Async variant; waiting happens off the event loop."""
    if timeout < 0:
        raise ValueError("Invalid lock timeout")
    path = printer_lock_path(environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Closing the descriptor always releases the lock, including after a
    # cancelled acquisition that completed in its worker thread.
    with open(path, "a") as handle:
        await asyncio.to_thread(_acquire, handle, timeout)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
