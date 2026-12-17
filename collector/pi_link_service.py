"""Real-time Pi link: one process, one kept-open connection, everything.

Replaces the three polling services (cloud heartbeat, telemetry, physical
worker) when installed with `install-pi-services.sh link`. They cannot share
one kept-open TLS connection, so one process owns the modem and does all
three over it:

  loop:  read printer -> signed exchange (reading + finished results)
         -> server holds the request until a command is queued or the
            interval ends -> command handed to the existing worker thread

The worker is the existing, unchanged path (journal claim, commissioning
gates, identity check, HitachiModbusPrinter.start()/stop(), readback,
persisted outcome). It never runs a command twice and never re-sends a
write; its signed result goes out with the next exchange, which starts as
soon as the result is stored.

Run:  python3 -m collector.pi_run link
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import signal
import ssl
import threading
import time
from typing import NamedTuple

from .pi_link_client import LinkClient, confirmed_acknowledgements
from .pi_link_crypto import MAX_LINK_ACKS, MAX_LINK_WAIT_SECONDS
from .pi_operation_journal import (
    mark_physical_acknowledged,
    pending_physical_acknowledgements,
    recover_interrupted_physical_operations,
)
from .pi_link_targets import TargetSource
from .pi_physical_service import (
    PhysicalJournalError,
    execute_physical_command,
    load_physical_settings,
    process_physical_command,
)

LOG = logging.getLogger(__name__)

PERMANENT_FAILURE_EXIT_CODE = 78
DEFAULT_INTERVAL_SECONDS = 8
PRINTER_LOCK_SECONDS = 10
# While a command runs, check every few seconds so its result is sent
# moments after it is known.
EXECUTION_CHECK_SECONDS = 2
RETRY_DELAYS = (1, 2, 5, 10, 30)

FATAL_ERRORS = (
    PermissionError, FileNotFoundError, ValueError,
    PhysicalJournalError, ssl.SSLCertVerificationError,
)
TRANSIENT_ERRORS = (
    ConnectionError, TimeoutError, OSError, RuntimeError, ssl.SSLError,
)


class LinkSettings(NamedTuple):
    backend_url: str
    interval: int
    physical: bool
    physical_settings: object


def load_link_settings(environ=None):
    from .pi_cloud_service import load_service_settings

    env = os.environ if environ is None else environ
    backend_url, _ = load_service_settings(env)

    mode = env.get("CARE_INSPECTOR_TRANSPORT", "https").strip().lower()
    if mode not in ("https", "sim7028"):
        raise ValueError("Unsupported cloud transport")
    if mode == "sim7028" and not backend_url.startswith("https://"):
        raise ValueError("SIM7028 requires HTTPS")

    try:
        interval = int(env.get(
            "CARE_INSPECTOR_LINK_INTERVAL_SECONDS",
            str(DEFAULT_INTERVAL_SECONDS),
        ))
    except ValueError as exc:
        raise ValueError("Link interval must be a whole number") from exc
    if not 3 <= interval <= MAX_LINK_WAIT_SECONDS:
        raise ValueError(
            f"Link interval must be 3-{MAX_LINK_WAIT_SECONDS} seconds"
        )

    physical = env.get(
        "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY", "0"
    ) == "1"

    return LinkSettings(
        backend_url, interval, physical,
        load_physical_settings(env) if physical else None,
    )


def process_with_targets(targets):
    """Command processing that reads printer settings from the link."""
    if targets is None:
        return process_physical_command
    execute = functools.partial(
        execute_physical_command, get_target=targets.get_target,
    )
    return functools.partial(process_physical_command, execute=execute)


class PhysicalWorker:
    """Runs one fetched command at a time, off the link thread."""

    def __init__(self, settings, environ, *, process=process_physical_command):
        self.settings = settings
        self.environ = environ
        self.process = process
        self.thread = None
        self.command_id = None
        self.error = None
        self.done = threading.Event()
        self.done.set()

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, command):
        self.command_id = command["command_id"]
        self.done.clear()
        self.thread = threading.Thread(
            target=self._run, args=(command,),
            name="physical-command", daemon=False,
        )
        self.thread.start()

    def _run(self, command):
        try:
            self.process(command, self.settings, self.environ)
        except BaseException as exc:  # reported to the link thread
            self.error = exc
        finally:
            self.done.set()

    def check(self):
        """Re-raise a journal fault from the worker on the link thread."""
        if self.error is not None:
            error, self.error = self.error, None
            raise error

    def wait(self, timeout):
        return self.done.wait(timeout)

    def join(self):
        if self.thread is not None:
            self.thread.join()


class PrinterReader:
    """Fresh printer readings for each exchange; None while unreachable."""

    def __init__(self, backend_url, environ, *,
                 get_target=None, identify=None, read=None):
        from .pi_telemetry_service import (
            get_single_target,
            identify_single_printer,
            read_printer_once,
        )

        self.backend_url = backend_url
        self.environ = environ
        self.get_target = get_target or get_single_target
        self.identify = identify or identify_single_printer
        self.read_once = read or read_printer_once
        self.target = None
        self.printer_id = None
        self.failures = 0

    def reset(self):
        """Use the printer settings afresh (they changed)."""
        self.target = None
        self.printer_id = None

    def _identify(self):
        from .printer_access import printer_access_sync

        if self.target is None:
            self.target = self.get_target(self.backend_url, self.environ)
        with printer_access_sync(self.environ, timeout=PRINTER_LOCK_SECONDS):
            self.printer_id = self.identify(self.target)
        LOG.info("Printer identified: %s", self.printer_id)

    def read(self):
        from pymodbus.exceptions import ConnectionException, ModbusIOException

        from .pi_telemetry_client import normalize_measurement
        from .printer_access import printer_access

        try:
            if self.printer_id is None:
                self._identify()

            reading = asyncio.run(self.read_once(
                self.target, self.printer_id,
                access=lambda: printer_access(
                    self.environ, timeout=PRINTER_LOCK_SECONDS,
                ),
            ))
            normalize_measurement(reading)
        except (PermissionError, FileNotFoundError):
            raise
        except (
            ValueError, ConnectionError, TimeoutError, OSError,
            RuntimeError, ModbusIOException, ConnectionException,
        ) as exc:
            self.failures += 1
            if self.failures == 1 or self.failures % 30 == 0:
                LOG.warning(
                    "Printer reading unavailable (%d in a row): %s",
                    self.failures, type(exc).__name__,
                )
            return None

        if self.failures:
            LOG.info("Printer reading restored")
        self.failures = 0
        return reading


class PiLink:

    def __init__(self, settings, environ, *, client, session, reader,
                 worker=None, clock=time.monotonic, targets=None):
        self.settings = settings
        self.environ = environ
        self.client = client
        self.session = session
        self.reader = reader
        self.targets = targets
        self.worker = worker or (
            PhysicalWorker(
                settings.physical_settings, environ,
                process=process_with_targets(targets),
            )
            if settings.physical else None
        )
        self.clock = clock
        self.reported = set()

    @property
    def executing(self):
        return self.worker is not None and self.worker.busy

    def pending_acks(self):
        if self.settings.physical_settings is None:
            return []
        return pending_physical_acknowledgements(
            self.settings.physical_settings.journal, with_detail=True,
        )[:MAX_LINK_ACKS]

    def step(self):
        """One exchange. Returns the server's reply."""
        if self.worker is not None:
            self.worker.check()

        acks = self.pending_acks()
        reading = self.reader.read()
        executing = self.executing

        reply = self.client.exchange(
            reading=reading,
            acks=acks,
            wait_seconds=0 if executing else self.settings.interval,
            physical=self.settings.physical,
            target_version=(
                self.targets.version
                if self.targets is not None and self.targets.cloud else None
            ),
        )

        if self.targets is not None:
            self.targets.apply(reply.get("targets"))

        confirmed, refused = confirmed_acknowledgements(acks, reply["acks"])
        for command_id in confirmed:
            if not mark_physical_acknowledged(
                self.settings.physical_settings.journal, command_id,
            ):
                raise PhysicalJournalError("Could not persist acknowledgement")
            LOG.info("Physical result acknowledged: %s", command_id)

        for command_id, error in refused:
            if command_id not in self.reported:
                self.reported.add(command_id)
                LOG.error("Server did not accept result for %s: %s",
                          command_id, error)

        if reading is not None and reply.get("telemetry") != "stored":
            LOG.warning("Reading not stored by the server: %s",
                        reply.get("telemetry"))

        # New printer settings take effect between commands, never during.
        if (
            self.targets is not None
            and not self.executing
            and self.targets.take_change()
        ):
            self.reader.reset()

        for command in reply["commands"]:
            if self.worker is None:
                break
            if command["command_id"] == self.worker.command_id:
                continue  # sent again while it runs (or already handled)
            if self.worker.busy:
                continue
            LOG.warning("Physical command received: %s %s",
                        command["command"], command["command_id"])
            self.worker.start(command)

        return reply

    def run(self, stop):
        if self.settings.physical_settings is not None:
            for command_id, result in recover_interrupted_physical_operations(
                self.settings.physical_settings.journal
            ):
                LOG.warning("Interrupted physical command resolved as %s: %s",
                            result, command_id)

        failures = 0

        try:
            while not stop.is_set():
                started = self.clock()

                try:
                    self.step()
                except FATAL_ERRORS:
                    raise
                except TRANSIENT_ERRORS as exc:
                    delay = RETRY_DELAYS[min(failures, len(RETRY_DELAYS) - 1)]
                    failures += 1
                    LOG.warning("Link interrupted: %s: %s; reconnecting in %ss",
                                type(exc).__name__, exc, delay)
                    self.client.reset()
                    self.session.close()
                    stop.wait(delay)
                    continue

                if failures:
                    LOG.info("Link restored")
                failures = 0

                if self.executing:
                    self.worker.wait(EXECUTION_CHECK_SECONDS)
                    continue

                # Keep the interval when the server answered at once
                # (no command channel, or a result was just sent).
                remaining = self.settings.interval - (self.clock() - started)
                if remaining > 0:
                    stop.wait(remaining)
        finally:
            if self.worker is not None and self.worker.busy:
                LOG.warning("Waiting for the running physical command to finish")
                self.worker.join()
            self.session.shutdown()


