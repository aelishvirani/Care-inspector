"""Isolated simulation of secure printer operation handling.

No physical printer communication is permitted.
"""

from .pi_operation_policy import (
    validate_simulation_operation,
    validate_command_target,
)
from .pi_operation_journal import (
    claim_command,
    complete_simulation,
    get_command_state,
)


def simulate_operation(
    command,
    expected_device_id,
    db_path,
    environ=None,
):
    operation = validate_simulation_operation(
        command["command"], environ
    )

    validate_command_target(
        command, expected_device_id
    )

    command_id = command["command_id"]

    if not claim_command(db_path, command_id):
        return {
            "command_id": command_id,
            "state": get_command_state(
                db_path, command_id
            ),
            "duplicate": True,
            "physical_execution": False,
        }

    if not complete_simulation(
        db_path, command_id
    ):
        raise RuntimeError("Result recording failed")

    return {
        "command_id": command_id,
        "command": operation,
        "state": "completed",
        "duplicate": False,
        "mode": "simulation",
        "physical_execution": False,
    }
