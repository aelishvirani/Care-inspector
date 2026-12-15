import unittest
from unittest.mock import patch

from collector.transports.sim7028_cloud import post_json


class ChallengeExpiryTests(unittest.TestCase):

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_expired_challenge_is_retryable(self, modem):
        modem.return_value = (410, {
            "detail": "Challenge expired"
        })

        with self.assertRaises(ConnectionError):
            post_json(
                "https://care.example.org",
                "/api/pi-auth/prove",
                {},
            )

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_invalid_signature_remains_fatal(self, modem):
        modem.return_value = (403, {
            "detail": "Invalid signature"
        })

        with self.assertRaises(PermissionError):
            post_json(
                "https://care.example.org",
                "/api/pi-auth/prove",
                {},
            )

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_unrelated_410_remains_fatal(self, modem):
        modem.return_value = (410, {
            "detail": "Device removed"
        })

        with self.assertRaises(PermissionError):
            post_json(
                "https://care.example.org",
                "/api/pi-auth/prove",
                {},
            )

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_stale_measurement_is_retryable(self, modem):
        modem.return_value = (422, {
            "detail": "Measurement timestamp outside allowed window"
        })

        with self.assertRaises(ConnectionError):
            post_json(
                "https://care.example.org",
                "/api/pi-telemetry/ingest",
                {},
            )

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_other_measurement_rejection_remains_fatal(self, modem):
        modem.return_value = (422, {
            "detail": "Non-finite measurements are not permitted"
        })

        with self.assertRaises(PermissionError):
            post_json(
                "https://care.example.org",
                "/api/pi-telemetry/ingest",
                {},
            )

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_stale_detail_on_other_path_remains_fatal(self, modem):
        modem.return_value = (422, {
            "detail": "Measurement timestamp outside allowed window"
        })

        with self.assertRaises(PermissionError):
            post_json(
                "https://care.example.org",
                "/api/pi-auth/prove",
                {},
            )


if __name__ == "__main__":
    unittest.main()
