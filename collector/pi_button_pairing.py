"""GPIO button-triggered cloud pairing for an unregistered Raspberry Pi.

A momentary button wired between physical pins 11 (GPIO17) and 6 (GND)
starts a short discovery window. Never enrolls a Pi on a button press:
the technician still starts OTP verification and explicitly approves Connect.

Requires gpiozero and a working HTTPS backend connection. No GPIO package is
imported until starting the actual hardware listener, so logic can be tested
on a non-Raspberry Pi host.
"""
from __future__ import annotations

import os
import time

from .pi_cloud_service import load_service_settings
from .pi_pending_pairing_client import get_json, prove_from_pi
from .pi_pending_sender import send_pending_announcement
from .pi_identity import hardware_serial

WINDOW_SECONDS = 180
POLL_SECONDS = 3
BUTTON_GPIO = 17


def on_button_press(backend_url: str, *, announce=send_pending_announcement,
                    get=get_json, prove=prove_from_pi,
                    sleep=time.sleep, monotonic=time.monotonic,
                    hardware_id=None, emit=print) -> bool:
    """Announce once, then respond to one technician-created cloud challenge.

    Returns True only after a challenge was proven and its one-time physical
    confirmation code was shown locally. Does not approve or register the Pi.
    """
    if hardware_id is None:
        serial = hardware_serial()
        if not serial:
            raise RuntimeError("Raspberry Pi hardware serial unavailable")
        hardware_id = "pi-" + serial
    try:
        announce(backend_url)
    except PermissionError:
        # The existing announce API rejects already-registered devices (409).
        emit("Pi announcement rejected; if already registered, use cloud heartbeat.")
        return False

    emit("Pairing window opened. Technician: select this Pi in Care-Inspector.")
    deadline = monotonic() + WINDOW_SECONDS
    path = f"/api/pi-pending/device/{hardware_id}/challenge"
    while monotonic() < deadline:
        try:
            challenge = get(backend_url, path)
        except LookupError:
            sleep(min(POLL_SECONDS, max(0, deadline - monotonic())))
            continue
        if challenge.get("hardware_id") != hardware_id or challenge.get("status") != "awaiting_pi_key_proof":
            raise ValueError("Unexpected server pairing challenge")
        result = prove(backend_url)
        code = result.get("physical_code")
        if (result.get("status") != "cloud_key_verified"
                or not isinstance(code, str) or len(code) != 10):
            raise ValueError("Backend did not confirm cloud key proof")
        emit("Physical verification code: " + code)
        emit("Enter this code in the technician website before the pairing expires.")
        return True
    emit("Pairing window expired. Press the Pi button to try again.")
    return False


def main() -> None:
    backend_url, _ = load_service_settings(os.environ)
    try:
        from gpiozero import Button
    except ImportError as exc:
        raise RuntimeError("Install gpiozero on the Raspberry Pi before enabling the GPIO listener") from exc

    # Active-low button between GPIO17 and GND; internal pull-up enabled.
    button = Button(BUTTON_GPIO, pull_up=True, bounce_time=0.15)
    print("Care-Inspector physical pairing button ready on GPIO17.")
    try:
        while True:
            button.wait_for_press()
            try:
                on_button_press(backend_url)
            except (ConnectionError, PermissionError, ValueError, OSError) as exc:
                # Avoid printing body/keys from remote exceptions.
                print("Pairing attempt failed:", type(exc).__name__)
            button.wait_for_release()
    finally:
        button.close()


if __name__ == "__main__":
    main()
