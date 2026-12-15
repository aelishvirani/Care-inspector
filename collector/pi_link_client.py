"""Pi side of the kept-open link: one signed exchange per round trip.

The first exchange on a connection asks /api/pi-auth/challenge for a nonce;
every reply carries the next one. Anything unexpected drops the nonce so the
next exchange starts from a fresh challenge.

post(path, payload, timeout) -> (status, body) is the kept-open transport.
"""

from __future__ import annotations

import base64

from .pi_link_crypto import MAX_LINK_ACKS, link_exchange_message
from .pi_telemetry_client import measurement_digest, normalize_measurement

CHALLENGE_PATH = "/api/pi-auth/challenge"
EXCHANGE_PATH = "/api/pi-link/exchange"

# Time for the request and reply themselves, on top of the server's wait.
NETWORK_ALLOWANCE_SECONDS = 30

PHYSICAL_COMMANDS = frozenset({
    "physical_start", "physical_stop", "physical_custom",
})


def _raise_for_status(status, body, path):
    if 200 <= status < 300:
        return

    detail = body.get("detail") if isinstance(body, dict) else None

    # Lost replies, a used/expired nonce, a busy or restarting server:
    # all recover with a fresh challenge on the next exchange.
    if status in {404, 409, 410, 429} or status >= 500:
        raise ConnectionError(f"{path}: {status} {detail or ''}".strip())

    # 400/401/403/422: wrong key, unregistered Pi or a software mismatch.
    raise PermissionError(f"Care-Inspector rejected {path}: {status} {detail}")


def confirmed_acknowledgements(sent, replies):
    """Command IDs whose results the server recorded as signed.

    Mirrors acknowledge_physical_command: the server may report the
    administrator's resolution, never a physical execution it was not told.
    """
    from .pi_operation_journal import PHYSICAL_RESULT_STATES

    by_id = {
        reply.get("command_id"): reply
        for reply in replies if isinstance(reply, dict)
    }
    confirmed, refused = [], []

    for command_id, result, _detail in sent:
        reply = by_id.get(command_id)
        expected = PHYSICAL_RESULT_STATES[result]

        if (
            reply is not None
            and reply.get("state") in {expected, "resolved"}
            and reply.get("physical_execution") is (
                result == "physical_verified"
                and reply.get("state") == expected
            )
        ):
            confirmed.append(command_id)
        else:
            refused.append((command_id, (reply or {}).get("error")))

    return confirmed, refused


def validate_commands(commands):
    if not isinstance(commands, list):
        raise ValueError("Invalid command list")

    for command in commands:
        if (
            not isinstance(command, dict)
            or command.get("command") not in PHYSICAL_COMMANDS
            or command.get("mode") != "physical"
            or command.get("physical_execution") is not False
        ):
            raise PermissionError("Unexpected command from server")

    return commands


class LinkClient:

    def __init__(self, hardware_id, key, post):
        self.hardware_id = hardware_id
        self.key = key
        self.post = post
        self.challenge = None

    def reset(self):
        self.challenge = None

    def _fresh_challenge(self):
        status, body = self.post(
            CHALLENGE_PATH, {"hardware_id": self.hardware_id},
            NETWORK_ALLOWANCE_SECONDS,
        )
        _raise_for_status(status, body, CHALLENGE_PATH)
        return body

    def exchange(self, *, reading=None, acks=(), wait_seconds=0,
                 physical=False):
        """Send one exchange; return the server's reply (already checked)."""
        acks = list(acks)[:MAX_LINK_ACKS]
        measurement = (
            normalize_measurement(reading) if reading is not None else None
        )

        challenge = self.challenge or self._fresh_challenge()
        # A nonce is used once, whatever happens to this exchange.
        self.challenge = None

        signature = self.key.sign(link_exchange_message(
            challenge["challenge_id"], self.hardware_id,
            challenge["nonce_b64"],
            measurement_digest=(
                measurement_digest(measurement)
                if measurement is not None else None
            ),
            acks=acks,
            wait_seconds=wait_seconds,
            physical=physical,
        ))

        payload = {
            "hardware_id": self.hardware_id,
            "challenge_id": challenge["challenge_id"],
            "signature_b64": base64.b64encode(signature).decode("ascii"),
            "acks": [
                {"command_id": c, "result": r, "detail": d}
                for c, r, d in acks
            ],
            "wait_seconds": wait_seconds,
            "physical": physical,
        }

        if measurement is not None:
            payload["measurement"] = measurement

        status, body = self.post(
            EXCHANGE_PATH, payload,
            wait_seconds + NETWORK_ALLOWANCE_SECONDS,
        )
        _raise_for_status(status, body, EXCHANGE_PATH)

        if (
            not isinstance(body, dict)
            or body.get("hardware_id") != self.hardware_id
            or body.get("mode") != "link"
        ):
            raise PermissionError("Unexpected link reply")

        nonce = body.get("next_challenge")

        if (
            isinstance(nonce, dict)
            and isinstance(nonce.get("challenge_id"), str)
            and isinstance(nonce.get("nonce_b64"), str)
        ):
            self.challenge = nonce

        validate_commands(body.get("commands"))

        if not physical and body["commands"]:
            raise PermissionError("Command delivered without request")

        return body
