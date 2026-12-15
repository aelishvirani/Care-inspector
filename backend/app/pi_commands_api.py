"""Secure Pi command queue: dry-run, simulation and physical commands."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4
import os

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from .auth import get_current_user, require_technician
from .database import SessionLocal
from .models import Device, User
from .pi_command_queue import PiQueuedCommand, describe_physical_result

PHYSICAL_COMMANDS = frozenset({
    "physical_start", "physical_stop", "physical_custom",
})
from .pi_registered_devices import PiRegisteredDevice
from .pi_signed_discovery import collector_id_for_pi
from .printer_discovery_links import PrinterDiscoveryLink

router = APIRouter(
    prefix="/api/secure/pi-commands",
    tags=["pi-commands"],
)

COMMAND_EXPIRY_SECONDS = 180

# A delivered physical command without a Pi result after this long blocks
# further physical delivery until an administrator resolves it.
STALE_DELIVERED_SECONDS = 600


@router.post("/{device_id}/dry-run", status_code=201)
def queue_dry_run(
    device_id: str,
    user: User = Depends(get_current_user),
):
    return _queue_command(device_id, user, "dry_run")


@router.post("/{device_id}/simulate/{operation}", status_code=201)
def queue_simulation(
    device_id: str,
    operation: str,
    user: User = Depends(get_current_user),
):
    require_technician(user)

    if operation not in {"start", "stop"}:
        raise HTTPException(400, "Unsupported operation")

    return _queue_command(device_id, user, operation)


@router.post("/{device_id}/physical/{operation}", status_code=201)
def queue_physical_operation(
    device_id: str,
    operation: str,
    user: User = Depends(get_current_user),
):
    require_technician(user)

    if operation not in {"start", "stop"}:
        raise HTTPException(400, "Unsupported physical operation")

    if os.environ.get(
        "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE", "0"
    ) != "1":
        raise HTTPException(403, "Physical command queue disabled")

    return _queue_command(
        device_id, user, "physical_" + operation
    )


@router.post(
    "/{device_id}/physical/custom/{printer_command_id}", status_code=201,
)
def queue_physical_custom(
    device_id: str,
    printer_command_id: int,
    user: User = Depends(get_current_user),
):
    """Run a configured custom command (Modbus register write) once."""
    from .audit import log_audit
    from .command_protocol_validation import parse_modbus_write
    from .printer_commands import PrinterCommand

    require_technician(user)

    if os.environ.get(
        "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_QUEUE", "0"
    ) != "1":
        raise HTTPException(403, "Physical command queue disabled")

    with SessionLocal() as db:
        stored = db.get(PrinterCommand, printer_command_id)

        if stored is None or stored.device_id != device_id:
            raise HTTPException(404, "Command not found for printer")

        try:
            write = parse_modbus_write(stored.hex_code)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

        name = stored.name
        hex_code = "".join(stored.hex_code.split()).upper()

    result = _queue_command(
        device_id, user, "physical_custom", payload=hex_code,
    )

    with SessionLocal() as db:
        log_audit(
            db, user=user, category="PRINTER_CONTROL",
            action="PRINTER_CUSTOM_COMMAND_QUEUED", outcome="SUCCESS",
            object_type="device", object_id=device_id,
            details=(
                f"command_id={result['command_id']}, name={name}, "
                f"hex={hex_code}, register=0x{write.address:04X}, "
                f"values={len(write.values)}"
            ),
        )
        db.commit()

    result["command_name"] = name
    return result


def _queue_command(device_id, user, operation, payload=None):
    require_technician(user)

    with SessionLocal() as db:
        device = db.get(Device, device_id)

        if device is None:
            raise HTTPException(404, "Printer not found")

        if device.customer_id is None:
            raise HTTPException(409, "Printer is not assigned")

        if (
            user.customer_id is not None
            and user.customer_id != device.customer_id
        ):
            raise HTTPException(403, "Printer access denied")

        if not device.online and (
            operation == "dry_run" or operation in PHYSICAL_COMMANDS
        ):
            raise HTTPException(409, "Printer is offline")

        link = db.get(PrinterDiscoveryLink, device_id)

        if link is None:
            raise HTTPException(409, "Printer has no Pi link")

        registered = db.scalars(
            select(PiRegisteredDevice).where(
                PiRegisteredDevice.status.in_([
                    "registered",
                    "registered_awaiting_cloud_auth",
                ])
            )
        ).all()

        pi = next(
            (
                item for item in registered
                if collector_id_for_pi(item.hardware_id)
                == link.collector_id
            ),
            None,
        )

        if pi is None:
            raise HTTPException(403, "Registered Pi unavailable")

        now = datetime.now(timezone.utc)

        command = PiQueuedCommand(
            command_id=str(uuid4()),
            hardware_id=pi.hardware_id,
            device_id=device_id,
            command=operation,
            state="queued",
            requested_by=user.email,
            created_at=now,
            expires_at=now + timedelta(
                seconds=COMMAND_EXPIRY_SECONDS
            ),
            payload=payload,
        )

        db.add(command)
        db.commit()
        db.refresh(command)

        return {
            "command_id": command.command_id,
            "device_id": command.device_id,
            "command": command.command,
            "state": command.state,
            "mode": (
                "physical" if operation in PHYSICAL_COMMANDS
                else "dry_run" if operation == "dry_run"
                else "simulation"
            ),
            "transmitted": False,
            "physical_execution": False,
        }


@router.get("/{device_id}/status/{command_id}")
def get_command_status(
    device_id: str,
    command_id: str,
    user: User = Depends(get_current_user),
):
    require_technician(user)

    with SessionLocal() as db:
        device = db.get(Device, device_id)

        if device is None:
            raise HTTPException(404, "Printer not found")

        if device.customer_id is None:
            raise HTTPException(409, "Printer is not assigned")

        if (
            user.customer_id is not None
            and user.customer_id != device.customer_id
        ):
            raise HTTPException(403, "Printer access denied")

        command = db.get(PiQueuedCommand, command_id)

        if command is None or command.device_id != device_id:
            raise HTTPException(404, "Command unavailable")

        def timestamp(value):
            if value is None:
                return None
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.isoformat()

        now = datetime.now(timezone.utc)
        expiry = datetime.fromisoformat(
            timestamp(command.expires_at)
        )

        state = command.state

        if state == "queued" and expiry <= now:
            state = "expired"

        physical = command.command in PHYSICAL_COMMANDS

        delivered_at = (
            datetime.fromisoformat(timestamp(command.delivered_at))
            if command.delivered_at is not None else None
        )

        response = {
            "command_id": command.command_id,
            "device_id": command.device_id,
            "command": command.command,
            "mode": (
                "physical" if physical
                else "dry_run" if command.command == "dry_run"
                else "simulation"
            ),
            "state": state,
            "created_at": timestamp(command.created_at),
            "expires_at": timestamp(command.expires_at),
            "delivered_at": timestamp(command.delivered_at),
            "completed_at": timestamp(command.completed_at),
            "result_message": command.result_message,
            "physical_execution": False,
        }

        if physical:
            response.update(describe_physical_result(
                state, command.result_message
            ))
            response["stale"] = bool(
                state == "delivered"
                and delivered_at is not None
                and (now - delivered_at).total_seconds()
                > STALE_DELIVERED_SECONDS
            )

        return response


@router.post("/{device_id}/resolve/{command_id}")
def resolve_physical_command(
    device_id: str,
    command_id: str,
    user: User = Depends(get_current_user),
):
    """Administrator confirms an uncertain or stale physical command.

    Required after the printer state has been checked locally. It never
    re-sends or re-executes anything; it only unblocks further delivery.
    """
    if user.role != "ADMIN":
        raise HTTPException(403, "Administrator access required")

    with SessionLocal() as db:
        device = db.get(Device, device_id)

        if device is None:
            raise HTTPException(404, "Printer not found")

        if (
            user.customer_id is not None
            and user.customer_id != device.customer_id
        ):
            raise HTTPException(403, "Printer access denied")

        command = db.get(PiQueuedCommand, command_id)

        if (
            command is None
            or command.device_id != device_id
            or command.command not in PHYSICAL_COMMANDS
        ):
            raise HTTPException(404, "Command unavailable")

        now = datetime.now(timezone.utc)
        delivered_at = command.delivered_at

        if delivered_at is not None and delivered_at.tzinfo is None:
            delivered_at = delivered_at.replace(tzinfo=timezone.utc)

        stale = (
            command.state == "delivered"
            and delivered_at is not None
            and (now - delivered_at).total_seconds()
            > STALE_DELIVERED_SECONDS
        )

        if command.state != "uncertain" and not stale:
            raise HTTPException(
                409, "Only uncertain or stale commands can be resolved"
            )

        previous = command.result_message
        command.state = "resolved"
        command.completed_at = command.completed_at or now
        command.result_message = (
            "resolved:" + previous if previous else "resolved"
        )
        db.commit()

        return {
            "command_id": command.command_id,
            "device_id": command.device_id,
            "state": "resolved",
            "physical_execution": False,
        }
