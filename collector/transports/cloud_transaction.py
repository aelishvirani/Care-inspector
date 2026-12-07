"""Coordinate complete signed cloud transactions."""

import os
from contextlib import contextmanager
from pathlib import Path

from .cloud_transport import get_cloud_transport
from .modem_lock import modem_lock, DEFAULT_LOCK_PATH


@contextmanager
def cloud_transaction(environ=None):
    env = os.environ if environ is None else environ

    transport = get_cloud_transport(env)

    mode = env.get(
        "CARE_INSPECTOR_TRANSPORT", "https"
    ).strip().lower()

    if mode == "sim7028":
        lock_path = Path(env.get(
            "CARE_INSPECTOR_MODEM_LOCK",
            str(DEFAULT_LOCK_PATH)
        ))

        with modem_lock(lock_path):
            yield transport
    else:
        yield transport
