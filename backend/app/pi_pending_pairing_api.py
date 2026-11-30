"""Technician-triggered cloud pairing, without Bluetooth or implicit trust.

Starts an expiring pairing attempt for an existing untrusted Pi sighting.
The existing /pi-pairing/.../verify endpoint cannot complete attempts in
'pending_cloud' status. The next steps will require a signed Pi response and
physical confirmation before moving to proof_validated.
"""
from __future__ import annotations

import base64
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .pi_pairing_crypto import verify_pi_proof
from pydantic import BaseModel, Field
from .pi_pairing_crypto import verify_pi_proof
from sqlalchemy import func, select

from .auth import get_current_user, require_technician
from .database import SessionLocal
from .models import User
from .pi_pairing import PiPairingAttempt
from .pi_pending_devices import PiPendingDevice
from .pi_registered_devices import PiRegisteredDevice

router = APIRouter(
    prefix="/api/secure/management/pi-pending", tags=["pi-pending-pairing"]
)
PAIRING_TTL_SECONDS = 180
MAX_ACTIVE_PER_TECHNICIAN = 5


@router.post("/{hardware_id}/start", status_code=201)
def start_pending_pairing(hardware_id: str, user: User = Depends(get_current_user)):
    """Create a challenge bound to the previously announced Pi public key."""
    require_technician(user)
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        pending = db.get(PiPendingDevice, hardware_id)
        if pending is None:
            raise HTTPException(404, "Pending Raspberry Pi not found")
        if db.get(PiRegisteredDevice, hardware_id) is not None:
            raise HTTPException(409, "Raspberry Pi already registered")

        active = db.scalar(
            select(func.count()).select_from(PiPairingAttempt).where(
                PiPairingAttempt.actor_user_id == user.id,
                PiPairingAttempt.status == "pending_cloud",
                PiPairingAttempt.expires_at > now,
            )
        )
        if active >= MAX_ACTIVE_PER_TECHNICIAN:
            raise HTTPException(429, "Too many active pairing attempts")
        same_pi = db.scalar(
            select(PiPairingAttempt.pairing_id).where(
                PiPairingAttempt.hardware_id == hardware_id,
                PiPairingAttempt.status == "pending_cloud",
                PiPairingAttempt.expires_at > now,
            ).limit(1)
        )
        if same_pi is not None:
            raise HTTPException(409, "Pairing already in progress for this Pi")

        pairing_id = str(uuid4())
        challenge_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        db.add(PiPairingAttempt(
            pairing_id=pairing_id,
            actor_user_id=user.id,
            hardware_id=hardware_id,
            public_key_b64=pending.public_key_b64,
            challenge_b64=challenge_b64,
            expires_at=now + timedelta(seconds=PAIRING_TTL_SECONDS),
            created_at=now,
            status="pending_cloud",
        ))
        db.commit()

    # Deliberately do not issue a code, register, or claim verification yet.
    return {
        "pairing_id": pairing_id,
        "status": "awaiting_pi_key_proof",
        "expires_in_seconds": PAIRING_TTL_SECONDS,
        "registered": False,
    }


# The random challenge is not an authentication secret. Only a holder of the
# Pi private key can produce a valid Ed25519 proof for it. Never return the
# technician's future physical-confirmation code from this endpoint.
device_router = APIRouter(prefix="/api/pi-pending/device", tags=["pi-pending-device"])


