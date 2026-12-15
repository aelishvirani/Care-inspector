"""SIM7028 adapter for existing signed cloud API clients."""

from urllib.parse import urlsplit

from .sim7028_https import post_json as modem_post_json


STALE_MEASUREMENT_DETAIL = "Measurement timestamp outside allowed window"


def post_json(base_url, path, payload, *,
              port="/dev/ttyACM0"):

    parsed = urlsplit(base_url)

    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("SIM7028 requires HTTPS")

    if (
        parsed.username or parsed.password
        or parsed.query or parsed.fragment
        or parsed.port not in (None, 443)
        or parsed.path not in ("", "/")
    ):
        raise ValueError("Invalid backend URL")

    status, response = modem_post_json(
        host=parsed.hostname,
        ip=None,
        path=path,
        payload=payload,
        port=port,
    )

    if (
        status == 410
        and path == "/api/pi-auth/prove"
        and isinstance(response, dict)
        and response.get("detail") == "Challenge expired"
    ):
        raise ConnectionError(
            "Authentication challenge expired; fresh challenge required"
        )

    if (
        status == 422
        and path == "/api/pi-telemetry/ingest"
        and isinstance(response, dict)
        and response.get("detail") == STALE_MEASUREMENT_DETAIL
    ):
        # The reading waited too long (shared modem queue, slow NB-IoT) or
        # the Pi clock differs from the server. Discard it; the caller takes
        # a fresh reading after its backoff instead of stopping for good.
        import logging
        logging.getLogger(__name__).warning(
            "Measurement reached the server outside its 120 s window; "
            "taking a new reading (check the Pi clock if this repeats)"
        )
        raise ConnectionError("Measurement too old when it reached the server")

    if 500 <= status <= 599:
        raise ConnectionError(
            "Care-Inspector server temporarily unavailable"
        )

    if not 200 <= status < 300:
        import logging
        detail = response.get("detail") if isinstance(response, dict) else None

        logging.getLogger(__name__).error(
            "Cloud request rejected: path=%s status=%s detail=%s",
            path,
            status,
            detail if isinstance(detail, str) else "See backend validation logs",
        )

        raise PermissionError(
            "Care-Inspector rejected device request"
        )

    if not isinstance(response, dict):
        raise ValueError("Invalid backend response")

    return response
