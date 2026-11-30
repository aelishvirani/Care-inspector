"""Verification of untrusted pre-enrollment Raspberry Pi announcements.

A valid signature proves possession of a self-generated key only.
This module never registers a Pi, assigns customers, or grants telemetry access.
"""
from __future__ import annotations

import base64
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from collector.pi_pending_announcement import DOMAIN, canonical_announcement

_HARDWARE_ID = re.compile(r"^pi-[a-zA-Z0-9:_-]{5,125}$")
_MAC = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")


def verify_pending_announcement(data: dict) -> dict[str, str]:
    """Return normalized untrusted device metadata; raise ValueError on failure."""
    if not isinstance(data, dict) or set(data) != {"identity", "signature_b64"}:
        raise ValueError("Invalid pending announcement structure")
    identity = data["identity"]
    try:
        payload = canonical_announcement(identity)
        hardware_id = identity["hardware_id"]
        hostname = identity["hostname"]
        model = identity["model"]
        mac = identity["mac_address"]
        if not _HARDWARE_ID.fullmatch(hardware_id):
            raise ValueError("Invalid Pi hardware ID")
        if not (1 <= len(hostname) <= 128 and 1 <= len(model) <= 128):
            raise ValueError("Invalid Pi name or model")
        if mac and not _MAC.fullmatch(mac):
            raise ValueError("Invalid Pi MAC address")
        if len(payload) > 1024:
            raise ValueError("Identity payload too large")
        key_bytes = base64.b64decode(identity["public_key_b64"], validate=True)
        signature = base64.b64decode(data["signature_b64"], validate=True)
        if len(key_bytes) != 32 or len(signature) != 64:
            raise ValueError("Invalid Ed25519 material")
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature, DOMAIN + payload)
    except (ValueError, KeyError, TypeError, UnicodeError, InvalidSignature) as exc:
        raise ValueError("Invalid pending announcement") from exc
    return dict(identity)
