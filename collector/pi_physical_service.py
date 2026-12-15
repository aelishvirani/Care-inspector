"""Secure physical printer command worker (Start/Stop).

Flow per command (one exclusive Modbus session, never during cloud I/O):

  signed fetch -> persistent claim -> local policy and commissioning gates
  -> printer lock -> connect -> identity (model, inventory ID, serial)
  -> readiness -> expiry recheck -> durable "transmitting" marker
  -> existing HitachiModbusPrinter.start()/stop() -> state readback
  -> disconnect -> persistent outcome -> signed acknowledgement

A write is never retried. Anything that may have reached the printer
without a confirmed result is reported as uncertain, and the backend blocks
further physical delivery until an administrator resolves it.

Run continuously:  python3 -m collector.pi_physical_service
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import ssl
import threading
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import NamedTuple

from .pi_command_client import (
    fetch_physical_from_pi,
    acknowledge_physical_from_pi,
)
from .pi_operation_policy import (
    validate_operation,
    validate_command_target,
)
from .pi_operation_journal import (
    claim_physical_command,
    complete_physical_operation,
    mark_physical_acknowledged,
    mark_physical_transmission,
    pending_physical_acknowledgements,
    recover_interrupted_physical_operations,
)
from .transports.cloud_transaction import cloud_transaction

LOG = logging.getLogger(__name__)

PERMANENT_FAILURE_EXIT_CODE = 78

SUPPORTED_MODELS = frozenset({"UX-D150W"})

# Hitachi TUP-I, UX input registers. Only codes observed on the test
# printer are interpreted; everything else stays "unknown".
UX_ONLINE = 0x0031
UX_RECEPTION_POSSIBLE = 0x0031
UX_STOPPED = 0x0030
UX_ACTIVE_OBSERVED = 0x0031
UX_FAULT = 0x004B
UX_NO_WARNING = 0x0030

# Readback after a write. The printer lock is released between polls so
# telemetry keeps reporting (otherwise the dashboard shows a false OFFLINE).
READBACK_POLL_SECONDS = 5.0
PRINTER_LOCK_TIMEOUT_SECONDS = 30


class PhysicalJournalError(Exception):
    """The local journal could not persist state; stop processing."""


class PhysicalRejected(PermissionError):
    """Definite refusal before any printer write was transmitted."""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


class PhysicalOutcome(NamedTuple):
    state: str
    result: str
    detail: str = ""


class PhysicalSettings(NamedTuple):
    backend_url: str
    device_id: str
    journal: Path


class Commissioning(NamedTuple):
    serial_number: str
    ready_statuses: frozenset
    verify_seconds: float


def rejected(detail):
    return PhysicalOutcome("failed", "physical_rejected", detail)


def load_physical_settings(environ=None):
    env = os.environ if environ is None else environ

    backend_url = env.get("CARE_INSPECTOR_BACKEND_URL", "").strip()
    device_id = env.get("CARE_INSPECTOR_PHYSICAL_DEVICE_ID", "").strip()
    journal = env.get("CARE_INSPECTOR_PHYSICAL_JOURNAL", "").strip()

    if not backend_url.startswith("https://"):
        raise ValueError("HTTPS is required")

    if not device_id or not journal:
        raise ValueError("Physical device and journal are required")

    db_path = Path(journal).expanduser()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    return PhysicalSettings(backend_url, device_id, db_path)


def _parse_status_codes(value):
    codes = set()

    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        code = int(item, 16) if item.lower().startswith("0x") else int(item)
        if not 0 <= code <= 0xFFFF:
            raise ValueError("Invalid UX status code")
        codes.add(code)

    if codes & {UX_STOPPED, UX_FAULT}:
        raise ValueError("Ready status cannot be stopped or fault")

    return frozenset(codes)


def physical_commissioning(environ, operation):
    """Machine-specific values recorded during supervised commissioning."""
    env = os.environ if environ is None else environ

    if env.get("CARE_INSPECTOR_PHYSICAL_COMMISSIONED", "0") != "1":
        raise PhysicalRejected("not_commissioned")

    serial = env.get("CARE_INSPECTOR_PHYSICAL_SERIAL", "").strip()

    if not serial.isdigit():
        raise PhysicalRejected("serial_not_commissioned")

    try:
        ready = _parse_status_codes(
            env.get("CARE_INSPECTOR_UX_READY_STATUS", "")
        )
        verify_seconds = float(
            env.get("CARE_INSPECTOR_PHYSICAL_VERIFY_SECONDS", "90")
        )
    except ValueError:
        raise PhysicalRejected("invalid_commissioning_values")

    if not 5 <= verify_seconds <= 600:
        raise PhysicalRejected("invalid_commissioning_values")

    # Start can only be verified against an independently observed code.
    if operation == "start" and not ready:
        raise PhysicalRejected("ready_status_not_commissioned")

    return Commissioning(serial, ready, verify_seconds)


def validate_physical_request(command, expected_device_id, environ=None):
    if command.get("mode") != "physical":
        raise PhysicalRejected("invalid_command_mode")

    if command.get("physical_execution") is not False:
        raise PhysicalRejected("unexpected_execution_flag")

    operation = {
        "physical_start": "start",
        "physical_stop": "stop",
        "physical_custom": "custom",
    }.get(command.get("command"))

    if operation is None:
        raise PhysicalRejected("unsupported_command")

    try:
        validate_command_target(command, expected_device_id)
    except PermissionError as exc:
        raise PhysicalRejected(
            "expired_before_transmission"
            if "expired" in str(exc).lower()
            else "printer_identity_mismatch"
        )
    except (ValueError, KeyError, TypeError):
        raise PhysicalRejected("invalid_command")

    try:
        validate_operation(operation, environ)
    except PermissionError:
        raise PhysicalRejected("physical_execution_disabled")

    return operation


def custom_write_for(command, environ):
    """The checked register write of a custom command, or PhysicalRejected.

    Every register must be in CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS, set
    once per printer from its manual. Empty means no custom command runs.
    """
    from .pi_custom_command import (
        parse_modbus_write,
        parse_register_allowlist,
        registers_allowed,
    )

    env = os.environ if environ is None else environ

    try:
        write = parse_modbus_write(command.get("hex_code"))
    except (ValueError, TypeError):
        raise PhysicalRejected("invalid_custom_command")

    try:
        allowlist = parse_register_allowlist(
            env.get("CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS", "")
        )
    except ValueError:
        raise PhysicalRejected("invalid_commissioning_values")

    if not registers_allowed(write, allowlist):
        raise PhysicalRejected("custom_register_not_allowed")

    return write


def classify_ux_operation(operation_status, ready_statuses=frozenset()):
    """Conservative interpretation of observed UX-D150W states."""
    if operation_status == UX_STOPPED:
        return "stopped"
    if operation_status in ready_statuses:
        return "ready"
    if operation_status == UX_ACTIVE_OBSERVED:
        return "active_unverified"
    if operation_status == UX_FAULT:
        return "fault"
    return "unknown"


def verify_operation_readiness(status, operation, ready_statuses=frozenset()):
    """Return "ready" or "already_in_state"; raise PhysicalRejected."""
    if operation not in {"start", "stop"}:
        raise PhysicalRejected("unsupported_command")

    if status.get("model_name") not in SUPPORTED_MODELS:
        raise PhysicalRejected("model_not_supported")

    if status.get("online") is not True:
        raise PhysicalRejected("printer_offline")

    if status.get("reception_possible") is not True:
        raise PhysicalRejected("reception_unavailable")

    state = status.get("operation_state")

    if state == "fault":
        raise PhysicalRejected("printer_fault")

    if state == "unknown":
        raise PhysicalRejected("operation_state_unknown")

    # Nothing is transmitted for a printer that is already stopped.
    if operation == "stop" and state == "stopped":
        return "already_in_state"

    if status.get("warning_status_raw") != UX_NO_WARNING:
        raise PhysicalRejected("warning_active")

    if operation == "start":
        if state == "ready":
            return "already_in_state"
        if state != "stopped":
            raise PhysicalRejected("printer_not_stopped")
        return "ready"

    return "ready"


async def read_operation_status(driver, ready_statuses=frozenset()):
    connection, reception, operation, warning = (
        await driver._read_input_registers(0x0000, 4)
    )
    return {
        "online": connection == UX_ONLINE,
        "reception_possible": reception == UX_RECEPTION_POSSIBLE,
        "operation_status_raw": operation,
        "operation_state": classify_ux_operation(operation, ready_statuses),
        "warning_status_raw": warning,
    }


async def verify_printer_for_command(
    driver, target, expected_device_id, commissioning,
):
    """Identity and readiness on an already connected driver.

    The inventory ID is derived with the same function as signed discovery,
    from the identity read on this very connection.
    """
    from .printer_detection import detect_configured_printers

    identity = await driver.read_identity()
    model = str(identity.get("model_name") or "").strip()
    serial = str(identity.get("serial_number") or "").strip()

    if model not in SUPPORTED_MODELS:
        raise PhysicalRejected("model_not_supported")

    inventory = detect_configured_printers(
        [target],
        {target.protocol: lambda _target: {
            "model_name": model, "serial_number": serial,
        }},
    )

    if len(inventory) != 1 or inventory[0]["device_id"] != expected_device_id:
        raise PhysicalRejected("printer_identity_mismatch")

    if serial != commissioning.serial_number:
        raise PhysicalRejected("serial_not_commissioned")

    status = await read_operation_status(driver, commissioning.ready_statuses)
    status.update({
        "device_id": expected_device_id,
        "model_name": model,
        "serial_number": serial,
    })
    return status


async def verify_operation_result(
    read_status, operation, commissioning,
    *, sleep=asyncio.sleep, monotonic=time.monotonic,
):
    """Read back the printer state after an accepted write. Never re-sends.

    read_status() opens its own short printer session for each poll.
    """
    targets = (
        {UX_STOPPED} if operation == "stop"
        else set(commissioning.ready_statuses)
    )
    deadline = monotonic() + commissioning.verify_seconds
    code = None

    while True:
        await sleep(READBACK_POLL_SECONDS)

        try:
            status = await read_status()
        except Exception as exc:
            LOG.warning("Readback poll failed: %s", type(exc).__name__)
            status = None

        if status is not None:
            code = status["operation_status_raw"]

            if status["online"] and code in targets:
                return PhysicalOutcome(
                    "completed", "physical_verified",
                    f"{'stopped' if operation == 'stop' else 'ready'}_{code:04x}",
                )

            if code == UX_FAULT:
                return PhysicalOutcome(
                    "uncertain", "physical_accepted_unverified",
                    "fault_after_write",
                )

        if monotonic() >= deadline:
            return PhysicalOutcome(
                "uncertain", "physical_accepted_unverified",
                "readback_failed" if code is None
                else f"readback_timeout_{code:04x}",
            )


async def _execute_session(
    command, operation, target, settings, commissioning, db_path,
    *, build_driver, sleep, monotonic, custom_write=None,
):
    from .printers.hitachi_modbus import (
        HitachiModbusPrinter,
        RemoteOperationNotSent,
        RemoteOperationRefused,
    )

    driver = build_driver(target, printer_id=settings.device_id)

    if type(driver) is not HitachiModbusPrinter:
        return rejected("unsupported_driver")

    try:
        # Pre-transmission: every failure here is a definite rejection.
        try:
            if await driver.connect() is not True:
                return rejected("printer_unreachable")

            status = await verify_printer_for_command(
                driver, target, settings.device_id, commissioning
            )
            # A custom write (e.g. clearing an error) must also work while
            # the printer shows a fault, so only identity is checked.
            readiness = "ready" if operation == "custom" else (
                verify_operation_readiness(
                    status, operation, commissioning.ready_statuses
                )
            )
        except PhysicalRejected as exc:
            return rejected(exc.detail)
        except Exception as exc:
            LOG.warning("Printer verification failed: %s", type(exc).__name__)
            return rejected("printer_read_failed")

        if readiness == "already_in_state":
            return PhysicalOutcome(
                "completed", "physical_already_in_state",
                "already_stopped" if operation == "stop" else "already_ready",
            )

        try:
            validate_command_target(command, settings.device_id)
        except PermissionError:
            return rejected("expired_before_transmission")

        if not mark_physical_transmission(db_path, command["command_id"]):
            raise PhysicalJournalError("Transmission marker not persisted")

        # Transmission through the existing driver. Never retried.
        LOG.warning(
            "Transmitting physical %s: %s", operation, command["command_id"]
        )
        try:
            if operation == "custom":
                await driver.write_holding_registers(
                    custom_write.address, custom_write.values
                )
            else:
                await getattr(driver, operation)()
        except RemoteOperationNotSent:
            return rejected("printer_offline_at_transmission")
        except RemoteOperationRefused:
            return PhysicalOutcome(
                "failed", "physical_refused", "modbus_exception_response"
            )
        except Exception as exc:
            LOG.error("Write outcome unknown: %s", type(exc).__name__)
            return PhysicalOutcome(
                "uncertain", "physical_uncertain", "write_response_lost"
            )

        if operation == "custom":
            # Accepted by the printer. No readback is defined for a custom
            # write, so it is reported as written, never as verified.
            return PhysicalOutcome(
                "completed", "physical_written",
                f"written_{custom_write.address:04x}",
            )

        # Written. Verification runs after the lock is released.
        return None

    finally:
        await driver.disconnect()


async def _read_status_session(
    target, settings, commissioning, environ, *, build_driver, access,
):
    """One short, exclusive, read-only printer session for a readback poll."""
    async with access(environ, timeout=PRINTER_LOCK_TIMEOUT_SECONDS):
        driver = build_driver(target, printer_id=settings.device_id)
        try:
            if await driver.connect() is not True:
                raise ConnectionError("Printer unavailable for readback")
            return await read_operation_status(
                driver, commissioning.ready_statuses
            )
        finally:
            await driver.disconnect()


async def execute_physical_command(
    command, settings, environ, *, db_path,
    get_target=None, build_driver=None, access=None,
    sleep=asyncio.sleep, monotonic=time.monotonic,
):
    """Process one claimed command and return its PhysicalOutcome."""
    from .pi_driver_registry import build_pi_driver
    from .pi_telemetry_service import get_single_target
    from .printer_access import printer_access

    get_target = get_target or get_single_target
    build_driver = build_driver or build_pi_driver
    access = access or printer_access

    try:
        operation = validate_physical_request(
            command, settings.device_id, environ
        )
        commissioning = physical_commissioning(environ, operation)
        custom_write = (
            custom_write_for(command, environ)
            if operation == "custom" else None
        )
    except PhysicalRejected as exc:
        return rejected(exc.detail)

    try:
        target = await asyncio.to_thread(
            get_target, settings.backend_url, environ
        )
    except Exception as exc:
        LOG.warning("Printer target unavailable: %s", type(exc).__name__)
        return rejected("printer_target_unavailable")

    async with AsyncExitStack() as stack:
        try:
            await stack.enter_async_context(
                access(environ, timeout=PRINTER_LOCK_TIMEOUT_SECONDS)
            )
        except Exception:
            return rejected("printer_access_busy")

        outcome = await _execute_session(
            command, operation, target, settings, commissioning, db_path,
            build_driver=build_driver, sleep=sleep, monotonic=monotonic,
            custom_write=custom_write,
        )

    if outcome is not None:
        return outcome

    return await verify_operation_result(
        lambda: _read_status_session(
            target, settings, commissioning, environ,
            build_driver=build_driver, access=access,
        ),
        operation, commissioning, sleep=sleep, monotonic=monotonic,
    )


def flush_physical_acknowledgements(
    settings, environ, *, acknowledge, transaction,
):
    for command_id, result, detail in pending_physical_acknowledgements(
        settings.journal, with_detail=True
    ):
        with transaction(environ) as post:
            acknowledge(
                settings.backend_url, command_id, result,
                detail=detail, post=post,
            )

        if not mark_physical_acknowledged(settings.journal, command_id):
            raise PhysicalJournalError("Could not persist acknowledgement")

        LOG.info("Physical result acknowledged: %s (%s %s)",
                 command_id, result, detail)


def process_physical_command(
    command, settings, env, *, execute=execute_physical_command,
):
    """Claim, execute once and persist the outcome of one fetched command.

    Returns the result, or None when the journal already knows this
    command (never executed twice) or the attempt was aborted.
    """
    db_path = settings.journal
    command_id = command["command_id"]

    if not claim_physical_command(db_path, command_id, command["command"]):
        LOG.warning("Duplicate physical command blocked: %s", command_id)
        return None

    try:
        outcome = asyncio.run(
            execute(command, settings, env, db_path=db_path)
        )
    except PhysicalJournalError:
        raise
    except Exception as exc:
        LOG.error("Physical command aborted: %s: %s",
                  command_id, type(exc).__name__)
        recover_interrupted_physical_operations(db_path)
        return None

    if not complete_physical_operation(
        db_path, command_id, outcome.state, outcome.result, outcome.detail
    ):
        raise PhysicalJournalError("Result persistence failed")

    LOG.info("Physical command %s: %s %s",
             command_id, outcome.result, outcome.detail)

    return {
        "command_id": command_id,
        "state": outcome.state,
        "result": outcome.result,
        "detail": outcome.detail,
        "physical_execution": outcome.result == "physical_verified",
    }


def run_once(
    environ=None,
    fetch=fetch_physical_from_pi,
    acknowledge=acknowledge_physical_from_pi,
    transaction=cloud_transaction,
    execute=execute_physical_command,
):
    env = os.environ if environ is None else environ
    settings = load_physical_settings(env)
    db_path = settings.journal

    # Never leave a claimed command without an outcome after a crash.
    for command_id, result in recover_interrupted_physical_operations(db_path):
        LOG.warning("Interrupted physical command resolved as %s: %s",
                    result, command_id)

    flush_physical_acknowledgements(
        settings, env, acknowledge=acknowledge, transaction=transaction,
    )

    # Physical delivery is disabled unless explicitly enabled.
    if env.get("CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY", "0") != "1":
        raise PermissionError("Physical command delivery disabled")

    with transaction(env) as post:
        commands = fetch(settings.backend_url, post=post)

    results = []

    for command in commands:
        result = process_physical_command(
            command, settings, env, execute=execute,
        )
        if result is not None:
            results.append(result)

    flush_physical_acknowledgements(
        settings, env, acknowledge=acknowledge, transaction=transaction,
    )

    return results


def run_service(environ=None, *, run=run_once, stop=None, wait=None):
    """Continuous polling with bounded backoff on transient failures."""
    from .pi_cloud_reconnect import retry_delay

    env = os.environ if environ is None else environ
    stop = stop or threading.Event()
    wait = wait or stop.wait

    interval = float(env.get("CARE_INSPECTOR_PHYSICAL_POLL_SECONDS", "15"))
    if not 5 <= interval <= 3600:
        raise ValueError("Physical poll interval must be 5-3600 seconds")

    attempt = 0

    while not stop.is_set():
        try:
            run(env)
            attempt = 0
            delay = interval
        except (
            PermissionError, FileNotFoundError, ValueError,
            PhysicalJournalError, ssl.SSLCertVerificationError,
        ):
            raise
        except (ConnectionError, TimeoutError, OSError, RuntimeError) as exc:
            attempt += 1
            delay = retry_delay(attempt, base_seconds=interval,
                                max_seconds=max(300, interval))
            LOG.warning("Physical command polling interrupted: %s; retry in %.0fs",
                        type(exc).__name__, delay)
        wait(delay)


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    stop = threading.Event()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    try:
        run_service(stop=stop)
    except (
        PermissionError, FileNotFoundError, ValueError,
        PhysicalJournalError, ssl.SSLCertVerificationError,
    ) as exc:
        LOG.error("Physical command worker requires review: %s: %s",
                  type(exc).__name__, exc)
        raise SystemExit(PERMANENT_FAILURE_EXIT_CODE) from exc


if __name__ == "__main__":
    main()
