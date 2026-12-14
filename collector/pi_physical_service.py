"""Secure physical printer command worker."""

import logging
import os
from pathlib import Path

from .pi_command_client import (
    fetch_physical_from_pi,
    acknowledge_physical_from_pi,
)

from .pi_operation_policy import (
    validate_operation,
    validate_command_target,
)

from .pi_operation_journal import (
    claim_command,
    get_command_state,
    complete_physical_operation,
    pending_physical_acknowledgements,
    mark_physical_acknowledged,
)

from .transports.cloud_transaction import cloud_transaction

LOG = logging.getLogger(__name__)


def run_once(
    environ=None,
    fetch=fetch_physical_from_pi,
    acknowledge=acknowledge_physical_from_pi,
    transaction=cloud_transaction,
):
    env = os.environ if environ is None else environ

    backend_url = env.get(
        "CARE_INSPECTOR_BACKEND_URL", ""
    ).strip()

    device_id = env.get(
        "CARE_INSPECTOR_PHYSICAL_DEVICE_ID", ""
    ).strip()

    journal = env.get(
        "CARE_INSPECTOR_PHYSICAL_JOURNAL", ""
    ).strip()

    if not backend_url.startswith("https://"):
        raise ValueError("HTTPS is required")

    if not device_id or not journal:
        raise ValueError(
            "Physical device and journal are required"
        )

    db_path = Path(journal).expanduser()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    for command_id, result in (
        pending_physical_acknowledgements(db_path)
    ):
        with transaction(env) as post:
            acknowledge(
                backend_url,
                command_id,
                result,
                post=post,
            )

        mark_physical_acknowledged(
            db_path, command_id
        )

    # Do not retrieve executable commands until the
    # local printer safety interface is commissioned.
    raise PermissionError(
        "Physical printer execution not commissioned"
    )
