"""Independent secure simulation worker. No printer I/O."""

import logging
import os
import time
from pathlib import Path

from .pi_command_client import (
    fetch_simulation_from_pi,
    acknowledge_simulation_from_pi,
)
from .pi_operation_executor import simulate_operation
from .pi_operation_journal import (
    queue_acknowledgement,
    pending_acknowledgements,
    mark_acknowledged,
)
from .transports.cloud_transaction import cloud_transaction

LOG = logging.getLogger(__name__)


def run_once(
    environ=None,
    fetch=fetch_simulation_from_pi,
    acknowledge=acknowledge_simulation_from_pi,
    execute=simulate_operation,
    transaction=cloud_transaction,
):
    env = os.environ if environ is None else environ

    if env.get("CARE_INSPECTOR_ENABLE_SIMULATION_COMMANDS") != "1":
        raise PermissionError("Simulation execution disabled")

    if env.get("CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS", "0") != "0":
        raise PermissionError("Physical execution must remain disabled")

    backend_url = env.get("CARE_INSPECTOR_BACKEND_URL", "").strip()
    device_id = env.get("CARE_INSPECTOR_SIMULATION_DEVICE_ID", "").strip()
    journal = env.get("CARE_INSPECTOR_SIMULATION_JOURNAL", "").strip()

    if not backend_url.startswith("https://"):
        raise ValueError("HTTPS is required")

    if not device_id or not journal:
        raise ValueError("Simulation device and journal are required")

    db_path = Path(journal).expanduser()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    for command_id in pending_acknowledgements(db_path):
        with transaction(env) as post:
            acknowledge(backend_url, command_id, post=post)

        mark_acknowledged(db_path, command_id)
        LOG.info("Pending acknowledgement recovered: %s", command_id)

    with transaction(env) as post:
        commands = fetch(backend_url, post=post)

    results = []

    for command in commands:
        if (
            command.get("mode") != "simulation"
            or command.get("physical_execution") is not False
        ):
            raise PermissionError("Unsafe command rejected")

        result = execute(command, device_id, db_path, env)

        if (
            result.get("state") != "completed"
            or result.get("physical_execution") is not False
        ):
            LOG.warning("Command not confirmed as completed")
            continue

        queue_acknowledgement(db_path, command["command_id"])

        with transaction(env) as post:
            acknowledge(
                backend_url,
                command["command_id"],
                post=post,
            )

        mark_acknowledged(db_path, command["command_id"])

        LOG.info(
            "Simulation completed and acknowledged: %s (%s)",
            command["command_id"],
            command["command"],
        )

        results.append(result)

    return results


def main():
    logging.basicConfig(level=logging.INFO)

    interval = int(os.environ.get(
        "CARE_INSPECTOR_SIMULATION_POLL_SECONDS", "30"
    ))

    if not 5 <= interval <= 3600:
        raise ValueError("Invalid simulation polling interval")

    LOG.info("Independent simulation worker started")

    try:
        while True:
            try:
                run_once()
            except (PermissionError, ValueError, FileNotFoundError):
                raise
            except (OSError, RuntimeError) as exc:
                LOG.warning(
                    "Simulation polling interrupted: %s",
                    type(exc).__name__,
                )

            time.sleep(interval)

    except KeyboardInterrupt:
        LOG.info("Simulation worker stopped")


if __name__ == "__main__":
    main()
