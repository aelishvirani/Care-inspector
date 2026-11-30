"""One-time, repeatable Raspberry Pi identity preparation.

Run locally on the physical Pi as the dedicated careinspector service account.
Creates the existing Ed25519 key only if absent, never overwrites it.
No cloud registration, printer probing, MAC-based trust, or network traffic.
"""
from __future__ import annotations

import json

from .pi_identity import collect_pi_identity
from .pi_pairing_agent import load_or_create_private_key, public_key_b64


def prepare_identity(*, identity_reader=collect_pi_identity,
                     key_loader=load_or_create_private_key) -> dict[str, str]:
    """Fail closed if this is not a Pi or an existing private key is invalid."""
    identity = json.loads(identity_reader())
    hardware_id = identity["hardware_id"]
    if not isinstance(hardware_id, str) or not hardware_id.startswith("pi-"):
        raise ValueError("Invalid Raspberry Pi hardware identity")
    key = key_loader()
    return {
        "hardware_id": hardware_id,
        "public_key_b64": public_key_b64(key),
        "hostname": identity["hostname"],
        "model": identity["model"],
        "mac_address": identity.get("mac_address", ""),
    }


def main() -> None:
    # Do not log full identifiers, public keys, or the private key.
    prepare_identity()
    print("Care-Inspector Raspberry Pi identity ready; signing key preserved.")


if __name__ == "__main__":
    main()
