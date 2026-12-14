"""Client-side signatures for secure Pi command delivery."""

from .pi_cloud_auth_client import cloud_message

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
