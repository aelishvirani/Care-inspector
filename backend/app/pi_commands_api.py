"""Secure Pi command queue — dry-run only."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4
import os

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from .auth import get_current_user, require_technician
from .database import SessionLocal
from .models import Device, User
from .pi_command_queue import PiQueuedCommand
from .pi_registered_devices import PiRegisteredDevice
from .pi_signed_discovery import collector_id_for_pi
from .printer_discovery_links import PrinterDiscoveryLink

router = APIRouter(
    prefix="/api/secure/pi-commands",
    tags=["pi-commands"],
)

COMMAND_EXPIRY_SECONDS = 180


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


def _queue_command(device_id, user, operation):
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

        if not device.online and operation in {
            "dry_run", "physical_start", "physical_stop"
        }:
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
                "physical" if operation in {
                    "physical_start", "physical_stop"
                }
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

        return {
            "command_id": command.command_id,
            "device_id": command.device_id,
            "command": command.command,
            "mode": (
                "physical" if command.command in {
                    "physical_start", "physical_stop"
                }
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
