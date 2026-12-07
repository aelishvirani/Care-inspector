import unittest
from unittest.mock import patch

from collector.transports.sim7028_cloud import post_json


class SIM7028CloudTests(unittest.TestCase):

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_successful_request(self, modem):
        modem.return_value = (200, {"authenticated": True})

        result = post_json(
            "https://example.com",
            "/api/pi-auth/prove",
            {"test": True},
        )

        self.assertEqual(result, {"authenticated": True})

        modem.assert_called_once_with(
            host="example.com",
            ip=None,
            path="/api/pi-auth/prove",
            payload={"test": True},
            port="/dev/ttyACM0",
        )

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_http_rejected(self, modem):
        with self.assertRaises(ValueError):
            post_json("http://example.com", "/test", {})
        modem.assert_not_called()

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_unauthorized_request(self, modem):
        modem.return_value = (403, {})

        with self.assertRaises(PermissionError):
            post_json("https://example.com", "/test", {})

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_server_unavailable(self, modem):
        modem.return_value = (503, {})

        with self.assertRaises(ConnectionError):
            post_json("https://example.com", "/test", {})

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_invalid_response(self, modem):
        modem.return_value = (200, [])

        with self.assertRaises(ValueError):
            post_json("https://example.com", "/test", {})

    @patch("collector.transports.sim7028_cloud.modem_post_json")
    def test_invalid_backend_urls(self, modem):
        for url in (
            "https://example.com:8000",
            "https://user:password@example.com",
            "https://example.com?token=test",
            "https://example.com/invalid",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    post_json(url, "/test", {})

        modem.assert_not_called()


if __name__ == "__main__":
    unittest.main()
