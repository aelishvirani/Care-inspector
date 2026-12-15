"""Secure Pi command retrieval — dry-run only."""

import base64
from pathlib import Path

from .pi_cloud_auth_client import post_json
from .pi_command_crypto import command_fetch_message
from .pi_identity import hardware_serial
from .pi_pairing_agent import (
    DEFAULT_KEY_PATH,
    load_or_create_private_key,
)


def fetch_commands(
    backend_url,
    hardware_id,
    key,
    *,
    post=post_json,
):
    challenge = post(
        backend_url,
        "/api/pi-auth/challenge",
        {"hardware_id": hardware_id},
    )

    challenge_id = challenge["challenge_id"]

    signature = key.sign(
        command_fetch_message(
            challenge_id,
            hardware_id,
            challenge["nonce_b64"],
        )
    )

    response = post(
        backend_url,
        "/api/pi-commands/fetch",
        {
            "hardware_id": hardware_id,
            "challenge_id": challenge_id,
            "signature_b64": base64.b64encode(
                signature
            ).decode("ascii"),
        },
    )

    if response.get("hardware_id") != hardware_id:
        raise PermissionError("Unexpected Pi identity")

    if response.get("mode") != "dry_run":
        raise PermissionError("Unsupported command mode")

    commands = response.get("commands")

    if not isinstance(commands, list):
        raise ValueError("Invalid command response")

    for command in commands:
        if not isinstance(command, dict):
            raise ValueError("Invalid command")

        if (
            command.get("command") != "dry_run"
            or command.get("physical_execution") is not False
        ):
            raise PermissionError(
                "Physical command execution disabled"
            )

    return commands


def fetch_from_pi(
    backend_url,
    key_path: Path = DEFAULT_KEY_PATH,
    *,
    post=post_json,
):
    if not key_path.is_file():
        raise FileNotFoundError(
            "Registered Pi signing key missing"
        )

    serial = hardware_serial()

    if not serial:
        raise RuntimeError(
            "Raspberry Pi hardware ID unavailable"
        )

    key = load_or_create_private_key(key_path)

    return fetch_commands(
        backend_url,
        "pi-" + serial,
        key,
        post=post,
    )


from .pi_command_crypto import command_ack_message


def acknowledge_command(
    backend_url,
    hardware_id,
    key,
    command_id,
    *,
    post=post_json,
):
    result = "dry_run_completed"

    challenge = post(
        backend_url,
        "/api/pi-auth/challenge",
        {"hardware_id": hardware_id},
    )

    challenge_id = challenge["challenge_id"]

    signature = key.sign(
        command_ack_message(
            challenge_id,
            hardware_id,
            challenge["nonce_b64"],
            command_id,
            result,
        )
    )

    response = post(
        backend_url,
        "/api/pi-commands/ack",
        {
            "hardware_id": hardware_id,
            "challenge_id": challenge_id,
            "command_id": command_id,
            "result": result,
            "signature_b64": base64.b64encode(
                signature
            ).decode("ascii"),
        },
    )

    if (
        response.get("command_id") != command_id
        or response.get("state") != "completed"
        or response.get("physical_execution") is not False
    ):
        raise PermissionError(
            "Invalid command acknowledgement"
        )

    return response


def acknowledge_from_pi(
    backend_url,
    command_id,
    key_path: Path = DEFAULT_KEY_PATH,
    *,
    post=post_json,
):
    if not key_path.is_file():
        raise FileNotFoundError(
            "Registered Pi signing key missing"
        )

    serial = hardware_serial()

    if not serial:
        raise RuntimeError(
            "Raspberry Pi hardware ID unavailable"
        )

    key = load_or_create_private_key(key_path)

    return acknowledge_command(
        backend_url,
        "pi-" + serial,
        key,
        command_id,
        post=post,
    )


from .pi_command_crypto import (
    simulation_fetch_message,
    simulation_ack_message,
)


def fetch_simulation_commands(
    backend_url,
    hardware_id,
    key,
    *,
    post=post_json,
):
    challenge = post(
        backend_url,
        "/api/pi-auth/challenge",
        {"hardware_id": hardware_id},
    )

    challenge_id = challenge["challenge_id"]

    signature = key.sign(
        simulation_fetch_message(
            challenge_id,
            hardware_id,
            challenge["nonce_b64"],
        )
    )

    response = post(
        backend_url,
        "/api/pi-commands/simulation/fetch",
        {
            "hardware_id": hardware_id,
            "challenge_id": challenge_id,
            "signature_b64": base64.b64encode(
                signature
            ).decode("ascii"),
        },
    )

    if response.get("hardware_id") != hardware_id:
        raise PermissionError("Unexpected Pi identity")

    if response.get("mode") != "simulation":
        raise PermissionError("Unsupported command mode")

    commands = response.get("commands")

    if not isinstance(commands, list):
        raise ValueError("Invalid command response")

    for command in commands:
        if not isinstance(command, dict):
            raise ValueError("Invalid command")

        if (
            command.get("command") not in {"start", "stop"}
            or command.get("mode") != "simulation"
            or command.get("physical_execution") is not False
        ):
            raise PermissionError(
                "Physical command execution disabled"
            )

    return commands


def fetch_simulation_from_pi(
    backend_url,
    key_path: Path = DEFAULT_KEY_PATH,
    *,
    post=post_json,
):
    if not key_path.is_file():
        raise FileNotFoundError(
            "Registered Pi signing key missing"
        )

    serial = hardware_serial()

    if not serial:
        raise RuntimeError(
            "Raspberry Pi hardware ID unavailable"
        )

    key = load_or_create_private_key(key_path)

    return fetch_simulation_commands(
        backend_url,
        "pi-" + serial,
        key,
        post=post,
    )


