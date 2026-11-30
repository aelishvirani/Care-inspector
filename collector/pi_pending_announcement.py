"""Create an untrusted, signed Pi discovery announcement for future HTTPS delivery.

A new Pi has no cloud trust yet: signatures only establish continuity of its
self-generated key, not physical ownership. Server must not authorize devices,
printer control, or telemetry based on this announcement alone.
"""
from __future__ import annotations

import base64
import json

from .pi_first_boot import prepare_identity
from .pi_pairing_agent import load_or_create_private_key

DOMAIN = b"care-inspector-pi-pending-announcement-v1\\x00"


def canonical_announcement(identity: dict[str, str]) -> bytes:
    required = {"hardware_id", "hostname", "model", "mac_address", "public_key_b64"}
    if not isinstance(identity, dict) or set(identity) != required:
        raise ValueError("Invalid pending discovery identity")
    if not all(isinstance(v, str) for v in identity.values()):
        raise ValueError("Invalid pending discovery field")
    return json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def build_pending_announcement(*, identity_provider=prepare_identity,
                               key_provider=load_or_create_private_key) -> dict:
    identity = identity_provider()
    key = key_provider()
    # Prevent accidentally advertising mismatched public key material.
    from .pi_pairing_agent import public_key_b64
    if identity["public_key_b64"] != public_key_b64(key):
        raise ValueError("Identity and signing key do not match")
    payload = canonical_announcement(identity)
    return {
        "identity": identity,
        "signature_b64": base64.b64encode(key.sign(DOMAIN + payload)).decode("ascii"),
    }
