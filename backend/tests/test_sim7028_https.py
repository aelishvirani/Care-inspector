import unittest
from unittest.mock import patch, MagicMock

from collector.transports.sim7028_https import post_json, ModemTCP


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



    def test_dns_success(self):
        modem = MagicMock()
        tcp = ModemTCP(modem)

        with patch.object(tcp, "line", side_effect=[
            "OK",
            '+CDNSGIP: 1,"example.com","104.16.231.132"',
        ]):
            self.assertEqual(
                tcp.resolve("example.com"),
                "104.16.231.132"
            )

    def test_dns_failure(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "line", side_effect=[
            "OK",
            "+CDNSGIP: 0,8",
        ]):
            with self.assertRaises(RuntimeError):
                tcp.resolve("example.com")

    def test_dns_hostname_mismatch(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "line", side_effect=[
            "OK",
            '+CDNSGIP: 1,"other.com","1.1.1.1"',
        ]):
            with self.assertRaises(RuntimeError):
                tcp.resolve("example.com")

    def test_dns_timeout(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(
            tcp, "line", side_effect=TimeoutError
        ):
            with self.assertRaises(TimeoutError):
                tcp.resolve("example.com")


if __name__ == "__main__":
    unittest.main()
