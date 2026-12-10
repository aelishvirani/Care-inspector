import ssl
import unittest
from unittest.mock import MagicMock, Mock

from collector.transports.sim7028_https import ModemTCP
from collector.pi_cloud_reconnect import authenticate_with_retries


class SIM7028CloudRecoveryTests(unittest.TestCase):

    def test_tcp_connection_closed(self):
        modem = MagicMock()
        response = b"\r\n+IPCLOSE: 0,1\r\n+CIPERROR\r\n"
        modem.read.side_effect = [bytes([b]) for b in response]

        with self.assertRaises(ConnectionError):
            ModemTCP(modem).send(b"test")

    def test_automatic_reauthentication(self):
        auth = Mock(side_effect=[
            ConnectionError("TCP interrupted"),
            {
                "authenticated": True,
                "cloud_session_issued": False
            }
        ])

        result = authenticate_with_retries(
            "https://example.com",
            authenticate=auth,
            sleep=Mock(),
            max_attempts=3
        )

        self.assertTrue(result)
        self.assertEqual(auth.call_count, 2)

    def test_invalid_certificate_not_retried(self):
        auth = Mock(side_effect=ssl.SSLCertVerificationError(
            "Invalid certificate"
        ))
        sleep = Mock()

        with self.assertRaises(ssl.SSLCertVerificationError):
            authenticate_with_retries(
                "https://example.com",
                authenticate=auth,
                sleep=sleep,
                max_attempts=3
            )

        self.assertEqual(auth.call_count, 1)
        sleep.assert_not_called()
