"""Signature for one Pi link exchange (telemetry + results + command wait).

Mirrored byte-for-byte by backend/app/pi_link_crypto.py. Each exchange is
signed over a single-use server nonce; the server hands out the next nonce
in its reply, so a kept-open connection needs no extra challenge round trip.
"""

from uuid import UUID

from .pi_cloud_auth_client import cloud_message
from .pi_command_crypto import PHYSICAL_RESULTS, validate_physical_detail

LINK_DOMAIN = b"care-inspector-pi-link-exchange-v1\x00"
MAX_LINK_ACKS = 5
MAX_LINK_WAIT_SECONDS = 20


def link_exchange_message(
    challenge_id, hardware_id, nonce_b64, *,
    measurement_digest, acks, wait_seconds, physical,
):
    """Bytes the Pi signs. acks: sequence of (command_id, result, detail)."""
    if measurement_digest is not None and len(measurement_digest) != 32:
        raise ValueError("Invalid measurement digest")

    if (
        type(wait_seconds) is not int
        or not 0 <= wait_seconds <= MAX_LINK_WAIT_SECONDS
    ):
        raise ValueError("Invalid wait")

    if type(physical) is not bool:
        raise ValueError("Invalid physical flag")

    acks = list(acks)

    if len(acks) > MAX_LINK_ACKS:
        raise ValueError("Too many acknowledgements")

    message = (
        LINK_DOMAIN
        + cloud_message(challenge_id, hardware_id, nonce_b64)
        + b"\x00"
        + (b"M" + measurement_digest if measurement_digest else b"-")
        + b"\x00" + str(wait_seconds).encode("ascii")
        + b"\x00" + (b"1" if physical else b"0")
        + b"\x00" + str(len(acks)).encode("ascii")
    )

    for command_id, result, detail in acks:
        if str(UUID(command_id)) != command_id:
            raise ValueError("Invalid command identifier")

        if result not in PHYSICAL_RESULTS:
            raise ValueError("Unsupported physical command result")

        detail = validate_physical_detail(detail)

        message += (
            b"\x00" + command_id.encode("ascii")
            + b"\x01" + result.encode("ascii")
            + b"\x01" + detail.encode("ascii")
        )

    return message
