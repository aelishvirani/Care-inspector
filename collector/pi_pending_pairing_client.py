"""One-shot Raspberry Pi cloud pairing proof; no Bluetooth or registration.

Run only after a technician starts a three-minute pairing window.
A successful proof demonstrates possession of the existing Pi key; it does
NOT establish physical ownership, authorize Connect, or issue API access.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .pi_cloud_auth_client import post_json
from .pi_cloud_service import load_service_settings
from .pi_identity import hardware_serial
from .pi_pairing_agent import (
    DEFAULT_KEY_PATH,
    load_or_create_private_key,
    signed_message,
)


def get_json(base_url: str, path: str, *, timeout: int = 10) -> dict:
    """Fetch a public challenge over verified HTTPS (HTTP only on localhost)."""
    parsed = urlsplit(base_url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if ((parsed.scheme != "https" and not (parsed.scheme == "http" and local))
            or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
        raise ValueError("Backend URL must be HTTPS, except localhost testing")
    if not path.startswith("/api/pi-pending/device/"):
        raise ValueError("Invalid pending-pairing endpoint")
    req = Request(base_url.rstrip("/") + path, method="GET")
    try:
        with urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            raise LookupError("No active pairing challenge for this Raspberry Pi") from exc
        if exc.code >= 500:
            raise ConnectionError("Care-Inspector backend unavailable") from exc
        raise PermissionError("Care-Inspector rejected pairing challenge request") from exc
    except URLError as exc:
        raise ConnectionError("Care-Inspector pairing network unavailable") from exc


def prove_pending_pairing(backend_url: str, hardware_id: str, key, *,
                          get=get_json, post=post_json) -> dict:
    """Sign one current server challenge and submit proof; no enrollment."""
    from .pi_pairing_agent import HARDWARE_ID_RE
    if not HARDWARE_ID_RE.fullmatch(hardware_id):
        raise ValueError("Invalid Raspberry Pi hardware ID")
    path = f"/api/pi-pending/device/{hardware_id}"
    challenge = get(backend_url, path + "/challenge")
    if challenge.get("hardware_id") != hardware_id or challenge.get("status") != "awaiting_pi_key_proof":
        raise ValueError("Unexpected pairing challenge identity or status")
    pairing_id = challenge["pairing_id"]
    message = signed_message(pairing_id, hardware_id, challenge["challenge_b64"])
    signature = base64.b64encode(key.sign(message)).decode("ascii")
    response = post(backend_url, path + "/prove", {
        "pairing_id": pairing_id,
        "signature_b64": signature,
    })
    if (response.get("pairing_id") != pairing_id
            or response.get("status") != "cloud_key_verified"
            or response.get("registered") is not False
            or response.get("physical_confirmation_required") is not True):
        raise ValueError("Unexpected pairing verification response")
    return response


def prove_from_pi(backend_url: str, *, key_path: Path = DEFAULT_KEY_PATH,
                  get=get_json, post=post_json) -> dict:
    """Never regenerate a missing signing key during cloud pairing."""
    if not key_path.is_file():
        raise FileNotFoundError("Pi signing key missing; complete first-boot setup")
    serial = hardware_serial()
    if not serial:
        raise RuntimeError("Raspberry Pi hardware serial unavailable")
    key = load_or_create_private_key(key_path)
    return prove_pending_pairing(
        backend_url, "pi-" + serial, key, get=get, post=post,
    )


def main() -> None:
    backend_url, _ = load_service_settings(os.environ)
    result = prove_from_pi(backend_url)
    code = result.get("physical_code")
    if not isinstance(code, str) or len(code) != 10:
        raise RuntimeError("Backend did not provide a physical verification code")
    print("Care-Inspector physical verification code:", code)
    print("Show this code to your on-site technician. It expires with the pairing window.")


if __name__ == "__main__":
    main()
