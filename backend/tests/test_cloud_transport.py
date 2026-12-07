import unittest
from unittest.mock import patch

from collector.transports.cloud_transport import get_cloud_transport
from collector.pi_cloud_auth_client import post_json


class CloudTransportTests(unittest.TestCase):

    def test_default_https(self):
        self.assertIs(get_cloud_transport({}), post_json)

    def test_explicit_https(self):
        transport = get_cloud_transport({
            "CARE_INSPECTOR_TRANSPORT": "https"
        })
        self.assertIs(transport, post_json)

    @patch("collector.transports.sim7028_cloud.post_json")
    def test_sim7028_default_port(self, modem):
        transport = get_cloud_transport({
            "CARE_INSPECTOR_TRANSPORT": "sim7028"
        })

        transport("https://example.com", "/test", {})

        modem.assert_called_once_with(
            "https://example.com", "/test", {},
            port="/dev/ttyACM0"
        )

    @patch("collector.transports.sim7028_cloud.post_json")
    def test_sim7028_custom_port(self, modem):
        transport = get_cloud_transport({
            "CARE_INSPECTOR_TRANSPORT": "sim7028",
            "CARE_INSPECTOR_SIM7028_PORT": "/dev/ttyUSB0"
        })

        transport("https://example.com", "/test", {})

        modem.assert_called_once_with(
            "https://example.com", "/test", {},
            port="/dev/ttyUSB0"
        )

    def test_invalid_transport(self):
        with self.assertRaises(ValueError):
            get_cloud_transport({
                "CARE_INSPECTOR_TRANSPORT": "unknown"
            })


if __name__ == "__main__":
    unittest.main()
