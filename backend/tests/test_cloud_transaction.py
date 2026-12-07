import unittest
from unittest.mock import patch, MagicMock

from collector.transports.cloud_transaction import cloud_transaction


class CloudTransactionTests(unittest.TestCase):

    @patch("collector.transports.cloud_transaction.modem_lock")
    def test_https_does_not_lock_modem(self, lock):
        with cloud_transaction({}) as transport:
            self.assertTrue(callable(transport))

        lock.assert_not_called()

    @patch("collector.transports.cloud_transaction.modem_lock")
    def test_sim7028_acquires_lock(self, lock):
        with cloud_transaction({
            "CARE_INSPECTOR_TRANSPORT": "sim7028"
        }) as transport:
            self.assertTrue(callable(transport))
            lock.return_value.__enter__.assert_called_once()
            lock.return_value.__exit__.assert_not_called()

        lock.return_value.__exit__.assert_called_once()

    @patch("collector.transports.cloud_transaction.modem_lock")
    def test_lock_released_after_failure(self, lock):
        with self.assertRaises(RuntimeError):
            with cloud_transaction({
                "CARE_INSPECTOR_TRANSPORT": "sim7028"
            }):
                raise RuntimeError("Simulated network failure")

        lock.return_value.__exit__.assert_called_once()

    @patch("collector.transports.cloud_transaction.modem_lock")
    @patch("collector.transports.cloud_transaction.get_cloud_transport")
    def test_multiple_requests_share_lock(self, selector, lock):
        transport = MagicMock()
        selector.return_value = transport

        with cloud_transaction({
            "CARE_INSPECTOR_TRANSPORT": "sim7028"
        }) as post:
            post("https://example.com", "/challenge", {})
            post("https://example.com", "/prove", {})

        self.assertEqual(transport.call_count, 2)
        lock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
