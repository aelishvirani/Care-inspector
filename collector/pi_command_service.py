"""Secure command retrieval service — dry-run only."""

import logging
import os

from .pi_command_client import fetch_from_pi, acknowledge_from_pi
from .transports.cloud_transaction import cloud_transaction

LOG = logging.getLogger(__name__)


def fetch_once():
    backend_url = os.environ.get(
        "CARE_INSPECTOR_BACKEND_URL", ""
    ).strip()

    if not backend_url:
        raise ValueError("Backend URL is required")

    if not backend_url.startswith("https://"):
        raise ValueError("HTTPS is required")

    with cloud_transaction(os.environ) as post:
        commands = fetch_from_pi(
            backend_url,
            post=post,
        )

    for command in commands:
        LOG.info(
            "Dry-run command received: %s",
            command.get("command_id"),
        )

    for command in commands:
        with cloud_transaction(os.environ) as post:
            acknowledge_from_pi(
                backend_url,
                command["command_id"],
                post=post,
            )

        LOG.info(
            "Dry-run command acknowledged: %s",
            command["command_id"],
        )

    LOG.info(
        "Command retrieval completed: %d commands",
        len(commands),
    )

    return commands


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    fetch_once()
