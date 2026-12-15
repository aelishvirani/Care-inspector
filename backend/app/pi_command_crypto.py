"""Domain-separated signatures for Pi command delivery."""

from .pi_cloud_crypto import cloud_message

FETCH_DOMAIN = b"care-inspector-pi-command-fetch-v1\x00"


def command_fetch_message(
    challenge_id: str,
    hardware_id: str,
    nonce_b64: str,
) -> bytes:
    return FETCH_DOMAIN + cloud_message(
        challenge_id,
        hardware_id,
        nonce_b64,
    )


ACK_DOMAIN = b"care-inspector-pi-command-ack-v1\x00"


def command_ack_message(
    challenge_id: str,
    hardware_id: str,
    nonce_b64: str,
    command_id: str,
    result: str,
) -> bytes:
    import uuid

    if str(uuid.UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    if result != "dry_run_completed":
        raise ValueError("Unsupported command result")

    return (
        ACK_DOMAIN
        + cloud_message(
            challenge_id,
            hardware_id,
            nonce_b64,
        )
        + b"\x00"
        + command_id.encode("ascii")
        + b"\x00"
        + result.encode("ascii")
    )


SIMULATION_FETCH_DOMAIN = b"care-inspector-pi-simulation-fetch-v1\x00"


def simulation_fetch_message(
    challenge_id: str,
    hardware_id: str,
    nonce_b64: str,
) -> bytes:
    return SIMULATION_FETCH_DOMAIN + cloud_message(
        challenge_id,
        hardware_id,
        nonce_b64,
    )


SIMULATION_ACK_DOMAIN = b"care-inspector-pi-simulation-ack-v1\x00"


def simulation_ack_message(
    challenge_id: str,
    hardware_id: str,
    nonce_b64: str,
    command_id: str,
    result: str,
) -> bytes:
    import uuid

    if str(uuid.UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    if result != "simulation_completed":
        raise ValueError("Unsupported simulation result")

    return (
        SIMULATION_ACK_DOMAIN
        + cloud_message(
            challenge_id,
            hardware_id,
            nonce_b64,
        )
        + b"\x00"
        + command_id.encode("ascii")
        + b"\x00"
        + result.encode("ascii")
    )


PHYSICAL_FETCH_DOMAIN = b"care-inspector-pi-physical-fetch-v1\x00"
PHYSICAL_ACK_DOMAIN = b"care-inspector-pi-physical-ack-v1\x00"


def physical_fetch_message(
    challenge_id,
    hardware_id,
    nonce_b64,
):
    return PHYSICAL_FETCH_DOMAIN + cloud_message(
        challenge_id,
        hardware_id,
        nonce_b64,
    )


# Signed physical outcomes. Each code states what the Pi can prove:
# verified          written, accepted by Modbus, target state read back
# already_in_state  no write needed; requested state read back
# rejected          definitely not transmitted (safe to queue again)
# refused           transmitted; printer returned a Modbus exception
# accepted_unverified  accepted by Modbus; target state not confirmed
# uncertain         may have been transmitted; outcome unknown
# written           custom register write accepted by Modbus; its effect
#                   is not checked (no readback is defined for it)
# completed/failed  legacy codes from earlier Pi software
PHYSICAL_RESULTS = frozenset({
    "physical_verified",
    "physical_already_in_state",
    "physical_rejected",
    "physical_refused",
    "physical_accepted_unverified",
    "physical_uncertain",
    "physical_written",
    "physical_completed",
    "physical_failed",
})


def validate_physical_detail(detail):
    import re

    if detail is None or detail == "":
        return ""

    if not isinstance(detail, str) or not re.fullmatch(
        r"[a-z0-9_]{1,64}", detail
    ):
        raise ValueError("Invalid physical result detail")

    return detail


def physical_ack_message(
    challenge_id,
    hardware_id,
    nonce_b64,
    command_id,
    result,
    detail="",
):
    from uuid import UUID

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    if result not in PHYSICAL_RESULTS:
        raise ValueError("Unsupported physical command result")

    detail = validate_physical_detail(detail)

    message = (
        PHYSICAL_ACK_DOMAIN
        + cloud_message(
            challenge_id,
            hardware_id,
            nonce_b64,
        )
        + b"\x00"
        + command_id.encode("ascii")
        + b"\x00"
        + result.encode("ascii")
    )

    # An empty detail keeps the original v1 message byte-for-byte.
    if detail:
        message += b"\x00" + detail.encode("ascii")

    return message
