import os
import unittest
from unittest.mock import patch, MagicMock

from collector.pi_printer_discovery import main


class SIM7028PrinterDiscoveryTests(unittest.TestCase):

    @patch("collector.pi_printer_discovery.announce_from_pi")
    @patch("collector.pi_printer_discovery.cloud_transaction")
    @patch("collector.pi_printer_discovery.discover_configured_hitachi")
    @patch("collector.pi_printer_discovery.load_targets")
    def test_signed_discovery_uses_selected_transport(
        self, load, discover, transaction, announce
    ):
        transport = MagicMock()
        transaction.return_value.__enter__.return_value = transport

        printers = [{"device_id": "test-printer"}]

        announce.return_value = {
            "printers": [{"status": "unassigned"}]
        }

        def fake_discover(url, targets, *, announce):
            return announce(url, printers)

        discover.side_effect = fake_discover

        with patch.dict(os.environ, {
            "CARE_INSPECTOR_BACKEND_URL":
                "https://care.example.org",
            "CARE_INSPECTOR_TRANSPORT": "sim7028",
            "CARE_INSPECTOR_PRINTER_CONFIG_SOURCE": "local",
            "CARE_INSPECTOR_PRINTER_TARGETS": "test.json",
        }, clear=True):
            main()

        announce.assert_called_once_with(
            "https://care.example.org",
            printers,
            post=transport,
        )

        transaction.return_value.__enter__.assert_called_once()
        transaction.return_value.__exit__.assert_called_once()


if __name__ == "__main__":
    unittest.main()
