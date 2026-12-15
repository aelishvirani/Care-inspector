"""Authenticated Pi command retrieval — dry-run only."""

from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PublicKey,
)
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from .database import SessionLocal
from .models import Device
from .pi_cloud_challenges import PiCloudChallenge
from .pi_command_crypto import command_fetch_message
from .pi_command_queue import PiQueuedCommand
from .pi_pairing_crypto import decode_b64
from .pi_registered_devices import PiRegisteredDevice
from .pi_signed_discovery import collector_id_for_pi
from .printer_discovery_links import PrinterDiscoveryLink

router = APIRouter(
    prefix="/api/pi-commands",
    tags=["pi-command-delivery"],
)


class CommandFetchProof(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hardware_id: str = Field(min_length=8, max_length=128)
    challenge_id: str = Field(min_length=36, max_length=36)
    signature_b64: str = Field(min_length=88, max_length=88)


def aware(value):
    return value if value.tzinfo else value.replace(
        tzinfo=timezone.utc
    )


@router.post("/fetch")
def fetch_commands(request: CommandFetchProof):
    with SessionLocal() as db:
        now = datetime.now(timezone.utc)

        challenge = db.get(
            PiCloudChallenge, request.challenge_id
        )

        if (
            challenge is None
            or challenge.hardware_id != request.hardware_id
        ):
            raise HTTPException(404, "Challenge unavailable")

        if challenge.state != "pending":
            raise HTTPException(409, "Challenge already used")

        if aware(challenge.expires_at) <= now:
            raise HTTPException(410, "Challenge expired")

        pi = db.get(
            PiRegisteredDevice, request.hardware_id
        )

        if pi is None or pi.status not in {
            "registered",
            "registered_awaiting_cloud_auth",
        }:
            raise HTTPException(403, "Pi not registered")

        try:
            key = Ed25519PublicKey.from_public_bytes(
                decode_b64(pi.public_key_b64, 32)
            )

            key.verify(
                decode_b64(request.signature_b64, 64),
                command_fetch_message(
                    challenge.challenge_id,
                    pi.hardware_id,
                    challenge.nonce_b64,
                ),
            )

        except (InvalidSignature, ValueError, UnicodeError):
            raise HTTPException(403, "Invalid command signature")

        consumed = db.execute(
            update(PiCloudChallenge)
            .execution_options(synchronize_session=False)
            .where(
                PiCloudChallenge.challenge_id
                == request.challenge_id,
                PiCloudChallenge.state == "pending",
                PiCloudChallenge.expires_at > now,
            )
            .values(state="commands_fetched")
        )

        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Challenge unavailable")

        db.execute(
            update(PiQueuedCommand)
            .execution_options(synchronize_session=False)
            .where(
                PiQueuedCommand.hardware_id == pi.hardware_id,
                PiQueuedCommand.state == "queued",
                PiQueuedCommand.expires_at <= now,
            )
            .values(state="expired")
        )

        commands = db.scalars(
            select(PiQueuedCommand)
            .where(
                PiQueuedCommand.hardware_id == pi.hardware_id,
                PiQueuedCommand.state == "queued",
                PiQueuedCommand.command == "dry_run",
                PiQueuedCommand.expires_at > now,
            )
            .order_by(PiQueuedCommand.created_at)
            .limit(1)
        ).all()

        delivered = []

        for command in commands:
            link = db.get(
                PrinterDiscoveryLink, command.device_id
            )
            device = db.get(Device, command.device_id)

            if (
                link is None
                or link.collector_id
                != collector_id_for_pi(pi.hardware_id)
                or device is None
                or device.customer_id is None
                or not device.online
            ):
                continue

            claimed = db.execute(
                update(PiQueuedCommand)
            .execution_options(synchronize_session=False)
                .where(
                    PiQueuedCommand.command_id
                    == command.command_id,
                    PiQueuedCommand.state == "queued",
                    PiQueuedCommand.expires_at > now,
                )
                .values(
                    state="delivered",
                    delivered_at=now,
                )
            )

            if claimed.rowcount != 1:
                continue

            delivered.append({
                "command_id": command.command_id,
                "device_id": command.device_id,
                "command": "dry_run",
                "expires_at": aware(
                    command.expires_at
                ).isoformat(),
                "physical_execution": False,
            })

        db.commit()

        return {
            "hardware_id": pi.hardware_id,
            "commands": delivered,
            "mode": "dry_run",
        }


from .pi_command_crypto import command_ack_message


class CommandAckProof(CommandFetchProof):
    command_id: str = Field(min_length=36, max_length=36)
    result: str = Field(max_length=32)


@router.post("/ack")
def acknowledge_command(request: CommandAckProof):
    if request.result != "dry_run_completed":
        raise HTTPException(400, "Unsupported command result")

    with SessionLocal() as db:
        now = datetime.now(timezone.utc)

        challenge = db.get(
            PiCloudChallenge, request.challenge_id
        )

        if (
            challenge is None
            or challenge.hardware_id != request.hardware_id
        ):
            raise HTTPException(404, "Challenge unavailable")

        if challenge.state != "pending":
            raise HTTPException(409, "Challenge already used")

        if aware(challenge.expires_at) <= now:
            raise HTTPException(410, "Challenge expired")

        pi = db.get(
            PiRegisteredDevice, request.hardware_id
        )

        if pi is None or pi.status not in {
            "registered",
            "registered_awaiting_cloud_auth",
        }:
            raise HTTPException(403, "Pi not registered")

        try:
            key = Ed25519PublicKey.from_public_bytes(
                decode_b64(pi.public_key_b64, 32)
            )

            key.verify(
                decode_b64(request.signature_b64, 64),
                command_ack_message(
                    challenge.challenge_id,
                    pi.hardware_id,
                    challenge.nonce_b64,
                    request.command_id,
                    request.result,
                ),
            )

        except (InvalidSignature, ValueError, UnicodeError):
            raise HTTPException(403, "Invalid acknowledgement")

        command = db.get(
            PiQueuedCommand, request.command_id
        )

        if (
            command is None
            or command.hardware_id != pi.hardware_id
            or command.command != "dry_run"
        ):
            raise HTTPException(404, "Command unavailable")

        consumed = db.execute(
            update(PiCloudChallenge)
            .execution_options(synchronize_session=False)
            .where(
                PiCloudChallenge.challenge_id
                == request.challenge_id,
                PiCloudChallenge.state == "pending",
                PiCloudChallenge.expires_at > now,
            )
            .values(state="command_acknowledged")
        )

        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Challenge unavailable")

        if command.state == "completed":
            db.commit()
            return {
                "command_id": request.command_id,
                "state": "completed",
                "physical_execution": False,
            }

        completed = db.execute(
            update(PiQueuedCommand)
            .execution_options(synchronize_session=False)
            .where(
                PiQueuedCommand.command_id
                == request.command_id,
                PiQueuedCommand.hardware_id == pi.hardware_id,
                PiQueuedCommand.state == "delivered",
                PiQueuedCommand.command == "dry_run",
            )
            .values(
                state="completed",
                completed_at=now,
                result_message="Dry-run delivery confirmed",
            )
        )

        if completed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Command not delivered")

        db.commit()

        return {
            "command_id": request.command_id,
            "state": "completed",
            "physical_execution": False,
        }


from .pi_command_crypto import (
    simulation_fetch_message,
    simulation_ack_message,
)


@router.post("/simulation/fetch")
def fetch_simulation_commands(request: CommandFetchProof):
    with SessionLocal() as db:
        now = datetime.now(timezone.utc)

        challenge = db.get(
            PiCloudChallenge, request.challenge_id
        )

        if (
            challenge is None
            or challenge.hardware_id != request.hardware_id
        ):
            raise HTTPException(404, "Challenge unavailable")

        if challenge.state != "pending":
            raise HTTPException(409, "Challenge already used")

        if aware(challenge.expires_at) <= now:
            raise HTTPException(410, "Challenge expired")

        pi = db.get(
            PiRegisteredDevice, request.hardware_id
        )

        if pi is None or pi.status not in {
            "registered",
            "registered_awaiting_cloud_auth",
        }:
            raise HTTPException(403, "Pi not registered")

        try:
            key = Ed25519PublicKey.from_public_bytes(
                decode_b64(pi.public_key_b64, 32)
            )

            key.verify(
                decode_b64(request.signature_b64, 64),
                simulation_fetch_message(
                    challenge.challenge_id,
                    pi.hardware_id,
                    challenge.nonce_b64,
                ),
            )

        except (InvalidSignature, ValueError, UnicodeError):
            raise HTTPException(403, "Invalid command signature")

        consumed = db.execute(
            update(PiCloudChallenge)
            .execution_options(synchronize_session=False)
            .where(
                PiCloudChallenge.challenge_id
                == request.challenge_id,
                PiCloudChallenge.state == "pending",
                PiCloudChallenge.expires_at > now,
            )
            .values(state="commands_fetched")
        )

        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Challenge unavailable")

        db.execute(
            update(PiQueuedCommand)
            .execution_options(synchronize_session=False)
            .where(
                PiQueuedCommand.hardware_id == pi.hardware_id,
                PiQueuedCommand.state == "queued",
                PiQueuedCommand.expires_at <= now,
            )
            .values(state="expired")
        )

        commands = db.scalars(
            select(PiQueuedCommand)
            .where(
                PiQueuedCommand.hardware_id == pi.hardware_id,
                PiQueuedCommand.state == "queued",
                PiQueuedCommand.command.in_(["start", "stop"]),
                PiQueuedCommand.expires_at > now,
            )
            .order_by(PiQueuedCommand.created_at)
            .limit(1)
        ).all()

        delivered = []

        for command in commands:
            link = db.get(
                PrinterDiscoveryLink, command.device_id
            )
            device = db.get(Device, command.device_id)

            if (
                link is None
                or link.collector_id
                != collector_id_for_pi(pi.hardware_id)
                or device is None
                or device.customer_id is None
            ):
                continue

            claimed = db.execute(
                update(PiQueuedCommand)
            .execution_options(synchronize_session=False)
                .where(
                    PiQueuedCommand.command_id
                    == command.command_id,
                    PiQueuedCommand.state == "queued",
                    PiQueuedCommand.expires_at > now,
                )
                .values(
                    state="delivered",
                    delivered_at=now,
                )
            )

            if claimed.rowcount != 1:
                continue

            delivered.append({
                "command_id": command.command_id,
                "device_id": command.device_id,
                "command": command.command,
                "expires_at": aware(
                    command.expires_at
                ).isoformat(),
                "physical_execution": False,
                "mode": "simulation",
            })

        db.commit()

        return {
            "hardware_id": pi.hardware_id,
            "commands": delivered,
            "mode": "simulation",
        }


@router.post("/simulation/ack")
def acknowledge_simulation_command(request: CommandAckProof):
    if request.result != "simulation_completed":
        raise HTTPException(400, "Unsupported command result")

    with SessionLocal() as db:
        now = datetime.now(timezone.utc)

        challenge = db.get(
            PiCloudChallenge, request.challenge_id
        )

        if (
            challenge is None
            or challenge.hardware_id != request.hardware_id
        ):
            raise HTTPException(404, "Challenge unavailable")

        if challenge.state != "pending":
            raise HTTPException(409, "Challenge already used")

        if aware(challenge.expires_at) <= now:
            raise HTTPException(410, "Challenge expired")

        pi = db.get(
            PiRegisteredDevice, request.hardware_id
        )

        if pi is None or pi.status not in {
            "registered",
            "registered_awaiting_cloud_auth",
        }:
            raise HTTPException(403, "Pi not registered")

        try:
            key = Ed25519PublicKey.from_public_bytes(
                decode_b64(pi.public_key_b64, 32)
            )

            key.verify(
                decode_b64(request.signature_b64, 64),
                simulation_ack_message(
                    challenge.challenge_id,
                    pi.hardware_id,
                    challenge.nonce_b64,
                    request.command_id,
                    request.result,
                ),
            )

        except (InvalidSignature, ValueError, UnicodeError):
            raise HTTPException(403, "Invalid acknowledgement")

        command = db.get(
            PiQueuedCommand, request.command_id
        )

        if (
            command is None
            or command.hardware_id != pi.hardware_id
            or command.command not in {"start", "stop"}
        ):
            raise HTTPException(404, "Command unavailable")

        consumed = db.execute(
            update(PiCloudChallenge)
            .execution_options(synchronize_session=False)
            .where(
                PiCloudChallenge.challenge_id
                == request.challenge_id,
                PiCloudChallenge.state == "pending",
                PiCloudChallenge.expires_at > now,
            )
            .values(state="command_acknowledged")
        )

        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Challenge unavailable")

        if command.state == "completed":
            db.commit()
            return {
                "command_id": request.command_id,
                "state": "completed",
                "physical_execution": False,
            }

        completed = db.execute(
            update(PiQueuedCommand)
            .execution_options(synchronize_session=False)
            .where(
                PiQueuedCommand.command_id
                == request.command_id,
                PiQueuedCommand.hardware_id == pi.hardware_id,
                PiQueuedCommand.state == "delivered",
                PiQueuedCommand.command.in_(["start", "stop"]),
            )
            .values(
                state="completed",
                completed_at=now,
                result_message="Simulation execution confirmed; no physical operation",
            )
        )

        if completed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Command not delivered")

        db.commit()

        return {
            "command_id": request.command_id,
            "state": "completed",
            "physical_execution": False,
        }

import os

from .pi_command_crypto import (
    physical_fetch_message,
    physical_ack_message,
)

PHYSICAL_COMMANDS = ("physical_start", "physical_stop", "physical_custom")


def physical_delivery_enabled():
    return (
        os.getenv(
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY",
            "0",
        ) == "1"
    )


def _physical_delivery(command):
    delivery = {
        "command_id": command.command_id,
        "device_id": command.device_id,
        "command": command.command,
        "expires_at": aware(command.expires_at).isoformat(),
        "physical_execution": False,
        "mode": "physical",
    }
    if command.command == "physical_custom":
        delivery["hex_code"] = command.payload
    return delivery


def claim_physical_commands(db, pi, now, *, redeliver=False):
    """Hand at most one physical command to this Pi (caller commits).

    With redeliver=True, a command already delivered to this Pi but not yet
    acknowledged is sent again (a lost response). That is safe: the Pi's
    journal refuses a command_id it has already claimed, and rejects an
    expired one before anything is transmitted to the printer.
    """
    db.execute(
        update(PiQueuedCommand)
        .execution_options(synchronize_session=False)
        .where(
            PiQueuedCommand.hardware_id == pi.hardware_id,
            PiQueuedCommand.state == "queued",
            PiQueuedCommand.expires_at <= now,
        )
        .values(state="expired")
    )

    if redeliver:
        delivered = db.scalars(
            select(PiQueuedCommand)
            .where(
                PiQueuedCommand.hardware_id == pi.hardware_id,
                PiQueuedCommand.command.in_(PHYSICAL_COMMANDS),
                PiQueuedCommand.state == "delivered",
            )
            .order_by(PiQueuedCommand.created_at)
            .limit(1)
        ).first()

        if delivered is not None:
            return [_physical_delivery(delivered)]

    # One physical operation at a time: an unresolved one blocks the rest.
    unresolved = db.scalar(
        select(PiQueuedCommand.command_id)
        .where(
            PiQueuedCommand.hardware_id == pi.hardware_id,
            PiQueuedCommand.command.in_(PHYSICAL_COMMANDS),
            PiQueuedCommand.state.in_(
                ["delivered", "uncertain"]
            ),
        )
        .limit(1)
    )

    if unresolved is not None:
        return []

    commands = db.scalars(
        select(PiQueuedCommand)
        .where(
            PiQueuedCommand.hardware_id == pi.hardware_id,
            PiQueuedCommand.state == "queued",
            PiQueuedCommand.command.in_(PHYSICAL_COMMANDS),
            PiQueuedCommand.expires_at > now,
        )
        .order_by(PiQueuedCommand.created_at)
        .limit(1)
    ).all()

    delivered = []

    for command in commands:
        link = db.get(
            PrinterDiscoveryLink, command.device_id
        )
        device = db.get(Device, command.device_id)

        if (
            link is None
            or link.collector_id
            != collector_id_for_pi(pi.hardware_id)
            or device is None
            or device.customer_id is None
            or not device.online
        ):
            continue

        claimed = db.execute(
            update(PiQueuedCommand)
            .execution_options(synchronize_session=False)
            .where(
                PiQueuedCommand.command_id
                == command.command_id,
                PiQueuedCommand.state == "queued",
                PiQueuedCommand.expires_at > now,
            )
            .values(
                state="delivered",
                delivered_at=now,
            )
        )

        if claimed.rowcount != 1:
            continue

        delivered.append(_physical_delivery(command))

    return delivered


@router.post("/physical/fetch")
def fetch_physical_commands(request: CommandFetchProof):
    if not physical_delivery_enabled():
        raise HTTPException(
            503, "Physical delivery not commissioned"
        )

    with SessionLocal() as db:
        now = datetime.now(timezone.utc)

        challenge = db.get(
            PiCloudChallenge, request.challenge_id
        )

        if (
            challenge is None
            or challenge.hardware_id != request.hardware_id
        ):
            raise HTTPException(404, "Challenge unavailable")

        if challenge.state != "pending":
            raise HTTPException(409, "Challenge already used")

        if aware(challenge.expires_at) <= now:
            raise HTTPException(410, "Challenge expired")

        pi = db.get(
            PiRegisteredDevice, request.hardware_id
        )

        if pi is None or pi.status not in {
            "registered",
            "registered_awaiting_cloud_auth",
        }:
            raise HTTPException(403, "Pi not registered")

        try:
            key = Ed25519PublicKey.from_public_bytes(
                decode_b64(pi.public_key_b64, 32)
            )

            key.verify(
                decode_b64(request.signature_b64, 64),
                physical_fetch_message(
                    challenge.challenge_id,
                    pi.hardware_id,
                    challenge.nonce_b64,
                ),
            )

        except (InvalidSignature, ValueError, UnicodeError):
            raise HTTPException(403, "Invalid command signature")

        consumed = db.execute(
            update(PiCloudChallenge)
            .execution_options(synchronize_session=False)
            .where(
                PiCloudChallenge.challenge_id
                == request.challenge_id,
                PiCloudChallenge.state == "pending",
                PiCloudChallenge.expires_at > now,
            )
            .values(state="commands_fetched")
        )

        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Challenge unavailable")

        delivered = claim_physical_commands(db, pi, now)

        db.commit()

        return {
            "hardware_id": pi.hardware_id,
            "commands": delivered,
            "mode": "physical",
        }


class PhysicalAckProof(CommandAckProof):
    detail: str = Field(
        default="", max_length=64, pattern=r"^[a-z0-9_]*$"
    )


# Printer state the Pi read back for a confirmed physical result.
CONFIRMED_STATUS = {
    "physical_start": "ready",
    "physical_stop": "stopped",
}


def _show_confirmed_status(db, command, result):
    """Show the read-back state at once instead of after the next reading."""
    if result not in {"physical_verified", "physical_already_in_state"}:
        return

    device = db.get(Device, command.device_id)
    status = CONFIRMED_STATUS.get(command.command)

    if device is not None and status is not None:
        device.status = status


def lookup_physical_command(db, pi, command_id):
    command = db.get(PiQueuedCommand, command_id)

    if (
        command is None
        or command.hardware_id != pi.hardware_id
        or command.command not in PHYSICAL_COMMANDS
    ):
        raise HTTPException(404, "Command unavailable")

    return command


def apply_physical_result(db, pi, command, result, detail, now):
    """Record a verified-signature physical result (caller commits).

    Raises HTTPException without changing anything when it cannot apply.
    """
    from .pi_command_queue import (
        PHYSICAL_OUTCOMES,
        physical_result_message,
    )

    outcome = PHYSICAL_OUTCOMES[result]["state"]
    executed = result == "physical_verified"
    message = physical_result_message(result, detail)

    # Repeated acknowledgement after a lost response.
    if command.state == outcome and (
        command.result_message == message
        or command.result_message == result
    ):
        return {
            "command_id": command.command_id,
            "state": outcome,
            "result": result.removeprefix("physical_"),
            "physical_execution": executed,
        }

    # Administrator already resolved it: keep the Pi's late evidence.
    if command.state == "resolved":
        if command.result_message in (None, "resolved"):
            db.execute(
                update(PiQueuedCommand)
                .execution_options(synchronize_session=False)
                .where(
                    PiQueuedCommand.command_id
                    == command.command_id,
                    PiQueuedCommand.state == "resolved",
                )
                .values(result_message="resolved:" + message)
            )

        return {
            "command_id": command.command_id,
            "state": "resolved",
            "result": result.removeprefix("physical_"),
            "physical_execution": False,
        }

    completed = db.execute(
        update(PiQueuedCommand)
        .execution_options(synchronize_session=False)
        .where(
            PiQueuedCommand.command_id
            == command.command_id,
            PiQueuedCommand.hardware_id == pi.hardware_id,
            PiQueuedCommand.state == "delivered",
            PiQueuedCommand.command.in_(PHYSICAL_COMMANDS),
        )
        .values(
            state=outcome,
            completed_at=now,
            result_message=message,
        )
    )

    if completed.rowcount != 1:
        raise HTTPException(409, "Command not delivered")

    _show_confirmed_status(db, command, result)

    return {
        "command_id": command.command_id,
        "state": outcome,
        "result": result.removeprefix("physical_"),
        "physical_execution": executed,
    }


@router.post("/physical/ack")
def acknowledge_physical_command(request: PhysicalAckProof):
    from .pi_command_queue import PHYSICAL_OUTCOMES

    if request.result not in PHYSICAL_OUTCOMES:
        raise HTTPException(400, "Unsupported command result")

    with SessionLocal() as db:
        now = datetime.now(timezone.utc)

        challenge = db.get(
            PiCloudChallenge, request.challenge_id
        )

        if (
            challenge is None
            or challenge.hardware_id != request.hardware_id
        ):
            raise HTTPException(404, "Challenge unavailable")

        if challenge.state != "pending":
            raise HTTPException(409, "Challenge already used")

        if aware(challenge.expires_at) <= now:
            raise HTTPException(410, "Challenge expired")

        pi = db.get(
            PiRegisteredDevice, request.hardware_id
        )

        if pi is None or pi.status not in {
            "registered",
            "registered_awaiting_cloud_auth",
        }:
            raise HTTPException(403, "Pi not registered")

        try:
            key = Ed25519PublicKey.from_public_bytes(
                decode_b64(pi.public_key_b64, 32)
            )

            key.verify(
                decode_b64(request.signature_b64, 64),
                physical_ack_message(
                    challenge.challenge_id,
                    pi.hardware_id,
                    challenge.nonce_b64,
                    request.command_id,
                    request.result,
                    request.detail,
                ),
            )

        except (InvalidSignature, ValueError, UnicodeError):
            raise HTTPException(403, "Invalid acknowledgement")

        command = lookup_physical_command(db, pi, request.command_id)

        consumed = db.execute(
            update(PiCloudChallenge)
            .execution_options(synchronize_session=False)
            .where(
                PiCloudChallenge.challenge_id
                == request.challenge_id,
                PiCloudChallenge.state == "pending",
                PiCloudChallenge.expires_at > now,
            )
            .values(state="command_acknowledged")
        )

        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Challenge unavailable")

        try:
            response = apply_physical_result(
                db, pi, command, request.result, request.detail, now
            )
        except HTTPException:
            db.rollback()
            raise

        db.commit()
        return response
