"""Pi side of the kept-open link: one signed exchange per round trip.

The first exchange on a connection asks /api/pi-auth/challenge for a nonce;
every reply carries the next one. Anything unexpected drops the nonce so the
next exchange starts from a fresh challenge.

post(path, payload, timeout) -> (status, body) is the kept-open transport.

Clock: the Pi has no clock battery and often no NTP over NB-IoT, so after a
reboot its clock can be hours or days behind. Every reply carries the
backend's time; the difference is kept and added to each reading's
timestamp. The Pi's system clock itself is never changed.
"""

from __future__ import annotations

import base64
import logging
import time
from datetime import datetime, timedelta, timezone

from .pi_link_crypto import MAX_LINK_ACKS, link_exchange_message
from .pi_telemetry_client import (
    measurement_digest,
    normalize_measurement,
    without_signals,
)

CHALLENGE_PATH = "/api/pi-auth/challenge"
EXCHANGE_PATH = "/api/pi-link/exchange"

# Time for the request and reply themselves, on top of the server's wait.
NETWORK_ALLOWANCE_SECONDS = 30

# Backend feature: accepts warning_active / remote_control in readings.
PRINTER_SIGNALS = "printer_signals"

# Backend feature: delivers printer settings (IP/port) over the link.
PRINTER_TARGETS = "printer_targets"

# The backend refuses readings more than 120 s off; warn well before that.
CLOCK_WARNING_SECONDS = 60

LOG = logging.getLogger(__name__)


def parse_server_time(value):
    """The backend's time from a reply, or None if absent or malformed."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def corrected_reading(reading, offset_seconds):
    """A copy of the reading with its timestamp moved by the clock offset."""
    if reading is None or not offset_seconds or not isinstance(reading, dict):
        return reading
    try:
        stamp = datetime.fromisoformat(
            str(reading["timestamp"]).replace("Z", "+00:00")
        )
    except (KeyError, ValueError):
        return reading  # normalize_measurement reports it
    if stamp.tzinfo is None:
        return reading
    stamp = stamp.astimezone(timezone.utc) + timedelta(seconds=offset_seconds)
    return {**reading,
            "timestamp": stamp.isoformat().replace("+00:00", "Z")}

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


def validate_targets(targets):
    """Shape check of delivered printer settings (content: TargetSource)."""
    if targets is None:
        return
    if (
        not isinstance(targets, dict)
        or type(targets.get("version")) is not int
        or targets["version"] < 0
        or not isinstance(targets.get("printers"), list)
    ):
        raise PermissionError("Unexpected printer settings from server")


class LinkClient:

    def __init__(self, hardware_id, key, post, *, wall_clock=time.time):
        self.hardware_id = hardware_id
        self.key = key
        self.post = post
        self.challenge = None
        self.wall_clock = wall_clock
        # Backend time minus Pi time, in seconds (None until first reply).
        self.clock_offset = None
        self.clock_warned = False
        # Features the backend announced (in every challenge/link reply).
        self.backend_features = frozenset()

    def _learn_features(self, body):
        features = body.get("features") if isinstance(body, dict) else None
        if isinstance(features, list):
            self.backend_features = frozenset(
                f for f in features if isinstance(f, str)
            )

    def _learn_clock(self, body):
        server = parse_server_time(
            body.get("server_time") if isinstance(body, dict) else None
        )
        if server is None:
            return
        offset = server.timestamp() - self.wall_clock()
        self.clock_offset = offset

        if abs(offset) > CLOCK_WARNING_SECONDS:
            if not self.clock_warned:
                self.clock_warned = True
                LOG.warning(
                    "Pi clock is %.0f s %s the backend; readings are "
                    "stamped with backend time instead",
                    abs(offset), "behind" if offset > 0 else "ahead of",
                )
        elif self.clock_warned:
            self.clock_warned = False
            LOG.info("Pi clock now matches the backend")

    def reset(self):
        self.challenge = None

    def _fresh_challenge(self):
        status, body = self.post(
            CHALLENGE_PATH, {"hardware_id": self.hardware_id},
            NETWORK_ALLOWANCE_SECONDS,
        )
        _raise_for_status(status, body, CHALLENGE_PATH)
        self._learn_clock(body)
        self._learn_features(body)
        return body

    def exchange(self, *, reading=None, acks=(), wait_seconds=0,
                 physical=False, target_version=None):
        """Send one exchange; return the server's reply (already checked)."""
        acks = list(acks)[:MAX_LINK_ACKS]

        # Fetched first, so a just-started Pi learns the clock before its
        # first reading is stamped.
        challenge = self.challenge or self._fresh_challenge()

        reading = corrected_reading(reading, self.clock_offset)
        if reading is not None and PRINTER_SIGNALS not in self.backend_features:
            reading = without_signals(reading)
        measurement = (
            normalize_measurement(reading) if reading is not None else None
        )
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

        # Only a backend that delivers printer settings knows this field.
        if (
            target_version is not None
            and PRINTER_TARGETS in self.backend_features
        ):
            payload["target_version"] = target_version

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

        self._learn_clock(body)
        self._learn_features(body)

        nonce = body.get("next_challenge")

        if (
            isinstance(nonce, dict)
            and isinstance(nonce.get("challenge_id"), str)
            and isinstance(nonce.get("nonce_b64"), str)
        ):
            self.challenge = nonce

        validate_commands(body.get("commands"))
        validate_targets(body.get("targets"))

        if not physical and body["commands"]:
            raise PermissionError("Command delivered without request")

        return body