def acknowledge_simulation_command(
    backend_url,
    hardware_id,
    key,
    command_id,
    *,
    post=post_json,
):
    result = "simulation_completed"

    challenge = post(
        backend_url,
        "/api/pi-auth/challenge",
        {"hardware_id": hardware_id},
    )

    challenge_id = challenge["challenge_id"]

    signature = key.sign(
        simulation_ack_message(
            challenge_id,
            hardware_id,
            challenge["nonce_b64"],
            command_id,
            result,
        )
    )

    response = post(
        backend_url,
        "/api/pi-commands/simulation/ack",
        {
            "hardware_id": hardware_id,
            "challenge_id": challenge_id,
            "command_id": command_id,
            "result": result,
            "signature_b64": base64.b64encode(
                signature
            ).decode("ascii"),
        },
    )

    if (
        response.get("command_id") != command_id
        or response.get("state") != "completed"
        or response.get("physical_execution") is not False
    ):
        raise PermissionError(
            "Invalid command acknowledgement"
        )

    return response


def acknowledge_simulation_from_pi(
    backend_url,
    command_id,
    key_path: Path = DEFAULT_KEY_PATH,
    *,
    post=post_json,
):
    if not key_path.is_file():
        raise FileNotFoundError(
            "Registered Pi signing key missing"
        )

    serial = hardware_serial()

    if not serial:
        raise RuntimeError(
            "Raspberry Pi hardware ID unavailable"
        )

    key = load_or_create_private_key(key_path)

    return acknowledge_simulation_command(
        backend_url,
        "pi-" + serial,
        key,
        command_id,
        post=post,
    )

from .pi_command_crypto import (
    physical_fetch_message,
    physical_ack_message,
)


def fetch_physical_commands(
    backend_url,
    hardware_id,
    key,
    *,
    post=post_json,
):
    challenge = post(
        backend_url,
        "/api/pi-auth/challenge",
        {"hardware_id": hardware_id},
    )

    challenge_id = challenge["challenge_id"]

    signature = key.sign(
        physical_fetch_message(
            challenge_id,
            hardware_id,
            challenge["nonce_b64"],
        )
    )

    response = post(
        backend_url,
        "/api/pi-commands/physical/fetch",
        {
            "hardware_id": hardware_id,
            "challenge_id": challenge_id,
            "signature_b64": base64.b64encode(
                signature
            ).decode("ascii"),
        },
    )

    if response.get("hardware_id") != hardware_id:
        raise PermissionError("Unexpected Pi identity")

    if response.get("mode") != "physical":
        raise PermissionError("Unsupported command mode")

    commands = response.get("commands")

    if not isinstance(commands, list):
        raise ValueError("Invalid command response")

    for command in commands:
        if not isinstance(command, dict):
            raise ValueError("Invalid command")

        if (
            command.get("command") not in {
                "physical_start", "physical_stop", "physical_custom",
            }
            or command.get("mode") != "physical"
            or command.get("physical_execution") is not False
        ):
            raise PermissionError(
                "Physical command execution disabled"
            )

    return commands


def fetch_physical_from_pi(
    backend_url,
    key_path: Path = DEFAULT_KEY_PATH,
    *,
    post=post_json,
):
    if not key_path.is_file():
        raise FileNotFoundError(
            "Registered Pi signing key missing"
        )

    serial = hardware_serial()

    if not serial:
        raise RuntimeError(
            "Raspberry Pi hardware ID unavailable"
        )

    key = load_or_create_private_key(key_path)

    return fetch_physical_commands(
        backend_url,
        "pi-" + serial,
        key,
        post=post,
    )


def acknowledge_physical_command(
    backend_url,
    hardware_id,
    key,
    command_id,
    result,
    *,
    detail="",
    post=post_json,
):
    from .pi_operation_journal import PHYSICAL_RESULT_STATES

    if result not in PHYSICAL_RESULT_STATES:
        raise ValueError("Invalid physical result")

    challenge = post(
        backend_url,
        "/api/pi-auth/challenge",
        {"hardware_id": hardware_id},
    )

    challenge_id = challenge["challenge_id"]

    signature = key.sign(
        physical_ack_message(
            challenge_id,
            hardware_id,
            challenge["nonce_b64"],
            command_id,
            result,
            detail,
        )
    )

    payload = {
        "hardware_id": hardware_id,
        "challenge_id": challenge_id,
        "command_id": command_id,
        "result": result,
        "signature_b64": base64.b64encode(
            signature
        ).decode("ascii"),
    }

    if detail:
        payload["detail"] = detail

    response = post(
        backend_url,
        "/api/pi-commands/physical/ack",
        payload,
    )

    # An administrator may have resolved an unresolved command before the
    # late acknowledgement arrived; the backend records it either way.
    expected_state = PHYSICAL_RESULT_STATES[result]

    if (
        response.get("command_id") != command_id
        or response.get("state") not in {expected_state, "resolved"}
        or response.get("physical_execution")
        is not (
            result == "physical_verified"
            and response.get("state") == expected_state
        )
    ):
        raise PermissionError(
            "Invalid command acknowledgement"
        )

    return response


def acknowledge_physical_from_pi(
    backend_url,
    command_id,
    result,
    key_path: Path = DEFAULT_KEY_PATH,
    *,
    detail="",
    post=post_json,
):
    if not key_path.is_file():
        raise FileNotFoundError(
            "Registered Pi signing key missing"
        )

    serial = hardware_serial()

    if not serial:
        raise RuntimeError(
            "Raspberry Pi hardware ID unavailable"
        )

    key = load_or_create_private_key(key_path)

    return acknowledge_physical_command(
        backend_url,
        "pi-" + serial,
        key,
        command_id,
        result,
        detail=detail,
        post=post,
    )
