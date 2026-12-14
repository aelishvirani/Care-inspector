"""Secure physical printer command worker."""

import logging
import os
from pathlib import Path

from .pi_command_client import (
    fetch_physical_from_pi,
    acknowledge_physical_from_pi,
)

from .pi_operation_policy import (
    validate_operation,
    validate_command_target,
)

from .pi_operation_journal import (
    claim_command,
    get_command_state,
    complete_physical_operation,
    pending_physical_acknowledgements,
    mark_physical_acknowledged,
)

from .transports.cloud_transaction import cloud_transaction

LOG = logging.getLogger(__name__)


def run_once(
    environ=None,
    fetch=fetch_physical_from_pi,
    acknowledge=acknowledge_physical_from_pi,
    transaction=cloud_transaction,
):
    env = os.environ if environ is None else environ

    backend_url = env.get(
        "CARE_INSPECTOR_BACKEND_URL", ""
    ).strip()

    device_id = env.get(
        "CARE_INSPECTOR_PHYSICAL_DEVICE_ID", ""
    ).strip()

    journal = env.get(
        "CARE_INSPECTOR_PHYSICAL_JOURNAL", ""
    ).strip()

    if not backend_url.startswith("https://"):
        raise ValueError("HTTPS is required")

    if not device_id or not journal:
        raise ValueError(
            "Physical device and journal are required"
        )

    db_path = Path(journal).expanduser()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    for command_id, result in (
        pending_physical_acknowledgements(db_path)
    ):
        with transaction(env) as post:
            acknowledge(
                backend_url,
                command_id,
                result,
                post=post,
            )

        if not mark_physical_acknowledged(
            db_path, command_id
        ):
            raise RuntimeError(
                "Could not persist physical acknowledgement"
            )

        LOG.info(
            "Physical acknowledgement recovered: %s (%s)",
            command_id,
            result,
        )

    # Physical delivery is disabled unless explicitly enabled.
    if env.get(
        "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY", "0"
    ) != "1":
        raise PermissionError("Physical command delivery disabled")

    import asyncio

    with transaction(env) as post:
        commands = fetch(backend_url, post=post)

    results = []

    for command in commands:
        command_id = command["command_id"]

        if not claim_command(db_path, command_id):
            LOG.warning(
                "Duplicate physical command blocked: %s",
                command_id,
            )
            continue

        try:
            operation = validate_physical_request(
                command, device_id, env
            )

            status = asyncio.run(
                verify_printer_for_command(
                    backend_url, device_id, env
                )
            )

            readiness = verify_operation_readiness(
                status, operation
            )

            LOG.info(
                "Command %s readiness: %s",
                command_id, readiness,
            )

            # No physical writes before commissioning.
            raise PermissionError(
                "Physical execution not commissioned"
            )

        except Exception as exc:
            LOG.warning(
                "Physical command rejected: %s: %s",
                command_id, exc,
            )

        if not complete_physical_operation(
            db_path, command_id, "failed"
        ):
            raise RuntimeError("Result persistence failed")

        results.append({
            "command_id": command_id,
            "state": "failed",
            "physical_execution": False,
        })

    for command_id, result in pending_physical_acknowledgements(db_path):
        with transaction(env) as post:
            acknowledge(
                backend_url, command_id, result, post=post
            )

        if not mark_physical_acknowledged(db_path, command_id):
            raise RuntimeError("Acknowledgement persistence failed")

    return results



async def verify_printer_for_command(
    backend_url,
    expected_device_id,
    environ=None,
):
    """Verify physical printer identity and communication readiness.

    Reference: Hitachi LAN Communication TUP-I,
    Fifth Edition, UX Input Registers, page 71.
    """
    import asyncio

    from .pi_telemetry_service import (
        get_single_target,
        identify_single_printer,
    )
    from .pi_driver_registry import build_pi_driver
    from .printers.hitachi_modbus import HitachiModbusPrinter

    target = await asyncio.to_thread(
        get_single_target, backend_url, environ
    )

    actual_device_id = await asyncio.to_thread(
        identify_single_printer, target
    )

    if actual_device_id != expected_device_id:
        raise PermissionError("Physical printer identity mismatch")

    driver = build_pi_driver(
        target, printer_id=actual_device_id
    )

    if type(driver) is not HitachiModbusPrinter:
        raise PermissionError("Unsupported physical printer driver")

    try:
        if await driver.connect() is not True:
            raise ConnectionError("Physical printer unavailable")

        identity = await driver.read_identity()

        if identity.get("model_name", "").strip() != "UX-D150W":
            raise PermissionError("Unverified printer model")

        connection, reception, operation, warning = (
            await driver._read_input_registers(0x0000, 4)
        )

        return {
            "device_id": actual_device_id,
            "model_name": identity["model_name"],
            "serial_number": identity["serial_number"],
            "online": connection == 0x0031,
            "reception_possible": reception == 0x0031,
            "operation_status_raw": operation,
            "operation_state": classify_ux_operation(operation),
            "warning_status_raw": warning,
            "physical_execution": False,
        }

    finally:
        await driver.disconnect()


def validate_physical_request(
    command,
    expected_device_id,
    environ=None,
):
    if command.get("mode") != "physical":
        raise PermissionError("Invalid physical command mode")

    if command.get("physical_execution") is not False:
        raise PermissionError("Unexpected execution flag")

    operations = {
        "physical_start": "start",
        "physical_stop": "stop",
    }

    operation = operations.get(command.get("command"))

    if operation is None:
        raise ValueError("Unsupported physical command")

    validate_command_target(
        command, expected_device_id
    )

    validate_operation(operation, environ)

    return operation


def classify_ux_operation(operation_status):
    """Conservative interpretation of observed UX-D150W states."""
    return {
        0x0030: "stopped",
        0x0031: "active_unverified",
        0x004B: "fault",
    }.get(operation_status, "unknown")


def verify_operation_readiness(status, operation):
    if operation not in {"start", "stop"}:
        raise ValueError("Unsupported operation")

    if status.get("model_name") != "UX-D150W":
        raise PermissionError("Printer model mismatch")

    if status.get("online") is not True:
        raise PermissionError("Printer offline")

    if status.get("reception_possible") is not True:
        raise PermissionError("Printer reception unavailable")

    state = status.get("operation_state")

    if state == "fault":
        raise PermissionError("Printer fault detected")

    if state == "unknown":
        raise PermissionError("Unknown printer state")

    if status.get("warning_status_raw") != 0x0030:
        raise PermissionError("Unverified warning status")

    if operation == "start" and state != "stopped":
        raise PermissionError("Printer is not stopped")

    if operation == "stop" and state == "stopped":
        return "already_stopped"

    return "requires_commissioning"
