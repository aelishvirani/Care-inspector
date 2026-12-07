"""Configurable cloud transport selection."""

import os
from functools import partial


def get_cloud_transport(environ=None):
    env = os.environ if environ is None else environ

    mode = env.get(
        "CARE_INSPECTOR_TRANSPORT", "https"
    ).strip().lower()

    if mode == "https":
        from collector.pi_cloud_auth_client import post_json
        return post_json

    if mode == "sim7028":
        from .sim7028_cloud import post_json

        port = env.get(
            "CARE_INSPECTOR_SIM7028_PORT",
            "/dev/ttyACM0"
        )

        return partial(post_json, port=port)

    raise ValueError(f"Unsupported cloud transport: {mode}")
