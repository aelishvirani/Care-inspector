"""Local safety policy for future physical printer commands."""

import os


ALLOWED_OPERATIONS = frozenset({"start", "stop"})
# "custom": a configured Modbus register write, limited on the Pi to the
# registers in CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS.
PHYSICAL_OPERATIONS = ALLOWED_OPERATIONS | {"custom"}


def validate_operation(command, environ=None):
    env = os.environ if environ is None else environ

    if command not in PHYSICAL_OPERATIONS:
        raise ValueError("Unsupported printer operation")

    if env.get("CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS", "0") != "1":
        raise PermissionError("Physical printer execution disabled")

    return command


def validate_command_target(command, expected_device_id, now=None):
    """Validate printer identity and command expiry before execution."""
    from datetime import datetime, timezone
    from uuid import UUID

    if command.get("device_id") != expected_device_id:
        raise PermissionError("Printer identity mismatch")

    command_id = command.get("command_id", "")

    if str(UUID(command_id)) != command_id:
        raise ValueError("Invalid command identifier")

    expires_at = datetime.fromisoformat(command["expires_at"])

    if expires_at.tzinfo is None:
        raise ValueError("Command expiry must include timezone")

    now = now or datetime.now(timezone.utc)

    if expires_at <= now:
        raise PermissionError("Command expired")

    return True


def validate_simulation_operation(command, environ=None):
    env = os.environ if environ is None else environ

    if command not in ALLOWED_OPERATIONS:
        raise ValueError("Unsupported simulation operation")

    if env.get(
        "CARE_INSPECTOR_ENABLE_SIMULATION_COMMANDS", "0"
    ) != "1":
        raise PermissionError("Simulation execution disabled")

    return command
