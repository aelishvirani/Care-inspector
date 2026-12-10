"""Secure Pi command queue — dry-run only."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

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

        if not device.online:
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
            command="dry_run",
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
            "mode": "dry_run",
            "transmitted": False,
            "physical_execution": False,
        }
