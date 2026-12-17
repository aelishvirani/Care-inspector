"""Kept-open Pi link: one signed exchange carries everything.

Each POST /api/pi-link/exchange is signed by the Pi's registered Ed25519 key
over a single-use server nonce, like every other Pi endpoint. It carries the
latest printer reading and any signed physical results, and the reply hands
out the next nonce. The server holds the request open for up to
wait_seconds until a physical command is queued, so a dashboard click
reaches the Pi in about one network round trip instead of on the next poll.

Nothing here weakens the existing rules: physical delivery still needs
CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY=1, one physical command at
a time, and an unresolved (uncertain) command blocks further delivery.
"""

import asyncio
import base64
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update
from starlette.concurrency import run_in_threadpool

from .database import SessionLocal
from .pi_cloud_auth_api import server_time
from .pi_cloud_challenges import PiCloudChallenge
from .pi_command_delivery_api import (
    apply_physical_result,
    claim_physical_commands,
    lookup_physical_command,
    physical_delivery_enabled,
)
from .pi_command_queue import PHYSICAL_OUTCOMES
from .pi_heartbeat import PiHeartbeat
from .pi_link_crypto import (
    MAX_LINK_ACKS,
    MAX_LINK_WAIT_SECONDS,
    link_exchange_message,
)
from .pi_pairing_crypto import decode_b64
from .pi_registered_devices import PiRegisteredDevice
from .pi_target_config import PiTargetConfiguration
from .pi_telemetry_api import (
    BACKEND_FEATURES,
    MeasurementRejected,
    PiMeasurement,
    measurement_digest,
    store_pi_measurement,
)

router = APIRouter(prefix="/api/pi-link", tags=["pi-link"])

CHALLENGE_SECONDS = 60
COMMAND_CHECK_SECONDS = 0.25


class LinkAck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_id: str = Field(min_length=36, max_length=36)
    result: str = Field(max_length=32)
    detail: str = Field(default="", max_length=64, pattern=r"^[a-z0-9_]*$")


class LinkExchange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hardware_id: str = Field(min_length=8, max_length=128)
    challenge_id: str = Field(min_length=36, max_length=36)
    signature_b64: str = Field(min_length=88, max_length=88)
    measurement: PiMeasurement | None = None
    acks: list[LinkAck] = Field(default_factory=list, max_length=MAX_LINK_ACKS)
    wait_seconds: int = Field(default=0, ge=0, le=MAX_LINK_WAIT_SECONDS)
    physical: bool = False
    # Printer settings version the Pi runs with (only a Pi that takes its
    # printer settings from the dashboard sends it). Not signed: it only
    # selects whether the reply repeats the settings, which go solely to
    # this authenticated Pi over TLS, as /api/pi-config/fetch does.
    target_version: int | None = Field(default=None, ge=0)


def aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _issue_challenge(db, hardware_id, now):
    challenge_id = str(uuid4())
    nonce = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    db.add(PiCloudChallenge(
        challenge_id=challenge_id, hardware_id=hardware_id,
        nonce_b64=nonce, state="pending", created_at=now,
        expires_at=now + timedelta(seconds=CHALLENGE_SECONDS),
    ))
    return {
        "challenge_id": challenge_id,
        "nonce_b64": nonce,
        "expires_in_seconds": CHALLENGE_SECONDS,
    }