def build_link(environ=None):
    from .pi_identity import hardware_serial
    from .pi_pairing_agent import DEFAULT_KEY_PATH, load_or_create_private_key
    from .transports.link_session import open_link_session

    env = os.environ if environ is None else environ
    settings = load_link_settings(env)

    if not DEFAULT_KEY_PATH.is_file():
        raise FileNotFoundError("Registered Pi signing key missing")
    serial = hardware_serial()
    if not serial:
        raise RuntimeError("Raspberry Pi hardware ID unavailable")

    session = open_link_session(settings.backend_url, env)
    client = LinkClient(
        "pi-" + serial, load_or_create_private_key(DEFAULT_KEY_PATH),
        session.post_json,
    )
    targets = TargetSource(settings.backend_url, env)
    reader = PrinterReader(
        settings.backend_url, env, get_target=targets.get_target,
    )
    return PiLink(
        settings, env, client=client, session=session, reader=reader,
        targets=targets,
    )


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    stop = threading.Event()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    try:
        link = build_link()
        LOG.info(
            "Pi link started: interval %ss, physical commands %s",
            link.settings.interval, "on" if link.settings.physical else "off",
        )
        link.run(stop)
    except FATAL_ERRORS as exc:
        LOG.error("Pi link requires review: %s: %s", type(exc).__name__, exc)
        raise SystemExit(PERMANENT_FAILURE_EXIT_CODE) from exc


if __name__ == "__main__":
    main()
