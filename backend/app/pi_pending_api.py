"""Untrusted Pi announcement intake and technician-only pending list.

This is NOT enrollment. Static self-signed announcements are replayable and do
not prove physical ownership. Rate limiting at the reverse proxy is still
required before publicly exposing the intake route.
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .auth import get_current_user, require_technician
from .database import SessionLocal
from .models import User
from .pi_pending_devices import PiPendingDevice
from .pi_pending_verification import verify_pending_announcement
from .pi_registered_devices import PiRegisteredDevice

router = APIRouter(tags=["pi-pending-discovery"])
MAX_PENDING = 250
MIN_REFRESH_SECONDS = 60


class PendingIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hardware_id: str = Field(min_length=8, max_length=128)
    hostname: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=128)
    mac_address: str = Field(max_length=17)
    public_key_b64: str = Field(min_length=44, max_length=44)


class PendingAnnouncement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    identity: PendingIdentity
    signature_b64: str = Field(min_length=88, max_length=88)


@router.post("/api/pi-pending/announce", status_code=202)
def announce_pending_pi(request: PendingAnnouncement):
    try:
        # Model dump preserves exactly the canonical signed fields.
        identity = verify_pending_announcement(request.model_dump())
    except ValueError as exc:
        raise HTTPException(400, "Invalid pending Pi announcement") from exc
    now = datetime.now(timezone.utc)
    hardware_id = identity["hardware_id"]
    key = identity["public_key_b64"]
    with SessionLocal() as db:
        if db.get(PiRegisteredDevice, hardware_id) is not None:
            # Pending endpoint never changes an already registered Pi.
            raise HTTPException(409, "Device already registered")
        if db.scalar(select(PiRegisteredDevice.hardware_id).where(
            PiRegisteredDevice.public_key_b64 == key
        )) is not None:
            raise HTTPException(409, "Key already registered")
        other = db.scalar(select(PiPendingDevice.hardware_id).where(
            PiPendingDevice.public_key_b64 == key,
            PiPendingDevice.hardware_id != hardware_id,
        ))
        if other is not None:
            raise HTTPException(409, "Pending key conflict")
        existing = db.get(PiPendingDevice, hardware_id)
        if existing is not None:
            if existing.public_key_b64 != key:
                raise HTTPException(409, "Pending device key conflict")
            seen = existing.last_seen
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=timezone.utc)
            if now - seen < timedelta(seconds=MIN_REFRESH_SECONDS):
                return {"status": "pending_unverified", "registered": False}
            existing.hostname = identity["hostname"]
            existing.model = identity["model"]
            existing.mac_address = identity["mac_address"]
            existing.last_seen = now
        else:
            count = db.scalar(select(func.count()).select_from(PiPendingDevice))
            if count >= MAX_PENDING:
                raise HTTPException(429, "Pending device queue full")
            db.add(PiPendingDevice(
                **{name: identity[name] for name in (
                    "hardware_id", "public_key_b64", "hostname", "model", "mac_address"
                )},
                first_seen=now, last_seen=now,
            ))
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "Conflicting pending device identity") from exc
    return {"status": "pending_unverified", "registered": False}


@router.get("/api/secure/management/pi-pending")
def list_pending_pis(user: User = Depends(get_current_user)):
    require_technician(user)
    with SessionLocal() as db:
        items = db.scalars(
            select(PiPendingDevice).order_by(PiPendingDevice.last_seen.desc()).limit(MAX_PENDING)
        ).all()
        return [
            {
                "hardware_id": item.hardware_id,
                "hostname": item.hostname,
                "model": item.model,
                "mac_address": item.mac_address,
                "first_seen": item.first_seen.isoformat(),
                "last_seen": item.last_seen.isoformat(),
                "status": "pending_unverified",
                "trusted_device": False,
                "customer_id": None,
            }
            for item in items
            if db.get(PiRegisteredDevice, item.hardware_id) is None
        ]