@device_router.get("/{hardware_id}/challenge")
def get_pi_pending_challenge(hardware_id: str):
    """Allow an unregistered Pi to fetch a challenge awaiting its signature."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        pending = db.get(PiPendingDevice, hardware_id)
        if pending is None or db.get(PiRegisteredDevice, hardware_id) is not None:
            raise HTTPException(404, "No active pairing challenge")
        attempt = db.scalar(
            select(PiPairingAttempt).where(
                PiPairingAttempt.hardware_id == hardware_id,
                PiPairingAttempt.public_key_b64 == pending.public_key_b64,
                PiPairingAttempt.status == "pending_cloud",
                PiPairingAttempt.expires_at > now,
            ).order_by(PiPairingAttempt.created_at.desc()).limit(1)
        )
        if attempt is None:
            raise HTTPException(404, "No active pairing challenge")
        return {
            "pairing_id": attempt.pairing_id,
            "hardware_id": hardware_id,
            "challenge_b64": attempt.challenge_b64,
            "expires_at": attempt.expires_at.isoformat(),
            "status": "awaiting_pi_key_proof",
        }


class PendingCloudProof(BaseModel):
    pairing_id: str = Field(min_length=36, max_length=36)
    signature_b64: str = Field(min_length=88, max_length=88)


@device_router.post("/{hardware_id}/prove")
def prove_pending_pi_key(hardware_id: str, request: PendingCloudProof):
    """Single-use proof: key verified, but still NOT enrolled or physically confirmed."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        pair = db.get(PiPairingAttempt, request.pairing_id)
        if pair is None or pair.hardware_id != hardware_id:
            raise HTTPException(404, "Pairing challenge unavailable")
        if pair.status != "pending_cloud":
            raise HTTPException(409, "Pairing challenge already consumed")
        expires = pair.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= now:
            pair.status = "expired"
            db.commit()
            raise HTTPException(410, "Pairing challenge expired")
        pending = db.get(PiPendingDevice, hardware_id)
        if (pending is None or pending.public_key_b64 != pair.public_key_b64
                or db.get(PiRegisteredDevice, hardware_id) is not None):
            raise HTTPException(409, "Pi identity changed or already registered")

        # Consume the challenge even on bad signatures; don't allow brute force.
        pair.status = "proof_rejected"
        try:
            verified = verify_pi_proof(
                pair.public_key_b64, pair.pairing_id,
                hardware_id, pair.challenge_b64, request.signature_b64,
            )
        except ValueError:
            verified = False
        if verified:
            pair.status = "cloud_key_verified"
        db.commit()
        if not verified:
            raise HTTPException(403, "Invalid Raspberry Pi key proof")
        return {
            "pairing_id": pair.pairing_id,
            "status": "cloud_key_verified",
            "physical_confirmation_required": True,
            "registered": False,
        }


class PendingCloudProof(BaseModel):
    pairing_id: str = Field(min_length=36, max_length=36)
    signature_b64: str = Field(min_length=88, max_length=88)


@device_router.post("/{hardware_id}/prove")
def prove_pending_pi_key(hardware_id: str, request: PendingCloudProof):
    """Single-use proof: key verified, but still NOT enrolled or physically confirmed."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        pair = db.get(PiPairingAttempt, request.pairing_id)
        if pair is None or pair.hardware_id != hardware_id:
            raise HTTPException(404, "Pairing challenge unavailable")
        if pair.status != "pending_cloud":
            raise HTTPException(409, "Pairing challenge already consumed")
        expires = pair.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= now:
            pair.status = "expired"
            db.commit()
            raise HTTPException(410, "Pairing challenge expired")
        pending = db.get(PiPendingDevice, hardware_id)
        if (pending is None or pending.public_key_b64 != pair.public_key_b64
                or db.get(PiRegisteredDevice, hardware_id) is not None):
            raise HTTPException(409, "Pi identity changed or already registered")

        # Consume the challenge even on bad signatures; don't allow brute force.
        pair.status = "proof_rejected"
        try:
            verified = verify_pi_proof(
                pair.public_key_b64, pair.pairing_id,
                hardware_id, pair.challenge_b64, request.signature_b64,
            )
        except ValueError:
            verified = False
        if verified:
            pair.status = "cloud_key_verified"
        db.commit()
        if not verified:
            raise HTTPException(403, "Invalid Raspberry Pi key proof")
        return {
            "pairing_id": pair.pairing_id,
            "status": "cloud_key_verified",
            "physical_confirmation_required": True,
            "registered": False,
        }
