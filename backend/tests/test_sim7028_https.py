import unittest
from unittest.mock import patch

from collector.transports.sim7028_https import post_json


class SIM7028HTTPSTests(unittest.TestCase):

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_invalid_ip(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("example.com", "invalid", "/test", {})
        serial_mock.assert_not_called()

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_invalid_hostname(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("https://example.com", "1.1.1.1", "/test", {})
        serial_mock.assert_not_called()

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_invalid_path(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("example.com", "1.1.1.1", "test", {})
        serial_mock.assert_not_called()

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_header_injection_rejected(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("example.com", "1.1.1.1", "/test\r\n", {})
        serial_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
