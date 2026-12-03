"""Hardware integration test for SIM7028 HTTPS transport."""

import sys
from .sim7028_https import post_json


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: sim7028_https_test HOST")

    status, response = post_json(
        host=sys.argv[1],
        ip="104.16.231.132",
        path="/api/test/sim7028",
        payload={
            "device_id": "sim7028-test-001",
            "status": "READY",
        },
    )

    print("HTTP status:", status)
    print("Response:", response)

    assert status == 200
    assert response == {
        "received": True,
        "device_id": "sim7028-test-001",
        "status": "READY",
    }

    print("SUCCESS: Reusable HTTPS transport verified")


if __name__ == "__main__":
    main()
