"""Exclusive modem access for Care-Inspector processes."""

import fcntl
import time
from pathlib import Path
from contextlib import contextmanager


DEFAULT_LOCK_PATH = Path(
    "/run/lock/care-inspector/sim7028.lock"
)


@contextmanager
def modem_lock(lock_path=DEFAULT_LOCK_PATH, timeout=120):
    if timeout < 0:
        raise ValueError("Invalid lock timeout")

    deadline = time.monotonic() + timeout

    with open(lock_path, "a") as handle:
        while True:
            try:
                fcntl.flock(
                    handle.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB
                )
                break

            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("SIM7028 modem is busy")

                time.sleep(0.25)

        try:
            yield
        finally:
            fcntl.flock(
                handle.fileno(),
                fcntl.LOCK_UN
            )