def authenticate_and_apply(request: LinkExchange):
    """Verify the exchange, store its reading and results (no waiting)."""
    for ack in request.acks:
        if ack.result not in PHYSICAL_OUTCOMES:
            raise HTTPException(400, "Unsupported command result")

    with SessionLocal() as db:
        now = datetime.now(timezone.utc)
        challenge = db.get(PiCloudChallenge, request.challenge_id)

        if challenge is None or challenge.hardware_id != request.hardware_id:
            raise HTTPException(404, "Challenge unavailable")

        if challenge.state != "pending":
            raise HTTPException(409, "Challenge already used")

        if aware(challenge.expires_at) <= now:
            raise HTTPException(410, "Challenge expired")

        pi = db.get(PiRegisteredDevice, request.hardware_id)

        if pi is None or pi.status not in {
            "registered", "registered_awaiting_cloud_auth",
        }:
            raise HTTPException(403, "Pi not registered")

        try:
            key = Ed25519PublicKey.from_public_bytes(
                decode_b64(pi.public_key_b64, 32)
            )
            key.verify(
                decode_b64(request.signature_b64, 64),
                link_exchange_message(
                    challenge.challenge_id, pi.hardware_id,
                    challenge.nonce_b64,
                    measurement_digest=(
                        measurement_digest(request.measurement)
                        if request.measurement is not None else None
                    ),
                    acks=[
                        (a.command_id, a.result, a.detail)
                        for a in request.acks
                    ],
                    wait_seconds=request.wait_seconds,
                    physical=request.physical,
                ),
            )
        except (InvalidSignature, ValueError, UnicodeError):
            # Consume the nonce even for a bad signature (no replay).
            challenge.state = "rejected"
            db.commit()
            raise HTTPException(403, "Invalid exchange signature")

        consumed = db.execute(
            update(PiCloudChallenge)
            .execution_options(synchronize_session=False)
            .where(
                PiCloudChallenge.challenge_id == request.challenge_id,
                PiCloudChallenge.state == "pending",
                PiCloudChallenge.expires_at > now,
            )
            .values(state="link_exchanged")
        )

        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Challenge unavailable")

        next_challenge = _issue_challenge(db, pi.hardware_id, now)

        # A verified exchange is also a check-in.
        heartbeat = db.get(PiHeartbeat, pi.hardware_id)
        if heartbeat is None:
            db.add(PiHeartbeat(
                hardware_id=pi.hardware_id, last_authenticated_at=now,
            ))
        else:
            heartbeat.last_authenticated_at = now

        db.commit()

        # Reading first, results second: a confirmed result is newer.
        telemetry = None
        if request.measurement is not None:
            try:
                store_pi_measurement(db, pi, request.measurement, now)
                db.commit()
                telemetry = "stored"
            except MeasurementRejected as exc:
                db.rollback()
                telemetry = exc.reason

        acks = []
        for ack in request.acks:
            try:
                command = lookup_physical_command(db, pi, ack.command_id)
                acks.append(apply_physical_result(
                    db, pi, command, ack.result, ack.detail, now,
                ))
                db.commit()
            except HTTPException as exc:
                db.rollback()
                acks.append({
                    "command_id": ack.command_id,
                    "error": exc.detail,
                })

        targets = None
        if request.target_version is not None:
            targets = changed_targets(db, pi.hardware_id,
                                      request.target_version)

        return pi.hardware_id, next_challenge, telemetry, acks, targets


def changed_targets(db, hardware_id, known_version):
    """Printer settings for the Pi, only if it runs an older version."""
    row = db.get(PiTargetConfiguration, hardware_id)
    version = row.version if row else 0
    if version == known_version:
        return None
    return {
        "version": version,
        "printers": json.loads(row.targets_json) if row else [],
    }


def claim_for(hardware_id):
    with SessionLocal() as db:
        pi = db.get(PiRegisteredDevice, hardware_id)
        if pi is None:
            return []
        commands = claim_physical_commands(
            db, pi, datetime.now(timezone.utc), redeliver=True,
        )
        db.commit()
        return commands


@router.post("/exchange")
async def link_exchange(request: LinkExchange, http_request: Request):
    hardware_id, next_challenge, telemetry, acks, targets = await run_in_threadpool(
        authenticate_and_apply, request,
    )

    physical = request.physical and physical_delivery_enabled()
    commands = []

    if physical:
        deadline = time.monotonic() + request.wait_seconds

        while True:
            # Never hand a command to a connection that is already gone.
            if await http_request.is_disconnected():
                break

            commands = await run_in_threadpool(claim_for, hardware_id)

            if commands or time.monotonic() >= deadline:
                break

            await asyncio.sleep(COMMAND_CHECK_SECONDS)

    return {
        "hardware_id": hardware_id,
        "mode": "link",
        "next_challenge": next_challenge,
        "telemetry": telemetry,
        "acks": acks,
        "commands": commands,
        "physical_delivery": physical,
        # Taken last, after any wait, so the Pi can correct its clock.
        "server_time": server_time(),
        "features": BACKEND_FEATURES,
        **({"targets": targets} if targets is not None else {}),
    }
