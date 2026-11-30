"""One-shot untrusted Pi discovery announcement over HTTPS.

Run on the physical Pi after identity setup. Does not enroll a Pi, connect a
printer, or start background traffic. The backend treats the sighting as
untrusted until separate technician/physical verification.
"""
from __future__ import annotations

import os
from pathlib import Path

from .pi_cloud_auth_client import post_json
from .pi_cloud_service import load_service_settings
from .pi_pairing_agent import DEFAULT_KEY_PATH
from .pi_pending_announcement import build_pending_announcement


def send_pending_announcement(backend_url: str, *, key_path: Path = DEFAULT_KEY_PATH,
                              post=post_json) -> dict:
    if not key_path.is_file():
        raise FileNotFoundError("Pi signing key missing; complete first-boot setup")
    # Avoid an unintentional new signing identity by using only the existing key.
    from .pi_first_boot import prepare_identity
    from .pi_pairing_agent import load_or_create_private_key
    key = load_or_create_private_key(key_path)
    identity = prepare_identity(key_loader=lambda: key)
    announcement = build_pending_announcement(
        identity_provider=lambda: identity, key_provider=lambda: key,
    )
    response = post(backend_url, "/api/pi-pending/announce", announcement)
    if response.get("status") != "pending_unverified" or response.get("registered") is not False:
        raise RuntimeError("Unexpected pending announcement response")
    return response


def main() -> None:
    backend_url, _ = load_service_settings(os.environ)
    send_pending_announcement(backend_url)
    print("Care-Inspector Pi announced as unverified; technician approval still required.")


if __name__ == "__main__":
    main()
